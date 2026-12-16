"""Read and add seed sources from an uploaded spreadsheet."""
from __future__ import annotations

import hashlib
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import pandas as pd
from sqlalchemy import select, update

from outreach.links import safe_web_url

from .config import APP_DIR, validate_workspace
from .domain import now, web_url
from .source_names import prepare_source
from .store import activity, locks, sources


TEMPLATE_FILENAME = 'seed-source-template.xlsx'
MAX_ROWS = 10_000
READY = 'Ready to import'
HEADERS = {
    'Source': ('name', 'source_name', 'seed_source'),
    'Source URL': ('url', 'website', 'website_url', 'seed_source_url'),
    'Organisation': ('organization', 'organization_name', 'organisation_name'),
    'Country/region': ('country', 'region'),
    'Source type': ('source_type', 'type'),
    'Judge type': ('category_target', 'judge_category', 'judge_types'),
}


def template_xlsx():
    return (APP_DIR / 'assets' / TEMPLATE_FILENAME).read_bytes()


def read_upload(upload):
    suffix = Path(upload.name).suffix.lower()
    if suffix not in {'.csv', '.xlsx'}:
        raise ValueError('Choose a CSV or Excel (.xlsx) file.')
    upload.seek(0)
    options = dict(header=None, dtype=str, keep_default_na=False, nrows=MAX_ROWS + 2)
    try:
        frame = (pd.read_csv(upload, skip_blank_lines=False, **options) if suffix == '.csv'
                 else pd.read_excel(upload, **options))
    except pd.errors.EmptyDataError:
        raise ValueError('The file is empty.') from None
    except Exception as exc:
        raise ValueError('Could not read the file. Check that it opens and is saved as CSV or Excel (.xlsx).') from exc
    if frame.empty:
        raise ValueError('The file is empty.')
    if len(frame) > MAX_ROWS + 1:
        raise ValueError(f'Import up to {MAX_ROWS:,} seed sources at a time.')

    columns = {alias: fields[0] for label, fields in HEADERS.items()
               for alias in (*fields, re.sub(r'[^a-z0-9]+', '_', label.lower()))}
    mapping = {}
    for index, label in enumerate(frame.iloc[0]):
        key = re.sub(r'[^a-z0-9]+', '_', str(label).strip().lower()).strip('_')
        if field := columns.get(key):
            if field in mapping:
                raise ValueError(f'The {key.replace("_", " ")} column appears more than once.')
            mapping[field] = index
    if not {'name', 'url'} <= mapping.keys():
        raise ValueError('Include Source and Source URL as column headings in the first row.')
    return [(number, {field: str(values[index]).strip() for field, index in mapping.items()})
            for number, values in enumerate(frame.iloc[1:].itertuples(index=False, name=None), 2)
            if any(str(value).strip() for value in values)]


def _url_key(value):
    url = safe_web_url(web_url(value))
    if not url or '\\' in url:
        return ''
    parsed = urlsplit(url)
    try:
        port = parsed.port
    except ValueError:
        return ''
    default_port = 443 if parsed.scheme == 'https' else 80
    host = parsed.hostname if port in {None, default_port} else f'{parsed.hostname}:{port}'
    query = f'?{parsed.query}' if parsed.query else ''
    return f'{parsed.scheme}://{host}{parsed.path.rstrip("/")}{query}'


def _classify(workspace, entries, existing):
    by_url = {_url_key(row.get('url')): row for row in existing}
    seen = set()
    for number, values in entries:
        row = {key: values.get(key, '') for key in ('name', 'url', 'organization', 'country', 'source_type')}
        if workspace == 'judges' and values.get('category_target'):
            row['category_target'] = values['category_target']
        key = _url_key(row['url'])
        if not row['name'] or not key:
            result = 'Enter a source name and valid HTTP or HTTPS URL'
        elif key in by_url:
            result = 'In Deleted sources' if by_url[key].get('deleted_at') else 'Already in Sources'
        elif key in seen:
            result = 'Duplicate URL in this file'
        else:
            seen.add(key)
            identity = hashlib.sha256(key.encode()).hexdigest()[:24]
            row = prepare_source({**row, 'url': web_url(row['url']), 'id': f'{workspace[0].upper()}S-{identity}'})
            result = READY
        yield {'number': number, 'source': row, 'result': result}


def preview(store, workspace, entries):
    return list(_classify(workspace, entries, store.list(sources, workspace, include_deleted=True)))


def save(store, workspace, entries, actor):
    """Recheck duplicate and deleted sources when committing the reviewed rows."""
    validate_workspace(workspace)
    from prism.collaboration import describe_saves
    with store.engine.begin() as conn:
        describe_saves(conn, 'Sources imported')
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        existing = [store.decode(row) for row in conn.execute(
            select(sources).where(sources.c.workspace == workspace)).mappings()]
        existing_ids = {row['id'] for row in existing}
        added = 0
        for item in _classify(workspace, entries, existing):
            row = item['source']
            if item['result'] == READY and row['id'] not in existing_ids:
                store._put(conn, sources, workspace, row)
                existing_ids.add(row['id'])
                added += 1
        if added:
            store._put(conn, activity, workspace, {'id': str(uuid.uuid4()), 'title': 'Seed sources imported',
                       'detail': f'{added:,} sources added', 'actor': actor, 'at': now()})
    return added
