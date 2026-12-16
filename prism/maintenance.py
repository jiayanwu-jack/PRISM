"""Retirement of features and records PRISM no longer uses."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from sqlalchemy import delete, insert, inspect, select, update


CRUNCHBASE_TABLES = ('sourcing_crunchbase_leads', 'sourcing_crunchbase_runs', 'sourcing_crunchbase_sync')
RETIRED_TABLES = frozenset({'sourcing_outreach_reviews', 'prism_outreach_reservations', *CRUNCHBASE_TABLES})


def retire_local_tables(database_path):
    """Back up the entire database before dropping only the retired tables.

    Call before opening the shared Store at desktop startup. An existing research
    job is a reason to postpone, not to delete or interrupt it. The backup stays
    outside the source tree, including the obsolete records for recovery.
    """
    path = Path(database_path).resolve()
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=30)) as conn:
        conn.execute('PRAGMA foreign_keys=ON')
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        retired = sorted(names & RETIRED_TABLES)
        if not retired:
            return {}
        # A RESERVED lock prevents writes between the backup and retirement.
        conn.execute('BEGIN IMMEDIATE')
        try:
            if 'sourcing_jobs' in names and conn.execute(
                    "SELECT 1 FROM sourcing_jobs WHERE status IN ('queued','running') LIMIT 1").fetchone():
                conn.rollback()
                return {}
            counts = {table: conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] for table in retired}
            folder = path.parent.parent / 'backups'
            folder.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            backup = folder / f'PRISM-before-legacy-cleanup-{stamp}.db'
            # Use a separate reader so SQLite's backup doesn't wait on its own transaction.
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=30)) as original:
                with closing(sqlite3.connect(backup)) as snapshot:
                    original.backup(snapshot)
                    if snapshot.execute('PRAGMA quick_check').fetchone() != ('ok',):
                        raise RuntimeError('The safety backup failed verification. No obsolete tables were removed.')
                    for table, count in counts.items():
                        if snapshot.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] != count:
                            raise RuntimeError('The safety backup differs from the local database. Cleanup cancelled.')
            for table in retired:
                conn.execute(f'DROP TABLE "{table}"')
            conn.commit()
            return {'archived': counts, 'backup': str(backup)}
        except BaseException:
            conn.rollback()
            raise


def remove_crunchbase_data(engine):
    """Delete the records of the removed Crunchbase page; candidates already in the pool are separate records.

    A desktop database keeps its tables here: retire_local_tables removes those after a full backup.
    """
    from sourcing.store import preferences
    with engine.begin() as conn:
        if engine.dialect.name != 'sqlite':
            existing = set(inspect(conn).get_table_names())
            for table in CRUNCHBASE_TABLES:
                if table in existing:
                    conn.exec_driver_sql(f'DROP TABLE "{table}"')
        conn.execute(delete(preferences).where(preferences.c.id.startswith('crunchbase:')))


def retire_confirmed_status(store):
    """Give candidates with the removed Confirmed status the status they had before it: Accepted."""
    from outreach.database import contacts
    from sourcing.domain import now
    from sourcing.store import candidates, locks, outreach, preferences
    marker = 'prism:confirmed_status_retired:v1'
    if not store.immediate_outreach or store.pref(marker):
        return 0
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        if conn.execute(select(preferences.c.id).where(preferences.c.id == marker)).first():
            return 0
        count = conn.execute(update(contacts).where(contacts.c.status == 'Confirmed').values(status='Accepted')).rowcount
        for table in (candidates, outreach):
            for row in conn.execute(select(table).where(table.c.payload.contains('"Confirmed"'))).mappings().all():
                payload = json.loads(row['payload'])
                if payload.get('status') == 'Confirmed':
                    payload['status'] = 'Accepted'
                    conn.execute(update(table).where(table.c.id == row['id']).values(
                        payload=json.dumps(payload, ensure_ascii=False, default=str), revision=row['revision'] + 1))
        conn.execute(insert(preferences).values(id=marker, payload=json.dumps({'at': now(), 'contacts': count})))
    return count
