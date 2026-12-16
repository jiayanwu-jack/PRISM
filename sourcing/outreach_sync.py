"""Shared contact identity helpers and manual-send status updates."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from sqlalchemy import create_engine, select, text, update
from sqlalchemy.engine import make_url

from .config import PROJECT_DIR, AUDIENCES, TEST_MODE, require_test_outreach_url
from .domain import norm, now, web_url
from .store import candidates, locks, outreach, outreach_links
from .provenance import import_origin
from .organisation_links import organisation_url

QUEUES = {'founders': 'Task 1 Ready to invite', 'judges': 'Task 2 Ready to invite'}


def source_engine(database_url='', project_dir=PROJECT_DIR):
    if TEST_MODE:
        database_url = require_test_outreach_url(database_url)
    url = make_url(database_url) if database_url else None
    if url and url.get_backend_name() != 'sqlite':
        return create_engine(url, pool_pre_ping=True)
    from prism.runtime import OUTREACH_PATH
    path = Path(url.database) if url else OUTREACH_PATH
    if not path.is_file():
        return None
    # SQLite must remain read-only even if a caller accidentally issues a write.
    uri = path.resolve().as_uri() + '?mode=ro'
    return create_engine('sqlite://', creator=lambda: sqlite3.connect(uri, uri=True))


def read_current_contacts(database_url='', project_dir=PROJECT_DIR, workspace=None, *, include_history=False):
    engine = source_engine(database_url, project_dir)
    if engine is None:
        return None
    try:
        with engine.connect() as conn:
            result = {}
            for key in ([workspace] if workspace else AUDIENCES):
                # Match the actual Outreach Contacts tab, including its queue
                # filter. Inactive history and unlisted legacy contacts stay out.
                condition = 'contact_type = :audience' if include_history else 'active = :active AND contact_type = :audience AND source_queue = :queue'
                records = [dict(row) for row in conn.execute(text(
                    f'SELECT * FROM contacts WHERE {condition} ORDER BY source_rank, contact_id'),
                    {'active': True, 'audience': AUDIENCES[key], 'queue': QUEUES[key]}).mappings()]
                def rank(row):
                    try:
                        return int(row.get('source_rank') or 2**31), row['contact_id']
                    except (ValueError, TypeError):
                        return 2**31, row['contact_id']
                result[key] = sorted(records, key=rank)
            return result
    finally:
        engine.dispose()


def decode_metadata(value):
    try:
        result = json.loads(value or '{}')
        return result if isinstance(result, dict) else {}
    except (ValueError, TypeError):
        return {}


def sourcing_record(workspace, raw, id):
    from .sectors import normalise
    evidence = decode_metadata(raw.get('source_metadata'))
    qualification = evidence.get('qualification') or evidence.get('startup_eligibility_status')
    if qualification not in {'qualified', 'not_qualified'}:
        qualification = 'review'
    return {**evidence, 'id': id, 'name': raw.get('name', ''), 'organization': raw.get('organization', ''),
            'country': raw.get('country', ''), 'email': raw.get('email', '').strip().casefold(),
            'organization_url': organisation_url({**evidence, **{k: v for k, v in raw.items() if v}}),
            'linkedin_url': web_url(raw.get('linkedin_url')),
            'source_url': web_url(raw.get('source_url')), 'source_rank': raw.get('source_rank'),
            'sector': normalise(evidence)['sector'],
            'qualification': qualification, 'qualification_reason': raw.get('qualification_reason') or evidence.get('qualification_reason', ''),
            'ownership_status': raw.get('ownership_status') or evidence.get('ownership_status') or 'unknown',
            'email_origin': evidence.get('email_origin') or evidence.get('origin') or '',
            'verification_status': raw.get('verification_status') or evidence.get('verification_status') or 'not_checked',
            'verification_method': raw.get('verification_method') or evidence.get('verification_method') or '',
            'verified_at': raw.get('verified_at') or evidence.get('verified_at') or '',
            'status': raw.get('status') or 'Not contacted', 'response_status': raw.get('response_status') or 'No reply',
            'last_contacted_at': str(raw.get('last_contacted_at') or ''),
            'suppressed': raw.get('status') == 'Do not contact' or raw.get('suppression_status') == 'blocked',
            'outreach_contact_id': raw['contact_id'], 'outreach_original': raw, 'imported_from_outreach_at': now(),
            'import_origin': import_origin(evidence) or 'Outreach'}


def contact_signature(row):
    """Validate saved identity links before applying contact status updates."""
    fields = (row['contact_id'], norm(row.get('name')), norm(row.get('organization')),
              str(row.get('email') or '').strip().casefold())
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def refresh_tracking(store, workspace, *, database_url='', project_dir=PROJECT_DIR, only_changed=False):
    """Refresh linked correspondence only; never introduce candidate identities."""
    current = read_current_contacts(database_url, project_dir, workspace, include_history=True)
    if current is None:
        return None
    records = current[workspace]
    registered = store.list(outreach_links, workspace)
    records_by_id = {record['contact_id']: record for record in records}
    records_by_candidate = {}
    for record in records:
        evidence = decode_metadata(record.get('source_metadata'))
        candidate_id = evidence.get('prism_candidate_id') or evidence.get('candidate_id')
        if candidate_id:
            records_by_candidate.setdefault(candidate_id, []).append(record)
    links_by_candidate = {}
    for link in registered:
        if link.get('archived_at'):
            continue
        raw = records_by_id.get(link['contact_id'])
        if raw and contact_signature(raw) == link['signature']:
            links_by_candidate.setdefault(link['candidate_id'], set()).add(link['contact_id'])
    from prism.collaboration import describe_saves
    count = 0
    with store.engine.begin() as conn:
        describe_saves(conn, 'Contact statuses refreshed', automated=True)
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        for table in (candidates, outreach):
            for raw in conn.execute(select(table).where(table.c.workspace == workspace)).mappings().all():
                row = store.decode(raw)
                previous_row = dict(row)
                ids = {row.get('outreach_contact_id'), (row.get('outreach_original') or {}).get('contact_id')}
                ids.update(links_by_candidate.get(row['id'], set()))
                related_by_id = {id: records_by_id[id] for id in ids if id in records_by_id}
                related_by_id.update({record['contact_id']: record
                                      for record in records_by_candidate.get(row['id'], ())})
                related = list(related_by_id.values())
                matched = [r for r in related if r.get('email', '').casefold() == row.get('email', '').casefold()]
                if not related:
                    continue
                blocked = row.get('suppressed') or any(r.get('status') == 'Do not contact' or r.get('suppression_status') == 'blocked' for r in related)
                if matched:
                    def priority(record):
                        return (record.get('status') == 'Do not contact' or record.get('suppression_status') == 'blocked',
                            record.get('status') not in {'', None, 'Not contacted', 'Ready'},
                            record.get('response_status') not in {'', None, 'No reply'},
                            str(record.get('last_contacted_at') or ''), record['contact_id'] == row.get('outreach_contact_id'), record['contact_id'])
                    source = max(matched, key=priority)
                    row.update(status=source.get('status') or 'Not contacted', response_status=source.get('response_status') or 'No reply',
                               last_contacted_at=max(str(r.get('last_contacted_at') or '') for r in related))
                    # Keep the published tracking identity; a duplicate can add
                    # correspondence without replacing the primary contact ID.
                if blocked:
                    row.update(suppressed=True, status='Do not contact')
                if not only_changed or row != previous_row or not row.get('tracking_refreshed_at'):
                    row['tracking_refreshed_at'] = now()
                    store._put(conn, table, workspace, row, expected=row['_revision'], propagate=False)
                count += table is outreach
    store.save_pref('tracking_refresh:' + workspace, now())
    return count
