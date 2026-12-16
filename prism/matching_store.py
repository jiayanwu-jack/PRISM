"""Persist local cohorts, immutable run inputs and reviewed panel revisions."""
from datetime import datetime, timezone
from threading import Lock
from time import monotonic
from uuid import uuid4

from sqlalchemy import JSON, Column, ForeignKey, Integer, MetaData, String, Table, Text, delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from prism import matching
from prism.matching_job import MatchingJob

metadata = MetaData()
cohorts = Table('prism_matching_cohorts', metadata,
                Column('id', String(32), primary_key=True),
                Column('name', String(100), nullable=False),
                Column('revision', Integer, nullable=False),
                Column('data', JSON, nullable=False))
runs = Table('prism_matching_runs', metadata,
             Column('id', String(32), primary_key=True),
             Column('cohort_id', ForeignKey(cohorts.c.id), nullable=False, index=True),
             Column('input_revision', Integer, nullable=False),
             Column('created_at', String(40), nullable=False),
             Column('actor', String(300), nullable=False),
             Column('revision', Integer, nullable=False),
             Column('inputs', JSON, nullable=False),
             Column('result', JSON, nullable=False))
# Requests for the worker of online PRISM (``prism.cloud_work``). Desktop runs stay in the app's own process.
jobs = Table('prism_matching_jobs', metadata,
             Column('id', String(32), primary_key=True),
             Column('cohort_id', String(32), nullable=False),
             Column('input_revision', Integer, nullable=False),
             Column('keep_from', String(32), nullable=False, default=''),
             Column('actor', String(320), nullable=False),
             Column('state', String(16), nullable=False, index=True),
             Column('error', Text, nullable=False, default=''),
             Column('run_id', String(32), nullable=False, default=''),
             Column('created_at', String(40), nullable=False),
             Column('heartbeat', String(40), nullable=False, default=''),
             Column('finished_at', String(40), nullable=False, default=''))


def timestamp(precision='seconds'):
    return datetime.now(timezone.utc).isoformat(timespec=precision)


class MatchingStore:
    def __init__(self, engine):
        self.engine = engine
        # The app shares one store between sessions, so every session sees the same run and the same check.
        self.job, self._checks, self._starting = None, {}, Lock()
        metadata.create_all(engine)

    @property
    def locked(self):
        """Whether a background run is using the saved inputs and drafts, so nothing may change."""
        job = self.job
        return job is not None and job.running

    def _guard_unlocked(self):
        if self.locked:
            raise ValueError('Matching is running, so nothing can be changed yet. Stop it in Run matching or wait for it to finish.')

    def start(self, cohort, actor, keep_from=None):
        """Build a new draft in the background. Only one run at a time."""
        with self._starting:
            self._guard_unlocked()
            self.job = MatchingJob(lambda solve: self.generate(cohort, actor, keep_from, solve), cohort['id'], actor).start()
        return self.job

    def quick_check(self, cohort):
        """Check whether every required seat can be filled, and keep the answer for the other tabs."""
        if (known := self.checked(cohort)) is None:
            known = matching.seat_check(cohort['data']) | {'at': timestamp()}
            self._checks[cohort['id']] = (cohort['revision'], known)
        return known

    def checked(self, cohort):
        """The last quick check, or None when nothing was checked since the inputs or rules changed."""
        revision, known = self._checks.get(cohort['id'], (None, None))
        return known if revision == cohort['revision'] else None

    def rosters(self):
        """Open the local roster automatically while retaining previously saved rosters."""
        saved = self._list_rosters()
        if saved:
            return saved
        data = {'startups': [], 'judges': [], 'conflicts': [], 'settings': matching.default_settings()}
        try:
            with self.engine.begin() as conn:
                conn.execute(insert(cohorts).values(id='default', name='LKYGBPC 2027', revision=0, data=data))
        except IntegrityError:
            # A second local session may have opened the workspace first.
            if not (saved := self._list_rosters()):
                raise
            return saved
        return self._list_rosters()

    def _list_rosters(self):
        with self.engine.connect() as conn:
            rows = [dict(row) for row in conn.execute(select(cohorts).order_by(cohorts.c.name, cohorts.c.id)).mappings()]
        # Saved rosters may predate the current judge fields; the next save stores the migrated form.
        return [row | {'data': matching.migrate(row['data'])} for row in rows]

    def save_data(self, cohort, data):
        matching.validate_inputs(data)
        if cohort['data'] == data:
            return
        self._guard_unlocked()
        with self.engine.begin() as conn:
            result = conn.execute(update(cohorts).where(cohorts.c.id == cohort['id'],
                                                       cohorts.c.revision == cohort['revision'])
                                  .values(data=data, revision=cohorts.c.revision + 1))
            if not result.rowcount:
                raise ValueError('The roster changed in another session. Reload it and try again.')

    def upsert(self, cohort, kind, records, source=None):
        """Add or update records; ``source`` notes the imported file so Inputs can name it."""
        existing = {matching.row_key(kind, row): row for row in cohort['data'][kind]}
        existing.update({matching.row_key(kind, row): row for row in records})
        data = cohort['data'] | {kind: list(existing.values())}
        if source:
            data['imports'] = (cohort['data'].get('imports') or {}) | {kind: source}
        self.save_data(cohort, data)

    def remove(self, cohort, kind, key):
        rows = [row for row in cohort['data'][kind] if matching.row_key(kind, row) != key]
        data = cohort['data'] | {kind: rows}
        if kind != 'conflicts':
            # Conflicts belong to their startup and judge profiles and go with them.
            field = matching.FIELDS[kind][0]
            data['conflicts'] = [row for row in data['conflicts'] if row[field].casefold() != key[0]]
        self.save_data(cohort, data)

    def remove_many(self, cohort, kind, ids):
        """Delete several startups or judges by ID in one save, with the conflicts recorded for them."""
        field = matching.FIELDS[kind][0]
        ids = {str(key).casefold() for key in ids}
        data = cohort['data'] | {kind: [row for row in cohort['data'][kind] if row[field].casefold() not in ids]}
        data['conflicts'] = [row for row in data['conflicts'] if row[field].casefold() not in ids]
        self.save_data(cohort, data)

    def save_judge(self, cohort, judge, conflicts):
        """Save a judge profile together with the conflicts organisers recorded for that judge."""
        key = matching.row_key('judges', judge)
        judges = {matching.row_key('judges', row): row for row in cohort['data']['judges']} | {key: judge}
        others = [row for row in cohort['data']['conflicts'] if row['judge_id'].casefold() != key[0]]
        self.save_data(cohort, cohort['data'] | {'judges': list(judges.values()), 'conflicts': others + conflicts})

    def clear(self, cohort):
        """Delete every profile, conflict and draft for a new cycle. The settings stay. This cannot be undone."""
        self._guard_unlocked()
        data = {'startups': [], 'judges': [], 'conflicts': [], 'settings': cohort['data']['settings']}
        with self.engine.begin() as conn:
            changed = conn.execute(update(cohorts).where(cohorts.c.id == cohort['id'], cohorts.c.revision == cohort['revision'])
                                   .values(data=data, revision=cohorts.c.revision + 1))
            if not changed.rowcount:
                raise ValueError('The roster changed in another session. Reload it and try again.')
            conn.execute(delete(runs).where(runs.c.cohort_id == cohort['id']))

    def list_runs(self, cohort_id):
        fields = (runs.c.id, runs.c.input_revision, runs.c.created_at, runs.c.actor)
        with self.engine.connect() as conn:
            query = select(*fields).where(runs.c.cohort_id == cohort_id).order_by(runs.c.created_at.desc(), runs.c.id.desc())
            return [dict(row) for row in conn.execute(query).mappings()]

    def get_run(self, run_id):
        with self.engine.connect() as conn:
            run = dict(conn.execute(select(runs).where(runs.c.id == run_id)).mappings().one())
        # A draft made before a rule was added was built with that rule's default.
        return run | {'inputs': matching.migrate(run['inputs'])}

    def last_complete(self, cohort_id):
        """The newest complete draft, or None. Failed drafts hold no approvals, so approvals are carried from this one."""
        for row in self.list_runs(cohort_id):
            run = self.get_run(row['id'])
            if run['result']['status'] == 'ready':
                return run
        return None

    def generate(self, cohort, actor, keep_from=None, solve=matching.solve, on_save=None):
        """Build a new draft. With ``keep_from`` (a run id), approved panels that still fit stay exactly as approved.

        ``on_save`` receives the connection and the new run id, and can still reject the draft.
        """
        started, data = monotonic(), cohort['data']
        result = carried = None
        if keep_from:
            previous = self.get_run(keep_from)
            if previous['cohort_id'] != cohort['id']:
                raise ValueError('Approvals can only be kept from a draft of the same roster.')
            keep, reopened = matching.carry_plan(data, previous)
            prefer = {(edge['startup_id'], edge['judge_id'], edge['panel_role']) for edge in previous['result']['edges']}
            # When the kept panels together leave no complete draft, release the newest approvals in growing batches.
            order, step = list(keep), 1
            while keep:
                result = solve(data, keep, prefer)
                if result['status'] == 'ready':
                    break
                released, order = order[-step:], order[:-step]
                step *= 2
                reopened += [{'startup_id': key, 'startup_name': keep.pop(key)[0]['startup_name'],
                              'reason': 'Keeping this panel left no complete draft under the current rules'}
                             for key in reversed(released)]
                result = None
            result = result or solve(data, prefer=prefer)
            at = timestamp()
            approved = {key: previous['result']['approved'][key] | {'kept_from': keep_from} for key in keep}
            changed, moved = matching.redraft_changes(previous, result, keep)
            carried = {'from_run': keep_from, 'kept': list(keep), 'reopened': reopened,
                       'changed_panels': changed, 'load_changes': moved}
            history = [*({'action': 'Kept approval', 'startup_id': key, 'actor': actor, 'at': at,
                          'detail': f'Carried from draft {keep_from[:6]}'} for key in keep),
                       *({'action': 'Reopened panel', 'startup_id': row['startup_id'], 'actor': actor, 'at': at,
                          'detail': row['reason']} for row in reopened)]
            result |= {'approved': approved, 'history': history, 'carried': carried}
        else:
            result = solve(data) | {'approved': {}, 'history': []}
        result['seconds_taken'] = round(monotonic() - started, 1)
        key = uuid4().hex
        with self.engine.begin() as conn:
            self._guard_inputs(conn, cohort['id'], cohort['revision'])
            # Drafts are ordered by this time, so two made within one second must still differ.
            conn.execute(insert(runs).values(id=key, cohort_id=cohort['id'], input_revision=cohort['revision'],
                                             created_at=timestamp('microseconds'), actor=actor, revision=0, result=result,
                                             inputs=cohort['data'] | {'catalog_version': matching.CATALOG['version']}))
            if on_save:
                on_save(conn, key)
        return key

    @staticmethod
    def _guard_inputs(conn, cohort_id, revision):
        # Keep the cohort revision stable until the run write commits.
        touched = conn.execute(update(cohorts).where(cohorts.c.id == cohort_id, cohorts.c.revision == revision)
                               .values(revision=cohorts.c.revision))
        if not touched.rowcount:
            raise ValueError('The roster inputs changed. Generate a new draft using the current profiles and settings.')

    def _save_run(self, run, result, action, startup_ids, actor, detail=''):
        self._guard_unlocked()
        at = timestamp()
        ids = [startup_ids] if isinstance(startup_ids, str) else list(startup_ids)
        events = [{'action': action, 'startup_id': key, 'actor': actor, 'detail': detail, 'at': at} for key in ids]
        result = result | {'history': [*run['result']['history'], *events]}
        with self.engine.begin() as conn:
            self._guard_inputs(conn, run['cohort_id'], run['input_revision'])
            changed = conn.execute(update(runs).where(runs.c.id == run['id'], runs.c.revision == run['revision'])
                                   .values(result=result, revision=runs.c.revision + 1))
            if not changed.rowcount:
                raise ValueError('Another session updated this draft. Review the current assignments and try again.')

    @staticmethod
    def _check_approvable(run, startup_id):
        result, required = run['result'], set(matching.required_roles(run['inputs']['settings']))
        panel = [edge for edge in result['edges'] if edge['startup_id'] == startup_id]
        if result['status'] != 'ready' or {edge['panel_role'] for edge in panel if edge['assignment_type'] == 'MANDATORY'} != required:
            raise ValueError('Both matching stages and every required seat must be complete before approval.')
        if startup_id in result['approved']:
            raise ValueError('This panel is already approved.')
        return any(edge.get('rule_violation') for edge in panel)

    def approve(self, run, startup_id, actor, note=''):
        result = run['result']
        if self._check_approvable(run, startup_id):
            note = matching.required(note, 'Review reason for the flagged exceptions')
        self._save_run(run, result | {'approved': result['approved'] | {startup_id: {'actor': actor, 'at': timestamp(), 'note': note}}},
                       'Approved panel', startup_id, actor, note)

    def approve_many(self, run, startup_ids, actor):
        """Approve several unflagged panels in one write; flagged panels need an individual reason."""
        result = run['result']
        startup_ids = list(dict.fromkeys(startup_ids))
        if not startup_ids:
            raise ValueError('Select at least one panel to approve.')
        names = {row['startup_id']: row['startup_name'] for row in run['inputs']['startups']}
        for key in startup_ids:
            if key not in names:
                raise ValueError('A selected panel is not part of this run.')
            if self._check_approvable(run, key):
                raise ValueError(f'{names[key]} has flagged exceptions. Approve it on its own with a reason.')
        at = timestamp()
        approved = result['approved'] | {key: {'actor': actor, 'at': at, 'note': ''} for key in startup_ids}
        self._save_run(run, result | {'approved': approved}, 'Approved panel', startup_ids, actor,
                       f'Bulk approval of {len(startup_ids)} panels' if len(startup_ids) > 1 else '')

    def reopen(self, run, startup_id, actor):
        result = run['result']
        approved = result['approved'].copy()
        if approved.pop(startup_id, None) is None:
            raise ValueError('This panel is already open.')
        self._save_run(run, result | {'approved': approved}, 'Reopened panel', startup_id, actor)

    def replace(self, run, assignment_id, judge_id, actor):
        result = run['result']
        replacement = next((edge for edge in matching.replacement_options(run['inputs'], result, assignment_id)
                            if edge['judge_id'] == judge_id), None)
        if replacement is None:
            raise ValueError('This replacement cannot be applied under the current constraints.')
        previous = next(edge for edge in result['edges'] if edge['assignment_id'] == assignment_id)
        edges = [replacement if edge['assignment_id'] == assignment_id else edge for edge in result['edges']]
        detail = f"{previous['judge_name']} → {replacement['judge_name']} ({replacement['panel_role']})"
        self._save_run(run, result | {'edges': edges}, 'Replaced judge', replacement['startup_id'], actor, detail)

    def swap(self, run, assignment_id, judge_id, actor):
        """Exchange the outgoing judge with a full-load judge from another panel, keeping both workloads unchanged."""
        result = run['result']
        option = next((row for row in matching.replacement_review(run['inputs'], result, assignment_id)['options']
                       if row['judge_id'] == judge_id and row['action'] == 'swap'), None)
        if option is None:
            raise ValueError('This swap cannot be applied under the current constraints.')
        previous = next(edge for edge in result['edges'] if edge['assignment_id'] == assignment_id)
        changed = {assignment_id: option['edge'], option['swap_edge']['assignment_id']: option['swap_edge']}
        edges = [changed.get(edge['assignment_id'], edge) for edge in result['edges']]
        detail = (f"{previous['judge_name']} ↔ {option['judge_name']} ({previous['panel_role']}); "
                  f"{previous['judge_name']} moves to {option['swap_from']['startup_name']} ({option['swap_from']['panel_role']})")
        self._save_run(run, result | {'edges': edges}, 'Swapped judges',
                       [previous['startup_id'], option['swap_from']['startup_id']], actor, detail)

    def edit_judge(self, run, judge_id, remove_ids, add_startups, actor):
        """Apply one judge's workload draft: drop additional seats and add the judge to further panels, in one write."""
        result = run['result']
        if result['status'] != 'ready':
            raise ValueError('Workload changes need a complete draft. Run matching again first.')
        remove_ids = set(remove_ids)
        edges = []
        changed = []
        for edge in result['edges']:
            if edge['assignment_id'] not in remove_ids:
                edges.append(edge)
                continue
            if edge['judge_id'] != judge_id or edge['assignment_type'] != 'ADDITIONAL':
                raise ValueError('Only additional seats can be removed here. Replace a required judge from Panels.')
            if edge['startup_id'] in result['approved']:
                raise ValueError(f"{edge['startup_name']} is approved. Reopen its panel before changing its judges.")
            changed.append(edge)
        kept = len(edges)
        edges = matching.add_seats(run['inputs'], result | {'edges': edges}, judge_id, add_startups)
        added = edges[kept:]
        if not changed and not added:
            raise ValueError('There are no workload changes to save.')
        name = (changed or added)[0]['judge_name']
        detail = '; '.join([*(f"{name} removed (Additional)" for _ in changed), *(f"{name} added (Additional)" for _ in added)])
        self._save_run(run, result | {'edges': edges}, 'Changed judge workload',
                       list(dict.fromkeys(edge['startup_id'] for edge in [*changed, *added])), actor, detail)

    def add_judge(self, run, startup_id, judge_id, actor):
        result = run['result']
        added = next((edge for edge in matching.addition_options(run['inputs'], result, startup_id)
                      if edge['judge_id'] == judge_id), None)
        if added is None:
            raise ValueError('This judge cannot be added under the current constraints.')
        self._save_run(run, result | {'edges': [*result['edges'], added]}, 'Added judge', startup_id, actor,
                       f"{added['judge_name']} (Additional)")
