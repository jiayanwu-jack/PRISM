"""Keep the first recorded discovery source separate from later research."""
from __future__ import annotations

import json
from urllib.parse import urlsplit

from .domain import web_url

FIELDS = ('discovery_source_name', 'discovery_source_url', 'discovery_source_id')


def import_origin(row):
    """Import origin describes how a record arrived, never its discovery page."""
    if row.get('import_origin'):
        return row['import_origin']
    legacy = str(row.get('legacy_source') or '')
    if legacy.endswith('task1_startup_sourcing_system'):
        return 'Task 1'
    if legacy.endswith('task2_judge_sourcing_system'):
        return 'Task 2'
    if row.get('imported_from_outreach_at'):
        return 'Outreach'
    if row.get('import_filename'):
        return 'File import'
    return ''


def metadata(value):
    if isinstance(value, dict):
        return value
    try:
        decoded = json.loads(value or '{}')
        return decoded if isinstance(decoded, dict) else {}
    except (ValueError, TypeError):
        return {}


def source_info(row):
    row = row or {}
    if any(row.get(field) for field in FIELDS):
        return {field: str(row.get(field) or '') for field in FIELDS}
    original = row.get('outreach_original') or {}
    # Outreach's top-level source URL can be the email finder page. Prefer
    # candidate discovery metadata retained in its original import payload.
    for saved in (metadata(original.get('source_metadata')), metadata(row.get('source_metadata'))):
        if saved and saved is not row:
            result = source_info({k: v for k, v in saved.items() if k not in {'outreach_original', 'source_metadata'}})
            if any(result.values()):
                return result
    return dict(zip(FIELDS, (str(row.get('source_name') or ''), web_url(row.get('source_url')),
                            str(row.get('source_id') or ''))))


def preserve_source(row, previous=None):
    """Existing source identity wins when a later operation updates the row."""
    info = source_info(previous)
    if not any(info.values()):
        info = source_info(row)
    return {**row, **info}


def source_catalog_index(catalog):
    """Preserve the first matching source, as the former linear lookup did."""
    by_id, by_url = {}, {}
    for source in catalog:
        by_id.setdefault(source['id'], source)
        url = web_url(source.get('url')).rstrip('/')
        if url:
            by_url.setdefault(url, source)
    return by_id, by_url


def source_view(row, catalog=(), candidate=None, *, index=None):
    result = preserve_source(row, None if any(row.get(field) for field in FIELDS) else candidate)
    info = source_info(result)
    url = web_url(info['discovery_source_url'])
    if index is None:
        source = next((s for s in catalog if info['discovery_source_id'] and s['id'] == info['discovery_source_id']), {})
        if not source and url:
            source = next((s for s in catalog if web_url(s.get('url')).rstrip('/') == url.rstrip('/')), {})
    else:
        by_id, by_url = index
        source = by_id.get(info['discovery_source_id'], {}) if info['discovery_source_id'] else {}
        if not source and url:
            source = by_url.get(url.rstrip('/'), {})
    label = info['discovery_source_name'] or source.get('name') or ''
    url = url or web_url(source.get('url'))
    if not label and url:
        label = (urlsplit(url).hostname or '').removeprefix('www.')
    result.update(discovery_source_label=label or 'Not recorded', discovery_source_url=url)
    result['import_origin_label'] = import_origin(result)
    result['source_review_label'] = ('Needs source' if not label else
        'Needs review' if result.get('source_review_required') else
        'Reviewed' if result.get('source_reviewed_at') else
        'Recovered' if result.get('source_recovered_at') else 'Recorded')
    return result
