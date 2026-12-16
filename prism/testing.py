"""Live-research test-instance policy and guarded, disposable-data maintenance."""
from copy import deepcopy
import json
import os
from pathlib import Path

from sqlalchemy import Column, MetaData, String, Table, Text, delete, insert, select, update
from sqlalchemy.engine import make_url

seed_sources = Table('prism_test_seed_sources', MetaData(),
    Column('id', String(80), primary_key=True), Column('workspace', String(16), primary_key=True),
    Column('payload', Text, nullable=False))

LIMITS = {'max_sources_per_run': 3, 'max_candidates_per_run': 3,
    'max_results_per_source': 3, 'source_batch_size': 3, 'max_pages_per_source': 1,
    'max_founder_startups_per_source': 3, 'max_founder_pages_per_startup': 2,
    'max_founder_searches_per_startup': 1, 'max_organizations_per_source': 1,
    'max_contact_queries': 2, 'max_contact_pages': 2, 'max_website_queries': 1, 'max_website_pages': 1,
    'enrichment_max_pages': 2, 'enrichment_max_queries': 1,
    'max_discovery_pages': 1, 'max_discovery_queries': 1, 'max_discovery_results': 3, 'max_openalex_authors': 3,
    'daily_search_limit': 20, 'daily_llm_limit': 10, 'daily_enrichment_limit': 5, 'daily_crawl_limit': 10}


def is_test_instance():
    return os.getenv('PRISM_TEST_INSTANCE', '').lower() == 'true'


def validate_test_url(value, *, cloud=False):
    parsed = make_url(value)
    if cloud or parsed.get_backend_name() != 'sqlite':
        if parsed.drivername != 'postgresql+psycopg' or parsed.database != 'prism_test' or parsed.username != 'prism_test':
            raise ValueError('The PRISM test app requires its own prism_test database and database user.')
    elif not parsed.database or Path(parsed.database).name != 'prism_test.db':
        raise ValueError('Local PRISM testing requires a separate prism_test.db database.')


def require_test_store(store):
    from prism.access import require_admin, cloud_mode
    require_admin()
    if not is_test_instance():
        raise ValueError('Testing tools are available only in the separate PRISM test app.')
    validate_test_url(store.url, cloud=cloud_mode())


def apply_limits(config):
    if not is_test_instance():
        return config
    from sourcing.budgets import FREE_PROVIDERS, capped_limit
    result = deepcopy(config)
    for key, cap in LIMITS.items():
        result[key] = capped_limit(result.get(key, cap), cap)
    result['adaptive_source_depth'] = False
    for name, budget in result.get('provider_limits', {}).items():
        daily = 2 if name in {'Hunter', 'Apollo'} else 5 if name in {'Google', 'OpenAI', 'DeepSeek', 'Anthropic', 'Firecrawl'} else 20
        budget['daily'] = capped_limit(budget.get('daily', daily), daily)
        if name not in FREE_PROVIDERS or budget.get('monthly') is not None:
            budget['monthly'] = capped_limit(budget.get('monthly'), daily * 10)
    return result


def input_maximum(key, normal):
    return min(normal, LIMITS.get(key, normal)) if is_test_instance() else normal


def source_identities(conn, workspace):
    from sourcing.store import candidates, pending
    result = {}
    for table in (candidates, pending):
        query = select(table).where(table.c.workspace == workspace)
        if table is pending:
            query = query.where(table.c.kind == 'candidate')
        for raw in conn.execute(query).mappings():
            row = json.loads(raw['payload'])
            if row.get('source_id') and not row.get('deleted_at'):
                result.setdefault(row['source_id'], set()).add(row.get('entity_id') or row['id'])
    return result


def available_source_slots(conn, workspace, source_id):
    return max(0, 3 - len(source_identities(conn, workspace).get(source_id, ())))


def constrain_source_results(conn, workspace, rows):
    existing = source_identities(conn, workspace)
    kept = []
    for row in rows:
        source_id = row.get('source_id') or 'unattributed'
        identities = existing.setdefault(source_id, set())
        if row['id'] in identities or len(identities) < 3:
            identities.add(row['id'])
            kept.append(row)
    return kept


def initialise_test_store(store):
    from prism.access import cloud_mode
    if not is_test_instance():
        raise ValueError('This is not a PRISM test instance.')
    validate_test_url(store.url, cloud=cloud_mode())
    seed_sources.create(store.engine, checkfirst=True)
    from outreach.template_library import list_message_templates
    list_message_templates(store.engine, 'Founder')


def reset_test_data(store):
    """Restore only the saved seed catalogue; never touch keys, budgets or production."""
    require_test_store(store)
    from prism.collaboration import audit, lock
    from sourcing.store import activity, candidates, jobs, locks, outreach, outreach_links, pending, preferences, search_entries, source_pages, sources, snapshots, imports
    from outreach.database import campaigns, contacts, replies, messages, imports as email_imports, sourcing_receipts
    from outreach.template_library import saved_templates, starter_overrides
    from sourcing.domain import now
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        lock(conn, 'outreach')
        lock(conn, 'templates')
        if conn.execute(select(jobs.c.id).where(jobs.c.status.in_(('queued', 'running')))).first():
            raise ValueError('Stop test searches before resetting test data.')
        baseline = conn.execute(select(seed_sources)).mappings().all()
        if not baseline:
            raise ValueError('The original test seed catalogue is missing; reset was cancelled.')
        old_revisions = conn.execute(select(sources.c.revision)).scalars().all()
        saved_floor = conn.execute(select(preferences.c.payload).where(preferences.c.id == 'test_revision_floor')).scalar()
        revision = max([int(json.loads(saved_floor)) if saved_floor else 0, *old_revisions]) + 1
        from prism.responses import events as response_events, invitations
        from prism.outlook_tracking import inbox as helper_inbox, sent_links as helper_sent_links, devices as helper_devices, message_links
        for table in (message_links, helper_inbox, helper_sent_links, helper_devices, response_events, invitations, replies, messages, campaigns, email_imports, audit,
                      search_entries, jobs, activity, imports, snapshots, source_pages, pending, outreach_links,
                      outreach, candidates, contacts, sourcing_receipts,
                      saved_templates, starter_overrides, sources):
            conn.execute(delete(table))
        conn.execute(delete(preferences).where(preferences.c.id.startswith('source_scan:', autoescape=True)))
        conn.execute(delete(preferences).where(preferences.c.id == 'test_revision_floor'))
        conn.execute(insert(preferences).values(id='test_revision_floor', payload=json.dumps(revision)))
        conn.execute(insert(sources), [dict(id=row['id'], workspace=row['workspace'], payload=row['payload'], revision=revision,
            updated_at=now()) for row in baseline])
    return len(baseline)


def clear_test_history(store):
    require_test_store(store)
    from prism.history import clear_activity_history
    return clear_activity_history(store, clear_source_progress=True)
