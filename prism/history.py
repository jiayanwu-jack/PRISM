"""Explicit administrator maintenance; never run automatically at startup."""
import json

from sqlalchemy import MetaData, Table, delete, inspect, select, update


def clear_activity_history(store, *, clear_source_progress=False, include_email_history=True):
    """Delete research/email history while retaining current records and budgets.

    Stop the web app and workers and take a backup before calling this operation.
    Unapplied research results remain reviewable without their deleted run IDs.
    """
    from prism.access import require_admin
    from prism.collaboration import audit, lock
    from sourcing.store import activity, imports as research_imports, jobs, locks, pending, preferences, search_entries, snapshots, source_pages
    from outreach.database import replies, messages, campaigns, imports as email_imports
    require_admin()
    deleted = {}
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        lock(conn, 'outreach')
        if conn.execute(select(jobs.c.id).where(jobs.c.status.in_(('queued', 'running'))).limit(1)).first():
            raise ValueError('Stop active research before deleting history.')
        for raw in conn.execute(select(pending)).mappings().all():
            row = json.loads(raw['payload'])
            if row.pop('search_job_id', None):
                conn.execute(update(pending).where(pending.c.id == raw['id'], pending.c.workspace == raw['workspace'])
                             .values(payload=json.dumps(row, ensure_ascii=False), revision=raw['revision'] + 1))
        # Child records are removed first, preserving database integrity.
        if include_email_history:
            from prism.outlook_tracking import inbox as helper_inbox, sent_links as helper_sent_links, message_links
            for table in (message_links, helper_inbox, helper_sent_links):
                if inspect(conn).has_table(table.name):
                    deleted[table.name] = conn.execute(delete(table)).rowcount
            from prism.responses import deleted_threads, events as response_events, import_review, invitations
            for table in (import_review, response_events, invitations, deleted_threads):
                if inspect(conn).has_table(table.name):
                    deleted[table.name] = conn.execute(delete(table)).rowcount
        if include_email_history and inspect(conn).has_table('prism_responses'):
            old_responses = Table('prism_responses', MetaData(), autoload_with=conn)
            deleted['prism_responses'] = conn.execute(delete(old_responses)).rowcount
        tables = [source_pages, search_entries, jobs, activity, research_imports, snapshots, audit]
        if include_email_history:
            tables = [replies, messages, campaigns, email_imports, *tables]
        for table in tables:
            deleted[table.name] = conn.execute(delete(table)).rowcount
        if clear_source_progress:
            deleted['source_search_progress'] = conn.execute(delete(preferences).where(
                preferences.c.id.startswith('source_scan:', autoescape=True))).rowcount
    return deleted
