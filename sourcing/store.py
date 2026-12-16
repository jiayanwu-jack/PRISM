from __future__ import annotations

import json
import os
import uuid
import hashlib
import time
from datetime import datetime, timezone

from sqlalchemy import (Column, Index, Integer, JSON, MetaData, String, Table, Text, UniqueConstraint,
                        cast, create_engine, delete, insert, select, update, event, func, type_coerce)
from sqlalchemy.exc import DisconnectionError, IntegrityError

from .config import DATABASE_URL, DATA_DIR, validate_workspace, TEST_MODE, ACTUAL_DATA_DIR, require_test_path
from .domain import REMOVED_FROM_OUTREACH, changed_contact, now, valid_email
from .source_names import prepare_source
from .budgets import BudgetExceeded, SEPARATE_PROVIDERS, provider_limits, request_allowances, resolve_usage_config

metadata = MetaData()
IDLE_SECONDS = 30  # A database connection used more recently than this is taken to be open still.


def document_table(name, *extra):
    return Table('sourcing_' + name, metadata, Column('id', String(80), primary_key=True),
                 Column('workspace', String(16), nullable=False), Column('payload', Text, nullable=False),
                 Column('revision', Integer, nullable=False, default=1), Column('updated_at', String(40), nullable=False), *extra)


sources = document_table('sources')
candidates = document_table('candidates')
outreach = document_table('outreach')
pending = document_table('pending', Column('kind', String(16), nullable=False),
                         Column('entity_id', String(80), nullable=False),
                         UniqueConstraint('workspace', 'kind', 'entity_id'))
jobs = document_table('jobs', Column('status', String(16), nullable=False), Column('actor', String(255), nullable=False))
search_entries = document_table('search_entries',
    Column('job_id', String(80), nullable=False), Column('scope', String(16), nullable=False),
    Column('search_type', String(40), nullable=False), Column('actor', String(255), nullable=False),
    Column('searched_at', String(40), nullable=False), Column('subject_id', String(80), nullable=False),
    Column('status', String(16), nullable=False), Column('search_text', Text, nullable=False))
Index('ix_search_entries_workspace_scope_time', search_entries.c.workspace, search_entries.c.scope, search_entries.c.searched_at)
Index('ix_search_entries_workspace_scope_actor_time', search_entries.c.workspace, search_entries.c.scope,
      search_entries.c.actor, search_entries.c.searched_at)
Index('ix_search_entries_job', search_entries.c.job_id)
source_pages = document_table('source_pages')
activity = document_table('activity')
snapshots = document_table('snapshots')
imports = document_table('imports')
outreach_links = document_table('outreach_links')
preferences = Table('sourcing_preferences', metadata, Column('id', String(400), primary_key=True), Column('payload', Text, nullable=False))
usage = Table('sourcing_usage', metadata, Column('id', String(100), primary_key=True), Column('day', String(10), nullable=False),
              Column('category', String(30), nullable=False), Column('workspace', String(16), nullable=False), Column('count', Integer, nullable=False))
locks = Table('sourcing_locks', metadata, Column('id', String(40), primary_key=True), Column('value', Integer, nullable=False))


class ConflictError(ValueError):
    pass


def check_idle_connections(engine):
    """Test a pooled connection before use only when it has been idle.

    Opening one page uses a connection many times, and testing it each time (``pool_pre_ping``) costs a trip to the online
    database. A connection that was closed while idle is still replaced without an error.
    """
    @event.listens_for(engine, 'checkin')
    def used(_connection, record):
        record.info['prism:last_used'] = time.monotonic()

    @event.listens_for(engine, 'checkout')
    def check(connection, record, _proxy):
        last_used = record.info.get('prism:last_used')
        if last_used is None or time.monotonic() - last_used < IDLE_SECONDS:
            return
        try:
            engine.dialect.do_ping(connection)
        except engine.dialect.loaded_dbapi.Error as exc:
            raise DisconnectionError() from exc  # The pool opens a new connection and tries again.


class Store:
    def __init__(self, url=None, *, immediate_outreach=False):
        self.immediate_outreach = immediate_outreach
        url = url or os.getenv('SOURCING_DATABASE_URL', DATABASE_URL)
        if TEST_MODE:
            from sqlalchemy.engine import make_url
            parsed = make_url(url)
            if parsed.get_backend_name() != 'sqlite' or not parsed.database:
                raise ValueError('The sourcing test version requires its separate local test database.')
            require_test_path(parsed.database, ACTUAL_DATA_DIR, 'sourcing_test.db')
        if url == DATABASE_URL:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.url = url
        pool_options = {} if url.startswith('sqlite') else {'pool_size': 2, 'max_overflow': 1, 'pool_recycle': 1800}
        from prism.testing import is_test_instance, validate_test_url
        if is_test_instance():
            validate_test_url(url)
            if not url.startswith('sqlite'):
                pool_options.update(pool_size=1, max_overflow=1)
        self.engine = create_engine(url, connect_args={'check_same_thread': False, 'timeout': 30} if url.startswith('sqlite') else {},
                                    **pool_options)
        check_idle_connections(self.engine)
        from prism.access import protect_browser_connection
        protect_browser_connection(self.engine)
        from prism.collaboration import initialise, summarise_saves
        summarise_saves(self.engine)
        if url.startswith('sqlite'):
            @event.listens_for(self.engine, 'connect')
            def pragmas(connection, _):
                from prism.runtime import sqlite_journal_mode
                connection.execute('PRAGMA journal_mode=' + sqlite_journal_mode())
                connection.execute('PRAGMA synchronous=FULL')
                connection.execute('PRAGMA foreign_keys=ON')
        from prism.schema import schema_lock
        with schema_lock(self.engine):
            metadata.create_all(self.engine)
            initialise(self.engine)
            from prism.feedback import initialise as initialise_feedback
            initialise_feedback(self.engine)
            from prism.responses import initialise as initialise_responses
            initialise_responses(self.engine)
            from prism.outlook_tracking import initialise as initialise_outlook_tracking
            initialise_outlook_tracking(self.engine)
            from prism.helper_relay import metadata as helper_relay_metadata
            helper_relay_metadata.create_all(self.engine)
            from prism.graph_mailbox import metadata as graph_mailbox_metadata
            graph_mailbox_metadata.create_all(self.engine)
            if immediate_outreach:
                from outreach.database import initialise_database
                initialise_database(self.engine, seed_mode='none', schema_locked=True)
        try:
            with self.engine.begin() as conn:
                conn.execute(insert(locks).values(id='usage', value=0))
        except IntegrityError:
            pass

    @staticmethod
    def _date_added(row, payload):
        # Older untouched rows still carry their original insert timestamp.
        return payload.get('added_at') or (row['updated_at'] if row['revision'] == 1 else '')

    @staticmethod
    def decode(row, *, with_added_at=False):
        payload = json.loads(row['payload'])
        if with_added_at:
            payload['added_at'] = Store._date_added(row, payload)
        return {**payload, '_revision': row['revision']}

    def list(self, table, workspace, *, include_deleted=False, ids=None, **filters):
        validate_workspace(workspace)
        query = select(table).where(table.c.workspace == workspace)
        if ids is not None:
            query = query.where(table.c.id.in_(dict.fromkeys(ids)))
        for key, value in filters.items():
            query = query.where(table.c[key] == value)
        with self.engine.connect() as conn:
            rows = [self.decode(r, with_added_at=table in (sources, candidates, outreach, pending))
                    for r in conn.execute(query.order_by(table.c.updated_at, table.c.id)).mappings()]
            return [r for r in rows if include_deleted or table not in (sources, candidates) or not r.get('deleted_at')]

    def version(self, table, workspace):
        """Changes whenever a record in this workspace is added, saved or deleted, without loading the records."""
        query = select(func.count(), func.coalesce(func.sum(table.c.revision), 0), func.max(table.c.updated_at))
        with self.engine.connect() as conn:
            return tuple(conn.execute(query.where(table.c.workspace == validate_workspace(workspace))).one())

    def added_dates(self, table, workspace):
        """When each record was added, without loading the records themselves."""
        added_at = self._document(table)['added_at'].as_string().label('added_at')
        query = select(table.c.id, table.c.revision, table.c.updated_at, added_at).where(
            table.c.workspace == validate_workspace(workspace))
        with self.engine.connect() as conn:
            return {row['id']: self._date_added(row, row) for row in conn.execute(query).mappings()}

    def get(self, table, workspace, id, *, include_deleted=False):
        with self.engine.connect() as conn:
            row = conn.execute(select(table).where(table.c.workspace == validate_workspace(workspace), table.c.id == id)).mappings().first()
            result = self.decode(row) if row else None
            if result and table in (sources, candidates) and result.get('deleted_at') and not include_deleted:
                return None
            return result

    def has_active_jobs(self, workspace, actor):
        """Check job headers without loading historical job payloads."""
        query = select(jobs.c.id).where(jobs.c.workspace == validate_workspace(workspace),
            jobs.c.actor == actor, jobs.c.status.in_(('queued', 'running'))).limit(1)
        with self.engine.connect() as conn:
            return conn.execute(query).first() is not None

    def _document(self, table):
        """The payload as JSON that the database itself can read."""
        return type_coerce(table.c.payload, JSON) if self.engine.dialect.name == 'sqlite' else cast(table.c.payload, JSON)

    def counts(self, table, *, include_deleted=False, deleted_only=False, **filters):
        """Count in SQL without transferring or decoding entire record payloads."""
        query = select(table.c.workspace, func.count()).group_by(table.c.workspace)
        if table in (sources, candidates) and (deleted_only or not include_deleted):
            deleted_at = func.coalesce(self._document(table)['deleted_at'].as_string(), '')
            query = query.where(deleted_at != '' if deleted_only else deleted_at == '')
        for key, value in filters.items():
            query = query.where(table.c[key] == value)
        with self.engine.connect() as conn:
            return dict(conn.execute(query).all())

    def count(self, table, workspace, **options):
        return self.counts(table, **options).get(validate_workspace(workspace), 0)

    def _put(self, conn, table, workspace, row, expected=None, restore_deleted=False, replace_source=False, propagate=True,
             audit_change=None, **extra):
        validate_workspace(workspace)
        if table is sources:
            row = prepare_source(row)
        clean = {k: v for k, v in row.items() if not k.startswith('_')}
        if workspace == 'judges' and table in (candidates, outreach, pending) and clean.get('judge_category'):
            from prism.policies.judge.config import canonical_category
            clean['judge_category'] = canonical_category(clean['judge_category'])
        existing = conn.execute(select(table).where(table.c.id == row['id'], table.c.workspace == workspace)).mappings().first()
        previous = json.loads(existing['payload']) if existing and table in (sources, candidates, outreach, pending) else None
        if previous and table in (sources, candidates, outreach) and 'remark' in previous:
            clean.setdefault('remark', previous['remark'])
        if table in (candidates, outreach, pending):
            from .provenance import FIELDS, preserve_source
            if table is outreach and not any((previous or {}).get(field) for field in FIELDS):
                candidate = conn.execute(select(candidates.c.payload).where(candidates.c.workspace == workspace,
                    candidates.c.id == row['id'])).scalar_one_or_none()
                if candidate:
                    previous = preserve_source(previous or {}, json.loads(candidate))
            clean = preserve_source(clean, None if replace_source else previous)
            if existing and previous and not replace_source:
                # Contact research and ordinary edits cannot silently approve
                # a pending source review or erase its recorded evidence.
                for key in ('source_review_required', 'source_review_reason', 'source_reviewed_at', 'source_reviewed_by',
                            'source_review_history', 'source_recovered_at', 'source_recovery_method',
                            'source_recovery_evidence', 'import_origin'):
                    if key in previous:
                        clean[key] = previous[key]
                    elif key in {'source_reviewed_at', 'source_reviewed_by', 'source_review_history'}:
                        clean.pop(key, None)
            if workspace == 'founders':
                from .startup_roster import source_country
                source_id = clean.get('discovery_source_id') or clean.get('source_id')
                origin = conn.execute(select(sources.c.payload).where(sources.c.workspace == workspace,
                    sources.c.id == source_id)).scalar_one_or_none() if source_id else None
                if origin:
                    clean = source_country(clean, json.loads(origin))
                elif clean.get('country_basis') == 'university_source' and clean.get('university_country'):
                    clean['country'] = clean['university_country']
        if existing and table in (sources, candidates) and json.loads(existing['payload']).get('deleted_at') and not restore_deleted:
            return False
        if table in (candidates, outreach):
            from .email_preference import prefer_individual
            other_table = outreach if table is candidates else candidates
            other = conn.execute(select(other_table.c.payload).where(other_table.c.workspace == workspace,
                other_table.c.id == row['id'])).scalar_one_or_none()
            explicit_address_change = (self.immediate_outreach and existing and
                str(clean.get('email') or '').casefold() != str(json.loads(existing['payload']).get('email') or '').casefold())
            if not explicit_address_change:
                clean = prefer_individual(clean, json.loads(existing['payload']) if existing and clean.get('email') else None,
                                          json.loads(other) if other else None)
        if expected is not None and (not existing or existing['revision'] != expected):
            raise ConflictError('This record changed in another session. Reload it before saving.')
        if table in (candidates, outreach):
            from .eligibility import EVIDENCE_FIELDS, assess
            previous = json.loads(existing['payload']) if existing else {}
            if getattr(self, 'eligibility_enabled', False) or clean.get('eligibility_policy') or previous.get('eligibility_policy'):
                for key in (*EVIDENCE_FIELDS, 'legacy_eligibility_assessment'):
                    if key not in clean and key in previous:
                        clean[key] = previous[key]
                clean = assess(workspace, clean)
        if table in (candidates, outreach):
            from .focus_areas import classify
            previous = json.loads(existing['payload']) if existing else {}
            for key in ('focus_review', 'focus_findings', 'sector_evidence', 'original_sector', 'original_sector_fields', 'sector_manual'):
                if key not in clean and key in previous:
                    clean[key] = previous[key]
            from .sectors import normalise
            clean = normalise(classify(clean))
        if table is candidates:
            member = conn.execute(select(outreach.c.id).where(outreach.c.workspace == workspace,
                                                             outreach.c.id == row['id'])).first()
            previous_status = json.loads(existing['payload']).get('outreach_list_status') if existing else None
            if member:
                clean['outreach_list_status'] = (REMOVED_FROM_OUTREACH if self.immediate_outreach and clean.get('deleted_at') else 'Outreach ready')
            elif REMOVED_FROM_OUTREACH in (previous_status, clean.get('outreach_list_status')):
                clean['outreach_list_status'] = REMOVED_FROM_OUTREACH
            elif previous_status in {'Outreach ready', 'Needs review'} or clean.get('outreach_list_status') == 'Needs review':
                clean['outreach_list_status'] = 'Needs review'
            else:
                clean.pop('outreach_list_status', None)
        elif table is outreach:
            clean['outreach_list_status'] = 'Outreach ready'
            from .readiness import issues, quality
            reasons = issues(clean)
            clean.update(outreach_quality=quality(clean), outreach_review_required=bool(reasons),
                         outreach_review_reasons=' '.join(item['reason'] for item in reasons))
        saved_at = now()
        if table in (sources, candidates, outreach, pending):
            clean['added_at'] = self._date_added(existing, previous) if existing else saved_at
        values = dict(payload=json.dumps(clean, ensure_ascii=False, default=str), updated_at=saved_at, **extra)
        if existing:
            result = conn.execute(update(table).where(table.c.id == row['id'], table.c.workspace == workspace,
                                                      table.c.revision == existing['revision']).values(**values, revision=existing['revision'] + 1))
            if result.rowcount != 1:
                raise ConflictError('Another session updated this record. Reload and retry.')
        else:
            conn.execute(insert(table).values(id=row['id'], workspace=workspace, revision=1, **values))
        if audit_change is not None and table is candidates:
            audit_change.capture(previous if existing else None, clean)
        if table is outreach:
            if self.immediate_outreach and propagate:
                from .immediate_outreach import sync_contact
                sync_contact(conn, workspace, clean)
            self._set_candidate_outreach_status(conn, workspace, row['id'], 'Outreach ready', audit_change)
        elif table is candidates and member and self.immediate_outreach and propagate:
            ready_raw = conn.execute(select(outreach).where(outreach.c.workspace == workspace,
                                                            outreach.c.id == row['id'])).mappings().one()
            ready = self.decode(ready_raw)
            # Outreach owns correspondence and tracking identities. The pool
            # owns the editable profile and address evidence.
            tracking = {'status', 'response_status', 'last_contacted_at', 'outreach_contact_id',
                        'outreach_original', 'outreach_linked_contact_ids', 'tracking_refreshed_at',
                        'source_rank', 'suppressed', 'added_at'}
            updated = {**ready, **{key: value for key, value in clean.items() if key not in tracking}}
            if clean.get('deleted_at'):
                from .immediate_outreach import remove_contact
                remove_contact(conn, workspace, ready)
                conn.execute(delete(outreach).where(outreach.c.workspace == workspace, outreach.c.id == row['id']))
            else:
                self._put(conn, outreach, workspace, updated, expected=ready['_revision'],
                          replace_source=replace_source, propagate=True, audit_change=audit_change)
        from prism.access import current
        if audit_change is None and table in (sources, candidates, outreach) and current():
            from prism.candidate_audit import saved_changes
            from prism.collaboration import log_save
            log_save(conn, current().email, workspace, table.name, row['id'],
                     saved_changes(table.name.removeprefix('sourcing_'), previous if existing else None, clean))
        return True

    def _set_candidate_outreach_status(self, conn, workspace, id, status, audit_change=None):
        raw = conn.execute(select(candidates).where(candidates.c.workspace == workspace,
                                                    candidates.c.id == id)).mappings().first()
        if raw:
            row = self.decode(raw)
            if row.get('deleted_at'):
                return
            if row.get('outreach_list_status') != status:
                # Keep research/review evidence and archived revisions intact.
                row['outreach_list_status'] = status
                self._put(conn, candidates, workspace, row, expected=row['_revision'], propagate=False,
                          audit_change=audit_change)

    def put(self, table, workspace, row, expected=None, **extra):
        with self.engine.begin() as conn:
            if not self._put(conn, table, workspace, row, expected, **extra):
                label = 'sources' if table is sources else 'candidates'
                raise ValueError(f'This record is in Deleted {label}. Restore it before adding it again.')

    def save_source_remarks(self, workspace, snapshots, remark):
        """Apply one remark to the selected source revisions in a single transaction."""
        expected = {row['id']: row['_revision'] for row in snapshots}
        query = select(sources).where(sources.c.workspace == validate_workspace(workspace),
                                     sources.c.id.in_(expected)).order_by(sources.c.id).with_for_update()
        with self.engine.begin() as conn:
            if conn.dialect.name == 'sqlite':
                conn.exec_driver_sql('BEGIN IMMEDIATE')
            current = [self.decode(raw) for raw in conn.execute(query).mappings()]
            if len(current) != len(expected) or any(row.get('deleted_at') or row['_revision'] != expected[row['id']]
                                                    for row in current):
                raise ConflictError('A selected source changed or was deleted. Close this window and select the sources again.')
            changed = [row for row in current if (row.get('remark') or '') != remark]
            from prism.collaboration import describe_saves
            describe_saves(conn, 'Source remarks updated')
            for row in changed:
                if not self._put(conn, sources, workspace, {**row, 'remark': remark}, expected=row['_revision']):
                    raise ConflictError('A selected source was deleted. Close this window and select the sources again.')
            return len(changed)

    def save_candidate_profile(self, workspace, row, *, actor, expected):
        from prism.candidate_audit import CandidateAudit
        audit_change = CandidateAudit(workspace, actor, 'Edit candidate')
        with self.engine.begin() as conn:
            if not self._put(conn, candidates, workspace, row, expected, audit_change=audit_change):
                raise ConflictError('This candidate was deleted. Reload the list before editing.')
            audit_change.write(conn)

    def review_candidate_source(self, workspace, id, name, url, reviewed, actor, expected, *,
                                table=candidates, candidate_changes=None):
        """Save source corrections and any accompanying candidate edits in one transaction."""
        from .provenance import FIELDS, source_info
        from .domain import web_url
        from prism.candidate_audit import CandidateAudit
        audit_change = CandidateAudit(workspace, actor, 'Edit candidate' if candidate_changes is not None else 'Source review')
        if table not in (candidates, outreach):
            raise ValueError('Select a candidate or outreach contact to review.')
        name, url = str(name or '').strip(), str(url or '').strip()
        if url and not web_url(url):
            raise ValueError('Enter a valid discovery source URL or leave it empty.')
        if not name and not url:
            raise ValueError('Record a discovery source name or URL before saving the source review.')
        url = web_url(url)
        with self.engine.begin() as conn:
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            catalog = [self.decode(raw) for raw in conn.execute(select(sources).where(sources.c.workspace == workspace)).mappings()]
            originals = {}
            for target in (candidates, outreach):
                raw = conn.execute(select(target).where(target.c.workspace == validate_workspace(workspace), target.c.id == id)).mappings().first()
                if raw:
                    originals[target.name] = self.decode(raw)
            original = originals.get(table.name)
            if not original or original['_revision'] != expected or original.get('deleted_at'):
                raise ConflictError('This record changed or was removed. Close the window and reopen it before saving.')
            matches = [source for source in catalog if url and web_url(source.get('url')).rstrip('/') == url.rstrip('/')]
            source_id = matches[0]['id'] if len(matches) == 1 else ''
            info = source_info(original)
            if name == info['discovery_source_name'] and url == info['discovery_source_url']:
                source_id = source_id or info['discovery_source_id']
            fields = dict(zip(FIELDS, (name, url, source_id)))
            fields.update(source_review_required=not reviewed, source_review_reason='' if reviewed else 'Confirm this discovery source before further outreach.',
                source_reviewed_at=now() if reviewed else '', source_reviewed_by=actor if reviewed else '')
            for target in (candidates, outreach):
                old = originals.get(target.name)
                if not old or old.get('deleted_at'):
                    continue
                if candidate_changes is not None and self.immediate_outreach and target is outreach:
                    continue  # The pool write already synced the new profile and source.
                updated = {**old, **fields}
                if target is candidates and candidate_changes is not None:
                    updated = {**old, **candidate_changes, **fields}
                history = list(old.get('source_review_history') or [])
                history.append({'at': now(), 'actor': actor, 'before': source_info(old), 'after': dict(zip(FIELDS, (name, url, source_id))), 'reviewed': reviewed})
                updated['source_review_history'] = history
                self._put(conn, target, workspace, updated, expected=old['_revision'], replace_source=True,
                          propagate=target is outreach or candidate_changes is not None, audit_change=audit_change)
            audit_change.write(conn)
            self._put(conn, activity, workspace, {'id': str(uuid.uuid4()), 'at': now(), 'actor': actor,
                'title': 'Discovery source reviewed' if reviewed else 'Discovery source updated',
                'detail': f"{original.get('name') or original.get('organization')}: {name or url}"})

    def deleted(self, table, workspace):
        if table not in (sources, candidates):
            raise ValueError('Only sources and candidates have deleted lists.')
        return [row for row in self.list(table, workspace, include_deleted=True) if row.get('deleted_at')]

    def archive(self, table, workspace, ids, actor='local'):
        if table not in (sources, candidates):
            raise ValueError('Only sources and candidates can be moved to deleted lists.')
        validate_workspace(workspace)
        from prism.collaboration import describe_saves
        count = 0
        with self.engine.begin() as conn:
            describe_saves(conn, 'Sources deleted' if table is sources else 'Candidates deleted')
            for id in dict.fromkeys(ids):
                raw = conn.execute(select(table).where(table.c.workspace == workspace, table.c.id == id)).mappings().first()
                if not raw:
                    continue
                row = self.decode(raw)
                if row.get('deleted_at'):
                    continue
                row.update(deleted_at=now(), deleted_by=actor)
                self._put(conn, table, workspace, row, expected=row['_revision'])
                if table is candidates:
                    conn.execute(delete(pending).where(pending.c.workspace == workspace, pending.c.entity_id == id))
                count += 1
        return count

    def restore(self, table, workspace, ids):
        if table not in (sources, candidates):
            raise ValueError('Only sources and candidates have deleted lists.')
        validate_workspace(workspace)
        from prism.collaboration import describe_saves
        count = 0
        with self.engine.begin() as conn:
            describe_saves(conn, 'Sources restored' if table is sources else 'Candidates restored')
            for id in dict.fromkeys(ids):
                raw = conn.execute(select(table).where(table.c.workspace == workspace, table.c.id == id)).mappings().first()
                if not raw:
                    continue
                row = self.decode(raw)
                if not row.get('deleted_at'):
                    continue
                row.pop('deleted_at', None)
                row.pop('deleted_by', None)
                self._put(conn, table, workspace, row, expected=row['_revision'], restore_deleted=True)
                count += 1
        return count

    def delete_permanently(self, table, workspace, entries):
        """Delete only archived revisions included in the user's confirmation."""
        if table not in (sources, candidates):
            raise ValueError('Only deleted sources and candidates can be permanently deleted.')
        validate_workspace(workspace)
        count = 0
        with self.engine.begin() as conn:
            for id, revision in dict(entries).items():
                raw = conn.execute(select(table).where(table.c.workspace == workspace,
                    table.c.id == id, table.c.revision == revision)).mappings().first()
                if not raw or not json.loads(raw['payload']).get('deleted_at'):
                    continue
                count += conn.execute(delete(table).where(table.c.workspace == workspace,
                    table.c.id == id, table.c.revision == revision)).rowcount
        return count

    def pref(self, key, default=None):
        return self.pref_snapshot(key, default)[0]

    def preferences_with_prefix(self, prefix):
        """Load a related set of preferences in one database round trip."""
        with self.engine.connect() as conn:
            rows = conn.execute(select(preferences.c.id, preferences.c.payload).where(
                preferences.c.id.startswith(prefix, autoescape=True)))
            return {key: json.loads(value) for key, value in rows}

    def pref_snapshot(self, key, default=None):
        with self.engine.connect() as conn:
            value = conn.execute(select(preferences.c.payload).where(preferences.c.id == key)).scalar_one_or_none()
        return (json.loads(value) if value is not None else default,
                hashlib.sha256(value.encode()).hexdigest() if value is not None else 'missing')

    def save_pref(self, key, value, *, expected=None):
        payload = json.dumps(value, ensure_ascii=False)
        with self.engine.begin() as conn:
            # The shared row also serialises first-time inserts and settings saves.
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            old = conn.execute(select(preferences.c.payload).where(preferences.c.id == key)).scalar_one_or_none()
            token = hashlib.sha256(old.encode()).hexdigest() if old is not None else 'missing'
            if expected is not None and token != expected:
                raise ConflictError('Shared settings changed in another session. Reload the page and apply your changes again.')
            if old is not None:
                conn.execute(update(preferences).where(preferences.c.id == key, preferences.c.payload == old).values(payload=payload))
            else:
                conn.execute(insert(preferences).values(id=key, payload=payload))

    def _record_source_search(self, conn, workspace, source_id, searched_at):
        raw = conn.execute(select(sources).where(
            sources.c.workspace == workspace, sources.c.id == source_id)).mappings().first()
        if raw:
            row = self.decode(raw)
            # The source can be removed while its search is in flight.
            if not row.get('deleted_at') and searched_at > (row.get('last_searched_at') or ''):
                row['last_searched_at'] = searched_at
                self._put(conn, sources, workspace, row, expected=row['_revision'])

    def _save_source_scan(self, conn, workspace, source_id, change):
        """Commit scan progress in the same transaction as pending results."""
        from .startup_roster import source_scan_key
        key = source_scan_key(workspace, source_id)
        raw = conn.execute(select(preferences.c.payload).where(preferences.c.id == key)).scalar_one_or_none()
        previous = json.loads(raw) if raw and not change.get('restart') else {}
        keys = list(dict.fromkeys([*previous.get('processed_keys', []), *change['processed_keys']]))
        value = {**change['coverage'], 'processed_keys': keys, 'updated_at': now()}
        value['split_keys'] = list(dict.fromkeys([*previous.get('split_keys', []), *change.get('split_keys', [])]))
        if 'unit_keys' in change:
            current = set(change['unit_keys'])
            value['processed_keys'] = [key for key in keys if key in current]
            value.update(total=len(current), processed=len(value['processed_keys']),
                         remaining=len(current) - len(value['processed_keys']))
        payload = json.dumps(value, ensure_ascii=False)
        if raw is not None:
            conn.execute(update(preferences).where(preferences.c.id == key).values(payload=payload))
        else:
            conn.execute(insert(preferences).values(id=key, payload=payload))
        return {key: value for key, value in value.items() if key not in {'processed_keys', 'split_keys', 'capped_keys', 'updated_at'}}

    def sync_university_countries(self):
        """Apply the user's university-country label to existing founder records."""
        from .startup_roster import source_country, university_source
        catalog = [row for row in self.list(sources, 'founders', include_deleted=True)
                   if university_source(row) and row.get('country')]
        by_id = {row['id']: row for row in catalog}
        by_name = {row['name']: row for row in catalog}
        counts = {}
        with self.engine.begin() as conn:
            for table in (candidates, pending, outreach):
                count = 0
                for raw in conn.execute(select(table).where(table.c.workspace == 'founders')).mappings():
                    row = self.decode(raw)
                    source = by_id.get(row.get('discovery_source_id') or row.get('source_id')) or by_name.get(
                        row.get('discovery_source_name') or row.get('source_name'))
                    if not source:
                        continue
                    updated = source_country(row, source)
                    if updated != row:
                        self._put(conn, table, 'founders', updated, expected=row['_revision'],
                                  restore_deleted=bool(row.get('deleted_at')),
                                  **({'kind': raw['kind'], 'entity_id': raw['entity_id']} if table is pending else {}))
                        count += 1
                counts[table.name] = count
        return counts

    def log(self, workspace, title, detail='', actor='local'):
        self.put(activity, workspace, {'id': str(uuid.uuid4()), 'title': title, 'detail': detail, 'actor': actor, 'at': now()})

    def stage(self, workspace, kind, records, *, job_id=None):
        with self.engine.begin() as conn:
            return self._stage(conn, workspace, kind, records, job_id=job_id)

    def _stage(self, conn, workspace, kind, records, *, job_id=None):
        validate_workspace(workspace)
        if kind not in {'candidate', 'contact'}:
            raise ValueError('Unknown result kind.')
        from prism.testing import is_test_instance, constrain_source_results
        if is_test_instance() and kind == 'candidate':
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            records = constrain_source_results(conn, workspace, records)
        if workspace == 'founders' and kind == 'candidate':
            from .domain import norm
            resolved = {(norm(row.get('organization')), row.get('source_id')) for row in records
                        if row.get('name') and row.get('founder_discovery_status') == 'identified' and row.get('source_id')}
            if resolved:
                for raw in conn.execute(select(pending).where(pending.c.workspace == workspace,
                                                              pending.c.kind == 'candidate')).mappings():
                    old = json.loads(raw['payload'])
                    if (not old.get('name') and not old.get('email')
                            and (norm(old.get('organization')), old.get('source_id')) in resolved):
                        conn.execute(delete(pending).where(pending.c.id == raw['id']))
        staged = []
        for row in records:
            if kind == 'candidate' and conn.execute(select(candidates.c.id).where(candidates.c.id == row['id'], candidates.c.workspace == workspace)).first():
                continue
            origin_table = sources if kind == 'candidate' else candidates
            origin_id = row.get('source_id') if kind == 'candidate' else row['id']
            origin = conn.execute(select(origin_table.c.payload).where(origin_table.c.workspace == workspace, origin_table.c.id == origin_id)).scalar_one_or_none()
            if origin and json.loads(origin).get('deleted_at'):
                continue
            from .provenance import preserve_source
            row = preserve_source(row, json.loads(origin) if origin and kind == 'contact' else None)
            result_id = f'{workspace}:{kind}:{row["id"]}'
            self._put(conn, pending, workspace, {**row, 'id': result_id, 'entity_id': row['id'],
                      **({'search_job_id': job_id} if job_id else {})},
                      kind=kind, entity_id=row['id'])
            staged.append(result_id)
        return list(dict.fromkeys(staged))

    def discard_pending(self, workspace, kind, entries):
        """Discard only the pending revisions shown in the confirmation."""
        validate_workspace(workspace)
        if kind not in {'candidate', 'contact'}:
            raise ValueError('Unknown result kind.')
        count = 0
        with self.engine.begin() as conn:
            for id, revision in dict(entries).items():
                count += conn.execute(delete(pending).where(
                    pending.c.workspace == workspace, pending.c.kind == kind,
                    pending.c.id == id, pending.c.revision == revision)).rowcount
        return count

    def review_source(self, workspace, job_id, actor, *, append):
        validate_workspace(workspace)
        with self.engine.begin() as conn:
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            raw = conn.execute(select(jobs).where(jobs.c.workspace == workspace, jobs.c.id == job_id,
                                                jobs.c.actor == actor)).mappings().first()
            if not raw or raw['status'] in {'queued', 'running'}:
                raise ValueError('This source search is not ready to review.')
            job = self.decode(raw)
            source = job.get('source_preview')
            if not source:
                raise ValueError('No source details are available for this search.')
            count = 0
            if append:
                existing = conn.execute(select(sources).where(sources.c.workspace == workspace,
                                                               sources.c.id == source['id'])).mappings().first()
                if existing and json.loads(existing['payload']).get('deleted_at'):
                    raise ValueError('This source is in Deleted sources. Restore it there before adding it again.')
                if not existing:
                    self._put(conn, sources, workspace, source)
                    count = 1
            job['source_decision'] = 'appended' if append else 'dismissed'
            self._put(conn, jobs, workspace, job, expected=job['_revision'], status=job['status'], actor=actor)
        return count

    def discard_source_review(self, workspace, job_id, actor):
        """Dismiss a source workflow from its owner's resume list."""
        validate_workspace(workspace)
        with self.engine.begin() as conn:
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            row = conn.execute(select(jobs).where(jobs.c.workspace == workspace, jobs.c.id == job_id,
                                                jobs.c.actor == actor)).mappings().first()
            review = self.decode(row) if row else {}
            if not review.get('source_url'):
                raise ValueError('This source review is no longer available.')
            if not review.get('source_review_discarded_at'):
                review['source_review_discarded_at'] = now()
                self._put(conn, jobs, workspace, review, expected=review['_revision'],
                          status=review['status'], actor=actor)

    def append(self, workspace, kind, result_ids, *, actor=None):
        from prism.access import actor as signed_in_actor
        from prism.candidate_audit import CandidateAudit
        validate_workspace(workspace)
        if kind not in {'candidate', 'contact'}:
            raise ValueError('Unknown search result type.')
        target = candidates
        count = 0
        audit_change = CandidateAudit(workspace, actor or signed_in_actor(), 'Search results')
        with self.engine.begin() as conn:
            for id in dict.fromkeys(result_ids):
                raw = conn.execute(select(pending).where(pending.c.id == id, pending.c.workspace == workspace, pending.c.kind == kind)).mappings().first()
                if not raw:
                    continue
                data = json.loads(raw['payload'])
                data['id'] = raw['entity_id']
                data.pop('entity_id', None)
                data.pop('search_job_id', None)
                if kind == 'contact':
                    candidate = conn.execute(select(candidates).where(candidates.c.id == data['id'], candidates.c.workspace == workspace)).mappings().first()
                    if not candidate:
                        raise ValueError('The candidate is no longer in this workspace.')
                    previous = json.loads(candidate['payload'])
                    if previous.get('deleted_at'):
                        raise ValueError('This candidate is in Deleted candidates. Restore it before updating contacts.')
                    profile_fields = {'name', 'organization', 'country', 'title', 'sector', 'email',
                                      'organization_url', 'linkedin_url', 'source_name', 'source_url'}
                    updates = {key: value for key, value in data.items()
                               if key != 'remark' and (key not in profile_fields or (value is not None and str(value).strip()))}
                    # Keep known profile values when research finds nothing, but
                    # honour evidence resets (for example an empty verified_at).
                    # Verification returned by this search overrides the reset
                    # that a changed email would otherwise require.
                    data = {**changed_contact(previous, updates), **updates}
                existing = conn.execute(select(target.c.id).where(target.c.id == data['id'], target.c.workspace == workspace)).first()
                if not existing or kind == 'contact':
                    self._put(conn, target, workspace, data, audit_change=audit_change)
                    count += 1
                conn.execute(delete(pending).where(pending.c.id == id, pending.c.workspace == workspace))
            audit_change.write(conn)
        return count

    def save_outreach(self, workspace, edits):
        with self.engine.begin() as conn:
            for incoming in edits:
                raw = conn.execute(select(outreach).where(outreach.c.id == incoming['id'], outreach.c.workspace == workspace)).mappings().first()
                if not raw:
                    raise ConflictError('A contact was removed in another session. Reload the list.')
                old = json.loads(raw['payload'])
                if not incoming.get('name', '').strip() or not incoming.get('organization', '').strip() or not valid_email(incoming.get('email')):
                    raise ValueError('Each contact needs a name, organisation and valid email.')
                result = changed_contact(old, incoming)
                self._put(conn, outreach, workspace, result, expected=incoming['_revision'])
                pool_raw = conn.execute(select(candidates).where(candidates.c.workspace == workspace,
                    candidates.c.id == incoming['id'])).mappings().first()
                if pool_raw:
                    pooled = self.decode(pool_raw)
                    shared_fields = {'name', 'organization', 'country', 'title', 'sector'}
                    if pooled.get('email', '').casefold() == old.get('email', '').casefold():
                        shared_fields |= {'email', 'email_type', 'mailbox_type', 'ownership_status', 'ownership_evidence'}
                    changes = {key: result[key] for key in shared_fields
                        if key in result and result.get(key) != old.get(key)}
                    if changes:
                        self._put(conn, candidates, workspace, changed_contact(pooled, changes), expected=pooled['_revision'])

    def remove_outreach(self, workspace, ids, *, actor=None):
        from prism.access import actor as signed_in_actor
        from prism.candidate_audit import CandidateAudit
        audit_change = CandidateAudit(workspace, actor or signed_in_actor(), 'Remove from outreach')
        with self.engine.begin() as conn:
            validate_workspace(workspace)
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            records = [self.decode(raw) for raw in conn.execute(select(outreach).where(
                outreach.c.workspace == workspace, outreach.c.id.in_(ids))).mappings()]
            removed = [row['id'] for row in records]
            if self.immediate_outreach:
                from .immediate_outreach import remove_contact
                for row in records:
                    remove_contact(conn, workspace, row)
            conn.execute(delete(outreach).where(outreach.c.workspace == workspace, outreach.c.id.in_(removed)))
            for id in removed:
                self._set_candidate_outreach_status(conn, workspace, id, REMOVED_FROM_OUTREACH, audit_change)
            audit_change.write_outreach_membership(conn, records, added=False)
            return len(removed)

    def initialise_immediate_outreach(self):
        """Apply the existing working lists once when upgrading to direct updates."""
        if not self.immediate_outreach:
            return
        from .immediate_outreach import sync_contact
        from .outreach_sync import QUEUES
        from outreach.database import contacts, utcnow
        marker = 'immediate_outreach_v1'
        if self.pref(marker):
            return
        with self.engine.begin() as conn:
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            if conn.execute(select(preferences.c.id).where(preferences.c.id == marker)).first():
                return
            for workspace, audience in (('founders', 'Founder'), ('judges', 'Judge')):
                keep = []
                for raw in conn.execute(select(outreach).where(outreach.c.workspace == workspace)).mappings().all():
                    keep.append(sync_contact(conn, workspace, self.decode(raw)))
                conn.execute(update(contacts).where(contacts.c.contact_type == audience,
                    contacts.c.source_queue == QUEUES[workspace], ~contacts.c.contact_id.in_(keep)).values(
                        source_queue='', updated_at=utcnow()))
            conn.execute(insert(preferences).values(id=marker, payload=json.dumps({'at': now()})))

    def _outreach_selection(self, conn, workspace, ids, *, for_update=False):
        from .immediate_outreach import OutreachEmailConflict, check_outreach_email, describe_email_conflict, outreach_candidate_name
        from .readiness import quality

        ids = list(dict.fromkeys(ids))
        query = select(candidates).where(candidates.c.workspace == workspace, candidates.c.id.in_(ids))
        if for_update:
            query = query.order_by(candidates.c.id).with_for_update()
        pool = {r['id']: self.decode(r) for r in conn.execute(query).mappings()}
        existing = set(conn.execute(select(outreach.c.id).where(outreach.c.workspace == workspace,
                                                                outreach.c.id.in_(ids))).scalars())
        result = {'selected': len(ids), 'eligible_ids': [], 'without_email': 0, 'missing_email': 0, 'invalid_email': 0,
                  'already_in_outreach': 0, 'unavailable': 0, 'review_additions': 0, 'held_candidates': {},
                  'email_conflicts': {}}
        selected_emails = {}
        for id in ids:
            row = pool.get(id)
            if not row or row.get('deleted_at'):
                result['unavailable'] += 1
            elif id in existing:
                result['already_in_outreach'] += 1
            elif not valid_email(row.get('email')):
                result['without_email'] += 1
                result['missing_email' if not str(row.get('email') or '').strip() else 'invalid_email'] += 1
            else:
                if self.immediate_outreach and not for_update:
                    try:
                        email = check_outreach_email(conn, workspace, row)
                    except OutreachEmailConflict as conflict:
                        result['email_conflicts'][id] = describe_email_conflict(row, conflict.names)
                        continue
                    if email in selected_emails:
                        result['email_conflicts'][id] = describe_email_conflict(row, [selected_emails[email]])
                        continue
                    selected_emails[email] = outreach_candidate_name(row)
                result['eligible_ids'].append(id)
                status = quality(row)
                if status == 'Held':
                    result['held_candidates'][id] = {
                        'name': outreach_candidate_name(row),
                        'revision': row['_revision'],
                    }
                elif status == 'Needs review':
                    result['review_additions'] += 1
        return result, pool

    def outreach_selection(self, workspace, ids):
        validate_workspace(workspace)
        with self.engine.connect() as conn:
            return self._outreach_selection(conn, workspace, ids)[0]

    def _try_add_outreach(self, conn, workspace, row, audit_change):
        """Return an email conflict after rolling back this membership, or None on success."""
        from .immediate_outreach import OutreachEmailConflict

        previous_audit = audit_change.candidates.get(row['id'])
        try:
            with conn.begin_nested():
                self._put(conn, outreach, workspace, row, audit_change=audit_change)
        except OutreachEmailConflict as conflict:
            if previous_audit is None:
                audit_change.candidates.pop(row['id'], None)
            else:
                audit_change.candidates[row['id']] = previous_audit
            return conflict
        return None

    def add_candidates_to_outreach(self, workspace, ids, *, acknowledged_held=None, actor=None,
                                   return_details=False):
        """Add candidates after rechecking membership and any acknowledged holds."""
        from prism.access import actor as signed_in_actor
        from prism.candidate_audit import CandidateAudit
        from .immediate_outreach import describe_email_conflict

        validate_workspace(workspace)
        audit_change = CandidateAudit(workspace, actor or signed_in_actor(), 'Add to outreach')
        acknowledged_held = acknowledged_held or {}
        with self.engine.begin() as conn:
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            result, pool = self._outreach_selection(conn, workspace, ids, for_update=True)
            added = []
            email_conflicts = {}
            for id in result['eligible_ids']:
                held = result['held_candidates'].get(id)
                if held and acknowledged_held.get(id) != held['revision']:
                    continue
                if conflict := self._try_add_outreach(conn, workspace, pool[id], audit_change):
                    email_conflicts[id] = describe_email_conflict(pool[id], conflict.names)
                else:
                    added.append(pool[id])
            audit_change.write_outreach_membership(conn, added, added=True)
            return {'added': len(added), 'email_conflicts': email_conflicts} if return_details else len(added)

    def sync_outreach_statuses(self):
        """Backfill existing membership once; ordinary writes maintain it afterwards."""
        marker = 'outreach_list_status_v1'
        if self.pref(marker):
            return 0
        with self.engine.begin() as conn:
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            if conn.execute(select(preferences.c.id).where(preferences.c.id == marker)).first():
                return 0
            rows = list(conn.execute(select(outreach)).mappings())
            for raw in rows:
                row = self.decode(raw)
                if row.get('outreach_list_status') != 'Outreach ready':
                    self._put(conn, outreach, raw['workspace'], row, expected=row['_revision'])
                else:
                    self._set_candidate_outreach_status(conn, raw['workspace'], row['id'], 'Outreach ready')
            conn.execute(insert(preferences).values(id=marker, payload=json.dumps({'at': now(), 'contacts': len(rows)})))
            return len(rows)

    def reserve(self, category, workspace, limit, *, provider=None, provider_daily_limit=None,
                provider_monthly_limit=None, live_settings=False):
        """Serialise usage reservations across workers before calling a provider."""
        day = datetime.now(timezone.utc).date().isoformat()
        validate_workspace(workspace)
        counter = f'{category}:{provider}' if provider else category
        id = f'{day}:{counter}:{workspace}'
        with self.engine.begin() as conn:
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            if live_settings:
                saved = conn.scalar(select(preferences.c.payload).where(preferences.c.id == 'settings'))
                if saved is not None:
                    from .config import DEFAULTS
                    values = json.loads(saved)
                    config = resolve_usage_config({**DEFAULTS, **values, 'provider_limits': provider_limits(values)})
                    limit, provider_daily_limit, provider_monthly_limit = request_allowances(config, category, provider)
            group = (usage.c.category == category) | usage.c.category.startswith(category + ':', autoescape=True)
            rows = conn.execute(select(usage).where(usage.c.day == day, group)).mappings().all()
            group_used = sum(r['count'] for r in rows)
            if limit is not None and group_used >= limit:
                raise BudgetExceeded(f'The shared daily {category} limit has been reached.', category=category,
                    provider=provider, period='daily', scope='provider' if provider in SEPARATE_PROVIDERS else 'shared',
                    limit=limit, used=group_used)
            if provider_daily_limit is not None and sum(r['count'] for r in rows if r['category'] == counter) >= provider_daily_limit:
                raise BudgetExceeded(f'The shared daily {provider} request limit has been reached.', category=category,
                    provider=provider, period='daily', scope='provider', limit=provider_daily_limit,
                    used=sum(r['count'] for r in rows if r['category'] == counter))
            if provider_monthly_limit is not None:
                used = conn.execute(select(func.coalesce(func.sum(usage.c.count), 0)).where(
                    usage.c.day >= day[:7] + '-01', usage.c.day <= day, usage.c.category == counter)).scalar_one()
                if used >= provider_monthly_limit:
                    raise BudgetExceeded(f'The shared monthly {provider} request limit has been reached.', category=category,
                        provider=provider, period='monthly', scope='provider', limit=provider_monthly_limit, used=used)
            if any(r['id'] == id for r in rows):
                conn.execute(update(usage).where(usage.c.id == id).values(count=usage.c.count + 1))
            else:
                conn.execute(insert(usage).values(id=id, day=day, category=counter, workspace=workspace, count=1))

    def usage(self, *, monthly=False):
        day = datetime.now(timezone.utc).date().isoformat()
        with self.engine.connect() as conn:
            start = day[:7] + '-01' if monthly else day
            return [dict(r) for r in conn.execute(select(usage).where(usage.c.day >= start, usage.c.day <= day)).mappings()]
