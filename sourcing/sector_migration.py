"""Idempotent sector-only upgrade, without changing eligibility or tracking."""
import json
from collections import Counter

from sqlalchemy import select, update, insert, bindparam

from .competition_migration import _batch
from .domain import now
from .sectors import POLICY, normalise
from .store import candidates, outreach, pending, preferences, locks

MIGRATION_KEY = POLICY


def migrate_sector_labels(store, *, verify=None):
    if store.pref(MIGRATION_KEY):
        return {}
    counts = Counter()
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        if conn.execute(select(preferences.c.id).where(preferences.c.id == MIGRATION_KEY)).first():
            return {}
        if verify:
            verify(conn, 'before')
        at = now()
        for table in (candidates, outreach, pending):
            patches = []
            for raw in conn.execute(select(table)).mappings():
                row = json.loads(raw['payload'])
                if table is pending and raw['kind'] != 'candidate':
                    continue
                updated = normalise(row)
                patches.append({'_id': raw['id'], '_workspace': raw['workspace'], '_expected': raw['revision'],
                    '_payload': json.dumps(updated, ensure_ascii=False, default=str), '_at': at})
                if not row.get('deleted_at'):
                    prefix = raw['workspace'] + ':' + table.name + ':'
                    counts[prefix + 'records'] += 1
                    counts[prefix + ('labelled' if updated['sector'] else 'unmapped')] += 1
                    if row.get('sector', '') != updated['sector']:
                        counts[prefix + 'changed'] += 1
            _batch(conn, table, patches)
        if store.immediate_outreach:
            from outreach.database import contacts, utcnow
            from .outreach_sync import decode_metadata
            patches = []
            # Historical contacts also receive current label spellings; all
            # identities, correspondence, queues and permissions stay intact.
            for raw in conn.execute(select(contacts)).mappings():
                metadata = decode_metadata(raw['source_metadata'])
                updated = normalise(metadata)
                patches.append({'_id': raw['id'], '_metadata': json.dumps(updated, ensure_ascii=False, default=str), '_at': utcnow()})
            if patches:
                conn.execute(update(contacts).where(contacts.c.id == bindparam('_id')).values(
                    source_metadata=bindparam('_metadata'), updated_at=bindparam('_at')), patches)
        if verify:
            verify(conn, 'after')
        conn.execute(insert(preferences).values(id=MIGRATION_KEY, payload=json.dumps({
            'at': at, 'counts': dict(counts), 'method': 'Competition label aliases and existing evidence; original industry used when no competition sector matches.'})))
    return dict(counts)
