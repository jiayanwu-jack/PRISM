"""Unfinished Add source workflows for one signed-in user and workspace."""

from collections import defaultdict

from .startup_roster import source_scan_key
from .store import jobs, pending, sources


ACTIVE = {'queued', 'running'}


def active_reviews(store, workspace, actor, *, progress=None):
    runs = {run['id']: run for run in store.list(jobs, workspace, actor=actor)
            if run.get('source_url')}
    if not runs:
        return []
    pending_runs = {row.get('search_job_id') for row in store.list(pending, workspace, kind='candidate')}
    saved_sources = {row['id'] for row in store.list(sources, workspace)}
    if progress is None:
        progress = store.preferences_with_prefix(f'source_scan:{workspace}:') if any(run.get('coverage') for run in runs.values()) else {}
    children = defaultdict(list)
    for run in runs.values():
        if run.get('source_inspection_id') in runs:
            children[run['source_inspection_id']].append(run)

    entries = []
    for root in runs.values():
        if root.get('source_review_discarded_at') or root.get('source_inspection_id') in runs:
            continue
        followups = children[root['id']]
        available = [item for item in followups if item['id'] in pending_runs]
        running = [item for item in followups if item['status'] in ACTIVE]
        choices = running or available or followups or [root]
        current = max(choices, key=lambda run: (run.get('created_at', ''), run['id']))
        preview = current.get('source_preview') or {}
        status = current['status']
        if current.get('source_stage') == 'inspect':
            if status in ACTIVE:
                label = 'Inspecting source' if status == 'running' else 'Inspection queued'
            elif current.get('source_inspection_completed'):
                if current.get('source_decision') == 'appended':
                    continue
                label = 'Inspection ready'
            else:
                label = 'Inspection needs attention'
        elif status in ACTIVE:
            label = 'Searching candidates' if status == 'running' else 'Candidate search queued'
        elif current['id'] in pending_runs:
            label = 'Candidate results ready'
        elif any(progress.get(source_scan_key(workspace, source_id), coverage).get('remaining')
                 for source_id, coverage in current.get('coverage', {}).items()):
            label = 'Source search can continue'
        elif status in {'partial', 'failed', 'cancelled'}:
            label = 'Candidate search needs attention'
        elif preview and preview['id'] not in saved_sources and not current.get('source_decision'):
            label = 'Source ready to review'
        else:
            continue
        selected_runs = [item for item in followups if item['id'] in pending_runs or item['id'] == current['id']]
        entries.append({'root': root, 'current': current, 'label': label, 'runs': selected_runs})
    return sorted(entries, key=lambda entry: entry['current'].get('created_at', ''), reverse=True)
