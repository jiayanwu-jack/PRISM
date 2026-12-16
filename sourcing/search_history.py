"""Item-level research history recorded alongside worker result commits."""
import json

from sqlalchemy import JSON, case, cast, func, or_, select, type_coerce, update

from prism.access import current
from .domain import norm, stable_id, web_url
from .founder_discovery import company_id, missing_founder
from .store import jobs, locks, pending, preferences, search_entries, sources
from .startup_roster import scan_limits, source_scan_key

TERMINAL = ('completed', 'partial', 'failed', 'cancelled')
PAGE_SIZE = 50
WEBSITE_LABELS = {'confirmed': 'Verified', 'incomplete': 'Unfinished', 'limited': 'Research limit reached',
                  'could_not_verify': 'Could not verify', 'not_found': 'No official website found'}
SCOPE_TYPES = {'sources': ('Seed source search', 'Source inspection'),
               'candidates': ('Profile enrichment', 'Candidate discovery')}


def target(workspace, subject_id, row, kind, at):
    return {'workspace': workspace, 'subject_id': subject_id, 'at': at, 'search_type': kind,
            'scope': 'sources' if kind in SCOPE_TYPES['sources'] else 'candidates',
            'name': row.get('name') or ('Founder not identified' if workspace == 'founders' else ''),
            'organization': row.get('organization', ''), 'url': web_url(row.get('url') or row.get('source_url'))}


def _people(workspace, records):
    people = {}
    for row in records:
        name, org = row.get('name') or '', row.get('organization') or ''
        if not norm(name) or (workspace == 'founders' and missing_founder(name, org)):
            continue
        people.setdefault((norm(name), norm(org)), row)
    return list(people.values())


def candidate_result(row):
    return {'name': row.get('name') or 'Founder not identified', 'organization': row.get('organization', ''),
            'url': web_url(row.get('source_url') or row.get('founder_source_url'))}


def source_result(entry, records, status):
    workspace = entry['workspace']
    people = _people(workspace, records)
    organizations = {company_id(row) for row in records if norm(row.get('organization'))}
    details = {}
    for row in records:
        result = candidate_result(row)
        details.setdefault((norm(result['name']), norm(result['organization'])), result)
    return {**entry, 'status': status, 'individuals': len(people) if status != 'failed' else None,
            'organizations': len(organizations) if workspace == 'founders' and status != 'failed' else None,
            'results': list(details.values())}


def discoveries(workspace, records, at, criteria):
    return [{**target(workspace, row['id'], row, 'Candidate discovery', at), 'individuals': 1,
             'status': 'completed', 'criteria': criteria, 'results': [candidate_result(row)]}
            for row in _people(workspace, records)]


def enrichment_summary(report):
    findings = report.get('findings') or []
    by_kind = {kind: [item for item in findings if item.get('kind') == kind]
               for kind in ('email', 'inferred_email', 'eligibility', 'founder', 'category', 'experience')}
    founders = {norm(record.get('name')): record['name'] for item in by_kind['founder']
                if item.get('identity_discovery') and (record := item.get('record') or {}).get('name')}
    summary = {'outcome': report.get('outcome', ''), 'founders': list(founders.values())}
    action = report.get('action')
    if website := report.get('website_check'):
        summary['website_check'] = WEBSITE_LABELS.get(website.get('organization_domain_status'), '')
    if 'findings' not in report and not report.get('verification_attempt'):
        if action in {'Search email', 'Infer email', 'Verify email'}:
            field = {'Search email': 'email_search', 'Infer email': 'email_inference', 'Verify email': 'email_verification'}[action]
            summary[field] = summary['outcome']
        return summary
    if action == 'Search email':
        summary['email_search'] = 'Email found' if by_kind['email'] else 'No email found'
    elif action == 'Infer email':
        summary['email_inference'] = 'Email inferred' if by_kind['inferred_email'] else 'No email inferred'
    elif action == 'Verify email':
        check = report.get('verification_attempt') or {}
        status = check.get('verification_status', '')
        summary['email_verification'] = {
            'smtp_verified': 'SMTP verified', 'provider_verified': 'Provider verified',
            'unknown': 'Inconclusive', 'accept_all': 'Catch-all domain',
        }.get(status, status.replace('_', ' ').capitalize()) or 'No check recorded'
    elif action == 'Eligibility & experience':
        if by_kind['eligibility']:
            summary['founder_eligibility'] = ' · '.join(dict.fromkeys(item['value'] for item in by_kind['eligibility'] if item.get('value')))
        for scope in ('relevant', 'total'):
            matches = [item for item in by_kind['experience']
                       if ((item.get('record') or {}).get('experience_scope') or 'relevant') == scope]
            if matches:
                summary[scope + '_experience'] = ' · '.join(dict.fromkeys(item['value'] for item in matches if item.get('value')))
    elif action == 'Judge category' and by_kind['category']:
        summary['judge_category'] = ' · '.join(dict.fromkeys(item['value'] for item in by_kind['category'] if item.get('value')))
    return summary


def enrichment_columns(entry):
    steps = entry.get('steps') or {}
    columns, founders = {}, {}
    fields = {'Profile research': ('profile_research', 'website_check'), 'Search email': ('email_search',),
              'Infer email': ('email_inference',), 'Verify email': ('email_verification',),
              'Eligibility & experience': ('founder_eligibility',) if entry['workspace'] == 'founders'
                  else ('relevant_experience', 'total_experience'),
              'Judge category': ('judge_category',)}
    for action, step in steps.items():
        summary = step.get('summary') or {}
        for name in summary.get('founders', []):
            founders.setdefault(norm(name), name)
        for field in fields.get(action, ()):
            if field == 'website_check' and not summary.get(field):
                continue
            columns[field] = summary.get(field) or (
                summary.get('outcome') if field == 'profile_research' else None
            ) or ('Action failed' if step['status'] == 'failed' else 'Skipped' if step['status'] == 'skipped'
                  else 'No evidence recorded')
    profile = steps.get('Profile research', {})
    if founders:
        columns.update(founder_identity=' · '.join(founders.values()), individuals=len(founders))
    elif profile.get('status') == 'completed' and profile.get('identity_research'):
        columns.update(founder_identity='No new identity found', individuals=0)
    return columns


def record(store, conn, job, entries):
    """Upsert under the job lock so stages and retries cannot duplicate a row."""
    for entry in entries:
        identifier = stable_id(job['workspace'], 'L', job['id'], entry['search_type'], entry['subject_id'])
        existing = conn.execute(select(search_entries).where(search_entries.c.id == identifier)).mappings().first()
        previous = store.decode(existing) if existing else {}
        at = previous.get('at') or entry['at']
        payload = {**previous, **entry, 'id': identifier, 'job_id': job['id'], 'at': at}
        step = payload.pop('step', None)
        final = payload.pop('final', False)
        if step:
            steps = dict(previous.get('steps', {}))
            steps[step['action']] = step
            payload['steps'] = steps
            if final:
                states = {stage['status'] for stage in steps.values()}
                if 'failed' in states or any(stage.get('partial') for stage in steps.values()):
                    payload['status'] = 'partial' if 'completed' in states else 'failed'
                else:
                    payload['status'] = 'completed'
        store._put(conn, search_entries, job['workspace'], payload, expected=previous.get('_revision'),
            scope=entry['scope'], search_type=entry['search_type'], job_id=job['id'], actor=job['actor'],
            searched_at=at, subject_id=entry['subject_id'], status=payload['status'],
            search_text=' '.join(str(payload.get(key) or '') for key in ('name', 'organization', 'url')).casefold())


def _backfill(store, workspace):
    marker = 'item_search_log_v1:' + workspace
    if store.pref(marker):
        return
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        if conn.scalar(select(preferences.c.id).where(preferences.c.id == marker)):
            return
        recorded = select(search_entries.c.job_id).where(search_entries.c.workspace == workspace)
        old = list(conn.execute(select(jobs).where(jobs.c.workspace == workspace, jobs.c.status.in_(TERMINAL),
                                                  jobs.c.id.not_in(recorded))).mappings())
        if old:
            retained = {}
            for payload in conn.scalars(select(pending.c.payload).where(pending.c.workspace == workspace,
                                                                       pending.c.kind == 'candidate')):
                row = json.loads(payload)
                if row.get('search_job_id') and row.get('entity_id'):
                    retained.setdefault(row['search_job_id'], []).append({**row, 'id': row['entity_id']})
            for raw in old:
                job = {**store.decode(raw), 'workspace': workspace, 'actor': raw['actor']}
                run_time = job.get('finished_at') or job.get('updated_at') or job.get('created_at')
                if not run_time:
                    continue
                entries = _historical_entries(workspace, job, retained.get(job['id'], []), run_time)
                record(store, conn, job, entries)
        conn.execute(preferences.insert().values(id=marker, payload='true'))


def _historical_entries(workspace, job, results, run_time):
    if job['kind'] == 'contact':
        entries = []
        for report in job.get('enrichment_results', []):
            if not report.get('id') or not report.get('action'):
                continue
            at = report.get('at') or run_time
            entries.append({**target(workspace, report['id'], report, 'Profile enrichment', at),
                            'status': 'completed', 'recovered': True, 'time_basis': 'Saved finding time' if report.get('at') else 'Run time',
                            'step': {'action': report['action'], 'status': 'completed', 'at': at,
                                     'summary': enrichment_summary(report)}})
        return sorted(entries, key=lambda row: row['at'])
    if job.get('discovery'):
        return [{**entry, 'recovered': True, 'time_basis': 'Run time'}
                for entry in discoveries(workspace, results, run_time, 'Saved discovery results')]
    preview = job.get('source_preview') or {}
    if job.get('source_stage') == 'inspect':
        return [{**target(workspace, preview['id'], preview, 'Source inspection', run_time),
                 'status': 'completed', 'recovered': True, 'time_basis': 'Run time', 'note': job.get('source_note', '')}] if preview.get('id') else []
    by_source = {}
    searched_ids = set(job.get('ids', [])) | set(job.get('coverage', {}))
    if preview.get('id'):
        searched_ids.add(preview['id'])
    for row in results:
        if row.get('source_id') in searched_ids:
            by_source.setdefault(row['source_id'], []).append(row)
    entries = []
    for identifier in by_source.keys() | job.get('coverage', {}).keys():
        rows = by_source.get(identifier, [])
        coverage = job.get('coverage', {}).get(identifier, {})
        name = rows[0].get('source_name') if rows else ''
        entry = target(workspace, identifier, {'name': name or coverage.get('source_name') or preview.get('name') or identifier,
                       'url': preview.get('url', '')}, 'Seed source search', run_time)
        outcome = source_result(entry, rows, 'completed') if rows else entry
        entries.append({**outcome, 'status': job['status'] if not rows else 'completed', 'coverage': coverage,
                        'recovered': True, 'time_basis': 'Run time'})
    return entries


def _visibility(workspace, scope, team):
    principal = current()
    if principal is None:
        raise ValueError('Sign in before viewing search history.')
    if workspace not in {'founders', 'judges'} or scope not in SCOPE_TYPES:
        raise ValueError('Invalid search log.')
    filters = [search_entries.c.workspace == workspace, search_entries.c.scope == scope,
               jobs.c.workspace == workspace]
    if not (team and principal.admin):
        filters.extend((search_entries.c.actor == principal.email, jobs.c.actor == principal.email))
    return filters


def _status():
    return case((search_entries.c.status != 'running', search_entries.c.status),
                (jobs.c.status.in_(TERMINAL), jobs.c.status), else_='running')


def active_source_scans(store, conn, workspace):
    rows = conn.execute(select(jobs).where(jobs.c.workspace == workspace,
                                          jobs.c.status.in_(('queued', 'running')))).mappings()
    active = set()
    for row in rows:
        run = store.decode(row)
        if run['kind'] == 'candidate' and not run.get('discovery') and run.get('source_stage') != 'inspect':
            active.update(run['ids'])
    return active


def source_overview(store, workspace, *, team=False):
    filters = _visibility(workspace, 'sources', team)
    _backfill(store, workspace)
    rank = func.row_number().over(
        partition_by=(search_entries.c.subject_id, search_entries.c.search_type),
        order_by=(search_entries.c.searched_at.desc(), search_entries.c.id.desc()))
    latest = (select(search_entries, _status().label('effective_status'), rank.label('entry_rank'))
              .join(jobs, jobs.c.id == search_entries.c.job_id).where(*filters).subquery())
    with store.engine.connect() as conn:
        entries = [{**store.decode(row), 'status': row['effective_status']}
                   for row in conn.execute(select(latest).where(latest.c.entry_rank == 1)).mappings()]
        active = active_source_scans(store, conn, workspace)
    catalog = {row['id']: row for row in store.list(sources, workspace, include_deleted=True)}
    progress = store.preferences_with_prefix(f'source_scan:{workspace}:')
    recent, scans = {}, {}
    for entry in sorted(entries, key=lambda row: (row['at'], row['id']), reverse=True):
        recent.setdefault(entry['subject_id'], entry)
        if entry['search_type'] == 'Seed source search':
            scans[entry['subject_id']] = entry
    result = []
    for identifier in catalog.keys() | recent.keys():
        source = catalog.get(identifier, {})
        info = recent.get(identifier, {})
        last = scans.get(identifier, {})
        # Only published catalog checkpoints are workspace-wide. URL
        # inspections awaiting approval are visible to their owner or admin.
        coverage = (progress.get(source_scan_key(workspace, identifier)) if source else None) or last.get('coverage') or {}
        limits = scan_limits(coverage)
        if not (info or coverage or source.get('last_searched_at') or identifier in active):
            continue
        if source.get('deleted_at'):
            status = 'Source deleted'
        elif identifier in active or last.get('status') == 'running':
            status = 'Running'
        elif coverage.get('remaining', 0):
            status = 'Ready to continue'
        elif coverage:
            status = 'Completed with coverage limits' if limits else 'Completed'
        else:
            status = {'failed': 'Failed', 'cancelled': 'Stopped'}.get(last.get('status'), 'Progress unavailable')
        result.append({'id': identifier, 'name': source.get('name') or info.get('name') or identifier,
                       'organization': source.get('organization') or info.get('organization', ''),
                       'url': source.get('url') or info.get('url', ''), 'status': status,
                       'at': max(source.get('last_searched_at') or '', coverage.get('updated_at') or '', info.get('at') or ''),
                       'scan': coverage, 'limits': limits, 'catalogued': bool(source and not source.get('deleted_at')),
                       'deleted': bool(source.get('deleted_at')), 'last_run': last})
    result.sort(key=lambda row: (row['at'], row['id']), reverse=True)
    result.sort(key=lambda row: row['status'] != 'Ready to continue')
    return result


def page(store, workspace, scope, *, team=False, query='', kind='', status='', since='', subjects=(), offset=0):
    filters = _visibility(workspace, scope, team)
    _backfill(store, workspace)
    if kind:
        filters.append(search_entries.c.search_type == kind)
    if status:
        filters.append(_status() == status)
    if since:
        filters.append(search_entries.c.searched_at >= since)
    if subjects:
        filters.append(search_entries.c.subject_id.in_(subjects))
    for word in query.casefold().split():
        filters.append(search_entries.c.search_text.contains(word, autoescape=True))
    query = (select(search_entries, _status().label('effective_status'))
        .join(jobs, jobs.c.id == search_entries.c.job_id).where(*filters)
        .order_by(search_entries.c.searched_at.desc(), search_entries.c.id.desc()).offset(offset).limit(PAGE_SIZE + 1))
    with store.engine.connect() as conn:
        rows = [{**store.decode(row), 'status': row['effective_status'], 'actor': row['actor']}
                for row in conn.execute(query).mappings()]
    return rows[:PAGE_SIZE], len(rows) > PAGE_SIZE


def load_details(store, workspace, scope, identifier, *, team=False):
    filters = _visibility(workspace, scope, team)
    with store.engine.connect() as conn:
        raw = conn.execute(select(search_entries, _status().label('effective_status'))
            .join(jobs, jobs.c.id == search_entries.c.job_id).where(*filters, search_entries.c.id == identifier)).mappings().first()
    if not raw:
        return None, None
    entry = {**store.decode(raw), 'status': raw['effective_status'], 'actor': raw['actor']}
    return entry, store.get(jobs, workspace, entry['job_id'])

def latest_run(store, workspace, scope):
    principal = current()
    if principal is None or workspace not in {'founders', 'judges'} or scope not in SCOPE_TYPES:
        return None
    payload = type_coerce(jobs.c.payload, JSON) if store.engine.dialect.name == 'sqlite' else cast(jobs.c.payload, JSON)
    kind = payload['kind'].as_string()
    discovery = func.coalesce(payload['discovery'].as_string(), '').not_in(('', '[]', 'null'))
    section = (kind == 'candidate') & ~discovery if scope == 'sources' else or_(kind == 'contact', discovery)
    finished = func.coalesce(payload['finished_at'].as_string(), jobs.c.updated_at)
    with store.engine.connect() as conn:
        row = conn.execute(select(jobs.c.id, kind.label('kind'))
            .where(jobs.c.workspace == workspace, jobs.c.actor == principal.email, jobs.c.status.in_(TERMINAL), section)
            .order_by(finished.desc(), jobs.c.id.desc()).limit(1)).first()
    return (row.kind, row.id) if row else None
