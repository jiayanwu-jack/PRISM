from __future__ import annotations

import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import logging

from sqlalchemy import select, update, func

from .domain import now, stable_id, web_url
from .providers import Providers, SearchStopped
from .contact_actions import PROFILE_ACTIONS, ordered_actions, eligible, preserve_mailbox
from .profile_enrichment import research_profile, needs_research
from .enrichment_review import stage_enrichment
from .research import page_candidates, research_contact
from .store import candidates, jobs, locks, pending, sources, source_pages
from .config import TEST_MODE, RUN_SETTING_KEYS
from .research_depth import apply_run_overrides
from .settings import Settings
from .source_lookup import inspect_source
from .usage_alerts import event_id
from . import search_history


class JobManager:
    def __init__(self, store, settings):
        self.store, self.settings = store, settings
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='sourcing')

    def _record_usage_limit(self, workspace, job_id, event):
        def record(run):
            events = run.setdefault('usage_limits', [])
            if event_id(event) not in {event_id(e) for e in events}:
                events.append(event)
        self._update_active(workspace, job_id, record)

    def submit_discovery(self, workspace, criteria, actor, *, config_overrides=None):
        if workspace == 'judges':
            from .judge_discovery import plan
        elif workspace == 'founders':
            from .startup_discovery import plan
        else:
            raise ValueError('Choose the Founder or Judge workspace.')
        tasks = plan(criteria)
        return self.submit(workspace, 'candidate', [t['id'] for t in tasks], actor,
                           'Search for more candidates', discovery=tasks, config_overrides=config_overrides)

    def submit_source(self, workspace, url, actor, *, stage='inspect'):
        url = web_url(url)
        if not url or any(char.isspace() for char in url):
            raise ValueError('Enter a valid source URL.')
        existing = next((row for row in self.store.list(sources, workspace, include_deleted=True)
                         if web_url(row.get('url')).rstrip('/') == url.rstrip('/')), None)
        if existing and existing.get('deleted_at'):
            raise ValueError('This source is in Deleted sources. Restore it before searching it again.')
        if TEST_MODE:
            from .simulation import source_from_url
            source = source_from_url(self.store, workspace, url)
            source_id = source['id']
        else:
            source_id = existing['id'] if existing else stable_id(workspace, 'S', url)
        return self.submit(workspace, 'candidate', [source_id], actor,
            'Inspect source' if stage == 'inspect' else 'Search source', source_url=url, source_stage=stage)

    def submit_source_candidates(self, workspace, inspection_id, actor, *, config_overrides=None, retry=False):
        inspection = self.store.get(jobs, workspace, inspection_id)
        self._validate_inspection(inspection, actor)
        source = inspection['source_preview']
        return self.submit(workspace, 'candidate', [source['id']], actor, 'Search source',
            source_url=inspection['source_url'], source_stage='candidates', source_inspection_id=inspection_id,
            config_overrides=config_overrides, retry_source=retry)

    @staticmethod
    def _validate_inspection(inspection, actor):
        if (not inspection or inspection.get('actor') != actor or inspection.get('source_stage') != 'inspect'
                or inspection.get('status') not in {'completed', 'partial'}
                or not inspection.get('source_inspection_completed') or not inspection.get('source_preview')):
            raise ValueError('Complete stage 1 source inspection before starting candidate search.')

    def submit(self, workspace, kind, ids, actor, operation='Search email', *, source_url=None, discovery=None,
               config_overrides=None, operations=None, source_stage=None, source_inspection_id=None, retry_source=False,
               enrichment_mode=None):
        if kind not in {'candidate', 'contact'}:
            raise ValueError('Unknown research operation.')
        if source_stage not in {None, 'inspect', 'candidates'} or source_stage and (not source_url or kind != 'candidate'):
            raise ValueError('Choose a valid source inspection or candidate search stage.')
        if source_inspection_id and source_stage != 'candidates':
            raise ValueError('A source inspection can only be reused for stage 2 candidate search.')
        config = self.settings.load()
        if config_overrides is not None:
            if set(config_overrides) - RUN_SETTING_KEYS:
                raise ValueError('Unsupported settings for this search.')
            for key, value in config_overrides.items():
                if isinstance(config.get(key), bool) and not isinstance(value, bool):
                    raise ValueError('Choose valid search settings.')
            config = apply_run_overrides(config, config_overrides)
            Settings.validate(config)
        from prism.testing import apply_limits
        from .budgets import apply_online_limits
        config = apply_limits(apply_online_limits(config))
        actions = ordered_actions(operations if operations is not None else [operation]) if kind == 'contact' else []
        if enrichment_mode not in {None, 'missing', 'refresh'} or enrichment_mode and kind != 'contact':
            raise ValueError('Choose a valid profile enrichment mode.')
        if workspace != 'judges' and 'Judge category' in actions:
            raise ValueError('Judge category research is available in the judge workspace.')
        if kind == 'contact':
            enrichment_mode = enrichment_mode or 'missing'
        if actions:
            operation = ' → '.join(actions)
        ids = list(dict.fromkeys(ids))
        if not ids:
            raise ValueError('Select at least one source or candidate first.')
        cap = int(config['max_sources_per_run'] if kind == 'candidate' else config['max_candidates_per_run'])
        if len(ids) > cap:
            raise ValueError(f'Select at most {cap} items per run.')
        needs_model = source_stage != 'inspect' and (not discovery or any(t['method'] != 'openalex' for t in discovery))
        if not TEST_MODE and ((kind == 'candidate' and needs_model) or any(a in PROFILE_ACTIONS for a in actions)) and not self.settings.key(config['llm_provider']):
            raise ValueError('Configure a language-model credential in Settings first.')
        job = {'id': str(uuid.uuid4()), 'kind': kind, 'ids': ids, 'actor': actor, 'operation': operation,
               'status': 'queued', 'config': config, 'completed': 0, 'total': len(ids), 'errors': [],
               'created_at': now(), 'updated_at': now(), 'message': 'Queued', 'results': 0, 'result_ids': [], 'searched': 0}
        if actions:
            job['operations'] = actions
        if enrichment_mode:
            job['enrichment_mode'] = enrichment_mode
        if source_url:
            job['source_url'] = source_url
        if source_stage:
            job['source_stage'] = source_stage
        if source_inspection_id:
            job['source_inspection_id'] = source_inspection_id
        if discovery:
            job['discovery'] = discovery
        with self.store.engine.begin() as conn:
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            from prism.user_access import job_allowed
            if not job_allowed(conn, workspace, job):
                raise ValueError('You do not have access to this research action.')
            parent = None
            from prism.testing import is_test_instance, available_source_slots
            if is_test_instance() and kind == 'candidate' and not discovery and source_stage != 'inspect':
                for source_id in ids:
                    if available_source_slots(conn, workspace, source_id) == 0:
                        raise ValueError('Test limit reached: this source already has 3 candidates or pending results. Reset test data to search it again.')
            if source_inspection_id:
                raw = conn.execute(select(jobs).where(jobs.c.id == source_inspection_id,
                                                      jobs.c.workspace == workspace)).mappings().first()
                parent = self.store.decode(raw) if raw else None
                self._validate_inspection(parent, actor)
                previous = parent.get('candidate_search_job_id')
                if previous and not retry_source:
                    return previous
                source = parent['source_preview']
                if ids != [source['id']] or source_url != parent['source_url']:
                    raise ValueError('Candidate search must use the source reviewed in stage 1.')
                raw_source = conn.execute(select(sources).where(sources.c.id == source['id'], sources.c.workspace == workspace)).mappings().first()
                saved = self.store.decode(raw_source) if raw_source else None
                if saved and saved.get('deleted_at'):
                    raise ValueError('This source is in Deleted sources. Restore it before searching it again.')
                job.update(source_preview=source, source_note=parent.get('source_note', ''))
            active = conn.execute(select(jobs.c.id).where(jobs.c.workspace == workspace, jobs.c.actor == actor,
                                                         jobs.c.status.in_(['queued', 'running']))).first()
            if active:
                raise ValueError('A search is already active in this workspace. Wait for it to finish or use Stop search.')
            if kind == 'candidate' and not discovery and source_stage != 'inspect' and (
                    set(ids) & search_history.active_source_scans(self.store, conn, workspace)):
                raise ValueError('A search is already running for a selected source. Wait for it to finish before continuing.')
            self.store._put(conn, jobs, workspace, job, status='queued', actor=actor)
            if parent:
                parent['candidate_search_job_id'] = job['id']
                self.store._put(conn, jobs, workspace, parent, expected=parent['_revision'], status=parent['status'], actor=actor)
        if os.getenv('SOURCING_EXECUTION_MODE', 'local') == 'local':
            self.pool.submit(self.run, workspace, job['id'])
        else:
            self.start_worker(workspace, job['id'])
        return job['id']

    @staticmethod
    def can_start_worker(job):
        from prism import research_dispatch
        return (os.getenv('SOURCING_EXECUTION_MODE') == 'external' and research_dispatch.configured()
                and job['status'] == 'queued'
                and job.get('next_worker_start_at', '') <= now())

    def start_worker(self, workspace, job_id):
        from prism import research_dispatch
        if not research_dispatch.configured():
            return
        # Claim the launch before calling Google so simultaneous sessions cannot
        # dispatch the same search. Keep the persisted search available on failure.
        with self.store.engine.begin() as conn:
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            raw = conn.execute(select(jobs).where(jobs.c.id == job_id, jobs.c.workspace == workspace)).mappings().first()
            job = self.store.decode(raw) if raw else None
            if not job or not self.can_start_worker(job):
                return
            deadline = (datetime.now(timezone.utc) + timedelta(minutes=3)).isoformat()
            job.update(next_worker_start_at=deadline, message='Waiting for research worker')
            self.store._put(conn, jobs, workspace, job, expected=job['_revision'], status='queued', actor=job['actor'])
        try:
            research_dispatch.start()
        except Exception as exc:
            logging.warning('Research worker could not be started (%s).', type(exc).__name__)
            with self.store.engine.begin() as conn:
                conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
                raw = conn.execute(select(jobs).where(jobs.c.id == job_id, jobs.c.workspace == workspace)).mappings().first()
                job = self.store.decode(raw) if raw else None
                if job and job['status'] == 'queued' and job.get('next_worker_start_at') == deadline:
                    job.update(next_worker_start_at=(datetime.now(timezone.utc) + timedelta(seconds=15)).isoformat(),
                               message='Research is saved. If it stays queued, use Start worker to try again.')
                    self.store._put(conn, jobs, workspace, job, expected=job['_revision'], status='queued', actor=job['actor'])

    def _update_active(self, workspace, id, change, *, statuses=('running',), results=None,
                       scan_update=None, inspection_page=None, searched_source_id=None, log_entries=()):
        # Serialize stops with result commits, including the pending rows and
        # job counters in one transaction. Never hold this lock during a request.
        with self.store.engine.begin() as conn:
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            raw = conn.execute(select(jobs).where(jobs.c.id == id, jobs.c.workspace == workspace)).mappings().first()
            if not raw or raw['status'] not in statuses:
                return None
            if statuses == ('queued',) and os.getenv('SOURCING_EXECUTION_MODE') == 'external':
                running = conn.scalar(select(func.count()).select_from(jobs).where(jobs.c.status == 'running'))
                if running >= max(1, min(10, int(os.getenv('PRISM_MAX_WORKERS', '2')))):
                    return None
            job = self.store.decode(raw)
            from prism.user_access import job_allowed
            if not job_allowed(conn, workspace, job):
                job.update(status='cancelled', message='Research stopped because the account no longer has access.',
                           updated_at=now(), finished_at=now())
                self.store._put(conn, jobs, workspace, job, expected=job['_revision'],
                                status=job['status'], actor=job['actor'])
                return None
            if inspection_page is not None:
                self.store._put(conn, source_pages, workspace, {'id': id, 'page': inspection_page})
            if results is not None:
                if job.get('enrichment_mode'):
                    from prism.candidate_audit import CandidateAudit
                    audit_change = CandidateAudit(workspace, job['actor'], 'Profile enrichment', automated=True, run_id=id)
                    staged = []
                    for result in results:
                        raw_candidate = conn.execute(select(candidates).where(candidates.c.workspace == workspace,
                            candidates.c.id == result['id'])).mappings().first()
                        if not raw_candidate:
                            continue
                        current = self.store.decode(raw_candidate)
                        if current.get('deleted_at'):
                            continue
                        saved, event = stage_enrichment(workspace, current, result['_enrichment_base'], result['_enrichment_result'],
                            result['_enrichment_action'], job_id=id, previous_results=job.get('enrichment_results', []))
                        self.store._put(conn, candidates, workspace, saved, expected=current['_revision'],
                                        audit_change=audit_change)
                        staged.append(result['id'])
                        report = {'id': result['id'], 'name': saved.get('name', ''),
                            'organization': saved.get('organization', ''), **event}
                        job.setdefault('enrichment_results', []).append(report)
                    audit_change.write(conn)
                else:
                    staged = self.store._stage(conn, workspace, job['kind'], results, job_id=id)
                job['result_ids'] = list(dict.fromkeys([*job.get('result_ids', []), *staged]))
                job['results'] = len(job['result_ids'])
            if scan_update:
                source_id, scan = scan_update
                coverage = self.store._save_source_scan(conn, workspace, source_id, scan)
                job.setdefault('coverage', {})[source_id] = coverage
            change(job)
            job['updated_at'] = now()
            if searched_source_id:
                self.store._record_source_search(conn, workspace, searched_source_id, job['updated_at'])
                preview = job.get('source_preview') or {}
                if preview.get('id') == searched_source_id:
                    preview['last_searched_at'] = job['updated_at']
            if job['status'] in {'completed', 'partial', 'failed', 'cancelled'}:
                job['finished_at'] = job['updated_at']
            if log_entries:
                entries = log_entries(job) if callable(log_entries) else log_entries
                search_history.record(self.store, conn, {**job, 'workspace': workspace}, entries)
            self.store._put(conn, jobs, workspace, job, expected=job['_revision'], status=job['status'], actor=job['actor'])
            return job

    def run(self, workspace, id):
        job = self._update_active(workspace, id, lambda job: job.update(
            status='running', worker_heartbeat=now(), message=f'Processing 1 of {job["total"]}', processing=1), statuses=('queued',))
        if not job:
            return
        table = sources if job['kind'] == 'candidate' else candidates
        try:
            providers = None if TEST_MODE else Providers(self.settings, workspace, job['config'],
                cancelled=lambda: (self.store.get(jobs, workspace, id) or {}).get('status') != 'running')
            if providers is not None:
                providers.usage_feature = ('Source discovery' if job.get('source_url') else 'Candidate search') if job['kind'] == 'candidate' else 'Profile enrichment'
                providers.on_usage_limit = lambda event: self._record_usage_limit(workspace, id, event)
                if workspace == 'founders' and job.get('discovery'):
                    providers.candidate_history = [
                        *self.store.list(candidates, workspace),
                        *[{**row, 'id': row['entity_id']} for row in self.store.list(pending, workspace, kind='candidate')],
                    ]
                    providers.known_founders = providers.candidate_history
                    providers.university_sources = self.store.list(sources, workspace)
                providers.source_progress = {}
                providers.progress = lambda message: self._update_active(workspace, id, lambda run: run.update(message=message))
                providers.warning = lambda message: self._update_active(workspace, id,
                    lambda run: run['errors'].append(message) if message not in run['errors'] else None)
            if job['kind'] == 'contact':
                return self._run_contacts(workspace, job, providers)
            for index, entity_id in enumerate(job['ids']):
                discovery_task = next((t for t in job.get('discovery', []) if t['id'] == entity_id), None)
                record = discovery_task or self.store.get(table, workspace, entity_id)
                started_at = now()
                source_entry = None
                if not discovery_task and (record or job.get('source_url')):
                    target = record or {'url': job['source_url'], 'name': job['source_url']}
                    kind = 'Source inspection' if job.get('source_stage') == 'inspect' else 'Seed source search'
                    source_entry = search_history.target(workspace, entity_id, target, kind, started_at)
                job = self._update_active(workspace, id, lambda job: job.update(
                    processing=index + 1, message=f'Processing {index + 1} of {job["total"]}'),
                    log_entries=[{**source_entry, 'status': 'running'}] if source_entry else [])
                if not job:
                    return
                prior_errors = set(job.get('errors', []))
                if providers is not None:
                    providers.usage_subject = (record or {}).get('name') or job.get('source_url') or entity_id
                results, errors = [], []
                searched_source_id = None
                try:
                    initial_page = None
                    if job.get('source_url'):
                        if job.get('source_inspection_id'):
                            inspection = self.store.get(jobs, workspace, job['source_inspection_id'])
                            self._validate_inspection(inspection, job['actor'])
                            snapshot = self.store.get(source_pages, workspace, inspection['id'])
                            record = dict(inspection['source_preview'])
                            initial_page = snapshot['page'] if snapshot else inspection.get('source_page')
                            note = inspection.get('source_note', '')
                            saved = self.store.get(sources, workspace, record['id'], include_deleted=True)
                            if saved and saved.get('deleted_at'):
                                raise ValueError('This source is in Deleted sources. Restore it before searching it again.')
                        elif TEST_MODE:
                            from .simulation import source_from_url
                            record = source_from_url(self.store, workspace, job['source_url'])
                            note = ''
                            initial_page = None
                            if job.get('source_stage') == 'inspect':
                                from .simulation import catalog
                                _, people = catalog()
                                count = sum(row['source_id'] == record['id'] for row in people[workspace])
                                record['candidate_count'] = {'count': count, 'complete': True,
                                    'scope': 'Fictitious source', 'note': 'Simulated candidate count; no real research was performed.'}
                        else:
                            record, initial_page, note = inspect_source(job['source_url'], workspace, providers)
                        record['id'] = entity_id
                        if providers is not None:
                            providers.usage_subject = record.get('name') or job['source_url']
                        if job.get('source_stage') == 'inspect':
                            def inspected(run):
                                run.update(source_preview=record, source_page_saved=initial_page is not None, source_note=note,
                                    source_inspection_completed=True, completed=1, searched=1,
                                    status='completed', message='Source inspection complete · Ready to review')
                                if providers is not None:
                                    run['search_attempts'] = getattr(providers, 'search_attempts', [])[-200:]
                                    run['crawl_attempts'] = getattr(providers, 'crawl_attempts', [])[-200:]
                            inspected_entry = search_history.target(workspace, entity_id, record, 'Source inspection', started_at)
                            job = self._update_active(workspace, id, inspected, inspection_page=initial_page,
                                log_entries=[{**inspected_entry, 'status': 'completed', 'note': note}])
                            if job:
                                self.store.log(workspace, 'Source inspected', record['name'], job['actor'])
                            return
                        job = self._update_active(workspace, id, lambda run: run.update(
                            source_preview=record, source_note=note, message='Source details found · Searching candidates'))
                        if not job:
                            return
                    if not record:
                        errors.append('A selected record is no longer available.')
                    elif job['kind'] == 'candidate':
                        from prism.testing import is_test_instance, available_source_slots
                        if is_test_instance() and job.get('source_stage') != 'inspect':
                            with self.store.engine.connect() as check:
                                if available_source_slots(check, workspace, record['id']) == 0:
                                    raise ValueError('This test source already has 3 candidates or pending results. Reset test data to search it again.')
                        if providers is not None:
                            from .startup_roster import source_scan_key
                            providers.source_progress[record['id']] = self.store.pref(source_scan_key(workspace, record['id']), {})
                        if discovery_task:
                            if TEST_MODE:
                                from .simulation import discover_judges, discover_startups
                                results = (discover_startups(self.store, discovery_task) if workspace == 'founders'
                                           else discover_judges(self.store, discovery_task))
                            else:
                                if workspace == 'founders':
                                    from .startup_discovery import discover
                                else:
                                    from .judge_discovery import discover
                                results = discover(discovery_task, providers)
                        elif TEST_MODE:
                            from .simulation import search_candidates
                            results = search_candidates(self.store, workspace, record)
                        else:
                            results = (page_candidates(record, workspace, providers, page=initial_page)
                                       if initial_page is not None else page_candidates(record, workspace, providers))
                        results = [{**row, 'source_id': row.get('source_id', record['id']) if discovery_task else record['id'],
                                    'source_name': row.get('source_name', record['name']) if discovery_task else record['name']}
                                   for row in results]
                        if not discovery_task:
                            searched_source_id = record['id']
                except Exception as exc:
                    # Provider errors are deliberately sanitised before reaching the UI.
                    message = str(exc) if isinstance(exc, ValueError) else f'{type(exc).__name__}: this item could not be processed.'
                    errors.append(f'{(record or {}).get("name", entity_id)}: {message}')

                def complete_item(job):
                    job.update(completed=index + 1, searched=job.get('searched', 0) + bool(record))
                    job['errors'].extend(errors)
                    if providers is not None:
                        job['search_attempts'] = getattr(providers, 'search_attempts', [])[-200:]
                        job['crawl_attempts'] = getattr(providers, 'crawl_attempts', [])[-200:]

                def search_entries(run):
                    if discovery_task:
                        criteria = ' 路 '.join(str(discovery_task.get(key) or '') for key in ('name', 'keywords') if discovery_task.get(key))
                        return search_history.discoveries(workspace, results, started_at, criteria)
                    if source_entry is None:
                        return []
                    if record:
                        entry = search_history.target(workspace, entity_id, record, source_entry['search_type'], started_at)
                    else:
                        entry = source_entry
                    new_errors = [error for error in run.get('errors', []) if error not in prior_errors]
                    coverage = run.get('coverage', {}).get(entity_id)
                    status = ('partial' if results or coverage else 'failed') if new_errors else 'completed'
                    return [{**search_history.source_result(entry, results, status), 'errors': new_errors,
                             **({'coverage': coverage} if coverage else {})}]

                scan = getattr(providers, 'source_scan_updates', {}).pop(entity_id, None) if providers is not None else None
                job = self._update_active(workspace, id, complete_item, results=results,
                                          scan_update=(entity_id, scan) if scan else None,
                                          searched_source_id=searched_source_id, log_entries=search_entries)
                if not job:
                    return

            def finish(job):
                job.update(status='completed' if not job['errors'] else 'partial' if job['results'] or job.get('coverage') else 'failed',
                           message=f'{job["results"]} result(s) pending review')

            job = self._update_active(workspace, id, finish)
        except Exception:
            job = self._update_active(workspace, id, lambda job: job.update(
                status='failed', message='The run stopped unexpectedly. Saved results remain available.'))
        if job:
            self.store.log(workspace, 'Research ' + job['status'], job['message'], job['actor'])
        return job

    def _run_contacts(self, workspace, job, providers):
        if not job.get('enrichment_mode'):
            job = self._update_active(workspace, job['id'], lambda run: run.update(enrichment_mode='missing'))
            if not job:
                return
        actions = ordered_actions(job.get('operations', [job['operation']]))
        states, baselines, traces, attempted, missing = {}, {}, {}, set(), set()
        for stage, action in enumerate(actions):
            for index, entity_id in enumerate(job['ids']):
                def progress(run):
                    run.update(processing=index + 1, contact_stage=action, stage_index=stage + 1,
                               stage_total=len(actions), message=f'{action} · {index + 1} of {run["total"]}')
                errors = []
                current = self.store.get(candidates, workspace, entity_id)
                started_at = now()
                step = {'action': action, 'at': started_at}
                if not current:
                    if entity_id not in missing:
                        errors.append('A selected candidate is no longer available.')
                        missing.add(entity_id)
                    step.update(status='failed', reason='Candidate is no longer available.')
                    row = None
                else:
                    traces.setdefault(entity_id, [])
                    baselines.setdefault(entity_id, dict(current))
                    states.setdefault(entity_id, dict(current))
                    person = dict(current)
                    baseline = baselines[entity_id]
                    if (entity_id in states and all(current.get(k) == baseline.get(k) for k in ('name', 'organization', 'email'))):
                        # Verify the address found in this run even while its
                        # replacement is awaiting the user's comparison decision.
                        from .contact_actions import MAILBOX_FIELDS
                        person.update({k: states[entity_id][k] for k in MAILBOX_FIELDS if k in states[entity_id]})
                    if providers is not None:
                        providers.usage_feature = action
                        providers.usage_subject = person.get('name', entity_id)
                    base = dict(current)
                    if action in PROFILE_ACTIONS and not needs_research(workspace, person, action, job.get('enrichment_mode', 'missing')):
                        step.update(status='skipped', reason='Existing checked information retained.')
                    elif not eligible(person, action):
                        step.update(status='skipped', reason='Individual mailbox already available.' if action == 'Infer email'
                                    else 'No individual mailbox available.')
                    else:
                        if workspace == 'founders' and action == 'Profile research':
                            from .founder_discovery import missing_founder
                            step['identity_research'] = missing_founder(person.get('name', ''), person.get('organization', ''))
                        entry = search_history.target(workspace, entity_id, current, 'Profile enrichment', started_at)
                        job = self._update_active(workspace, job['id'], progress, log_entries=[{**entry, 'status': 'running'}])
                        if not job:
                            return
                        attempted.add(entity_id)
                        try:
                            if action in PROFILE_ACTIONS and TEST_MODE:
                                from .simulation import enrich_profile
                                result = enrich_profile(workspace, person, action)
                            elif action in PROFILE_ACTIONS:
                                result = research_profile(workspace, person, action, providers, mode=job['enrichment_mode'])
                            elif TEST_MODE:
                                from .simulation import research_contact as simulated_contact
                                result = simulated_contact(self.store, workspace, dict(person), action)
                            else:
                                result = research_contact(dict(person), action, providers)
                            states[entity_id] = preserve_mailbox(person, {**person, **result, 'id': entity_id}, action)
                            if result.get('enrichment_errors'):
                                errors.extend(result['enrichment_errors'])
                            step.update(status='completed', partial=bool(result.get('enrichment_errors')),
                                        errors=result.get('enrichment_errors', []))
                        except SearchStopped:
                            return
                        except Exception as exc:
                            message = str(exc) if isinstance(exc, ValueError) else f'{type(exc).__name__}: this action could not be completed.'
                            errors.append(f'{person.get("name", entity_id)} · {action}: {message}')
                            step.update(status='failed', reason=message)
                    traces[entity_id].append(step)
                    row = {**states[entity_id], 'contact_steps': list(traces[entity_id])}
                    # Save findings from a successful provider call even if some supporting requests failed.
                    if step['status'] == 'completed':
                        row = {**row, '_enrichment_base': base, '_enrichment_action': action,
                            '_enrichment_result': result if action in PROFILE_ACTIONS else states[entity_id]}
                    else:
                        row = None
                    states[entity_id] = row if row is not None else dict(person)

                def complete(run):
                    progress(run)
                    run['errors'].extend(error for error in errors if error not in run['errors'])
                    run['searched'] = len(attempted)
                    if stage == len(actions) - 1:
                        run['completed'] = index + 1
                    if providers is not None:
                        run['search_attempts'] = getattr(providers, 'search_attempts', [])[-200:]
                        run['crawl_attempts'] = getattr(providers, 'crawl_attempts', [])[-200:]
                def search_entries(run):
                    if entity_id not in attempted:
                        return []
                    snapshot = current or baselines[entity_id]
                    report = next((report for report in reversed(run.get('enrichment_results', []))
                                   if report['id'] == entity_id and report.get('action') == action), None) if row else None
                    if report:
                        snapshot = {**snapshot, 'name': report.get('name') or snapshot.get('name'),
                                    'organization': report.get('organization') or snapshot.get('organization')}
                        step['summary'] = search_history.enrichment_summary(report)
                    entry = search_history.target(workspace, entity_id, snapshot, 'Profile enrichment', started_at)
                    return [{**entry, 'status': 'running', 'step': step, 'final': stage == len(actions) - 1}]

                job = self._update_active(workspace, job['id'], complete,
                    results=[row] if row is not None and entity_id in attempted else [], log_entries=search_entries)
                if not job:
                    return
                if row is not None and job.get('enrichment_results'):
                    report = job['enrichment_results'][-1]
                    if report.get('id') == entity_id:
                        baselines[entity_id].update(report.get('automatic_identity') or {})
        def finish(run):
            run.update(status='completed' if not run['errors'] else 'partial' if run['results'] else 'failed',
                       message=f'Findings for {run["results"]} candidate(s) are ready for review' if run.get('enrichment_mode')
                       else f'{run["results"]} result(s) pending review')
        job = self._update_active(workspace, job['id'], finish)
        if job:
            self.store.log(workspace, 'Research ' + job['status'], job['message'], job['actor'])
        return job

    def cancel(self, workspace, id):
        job = self._update_active(workspace, id, lambda job: job.update(
            status='cancelled', message=f'Search stopped · findings for {job["results"]} candidate(s) retained for review' if job.get('enrichment_mode')
            else f'Search stopped · {job["results"]} result(s) pending review'),
            statuses=('queued', 'running'))
        if job:
            self.store.log(workspace, 'Search stopped', job['message'], job['actor'])
        return job or self.store.get(jobs, workspace, id)
