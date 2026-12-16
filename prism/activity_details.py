"""Readable details, people and workspaces for stored activity entries.

Entries keep identifiers, so names are looked up when they are shown. This also covers entries recorded
before these details existed. Details never include message text, notes or candidates' email addresses.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import JSON, cast, func, inspect, or_, select, type_coerce

from prism.outlook_tracking import SYNC_ACTIVITY
from sourcing.config import AUDIENCES, WORKSPACES

AUDIENCE_WORKSPACES = {audience: workspace for workspace, audience in AUDIENCES.items()}
SIGN_IN_EVENTS = ('Session started', 'Signed out')
# Actions only a person can start, for entries that did not record who applied them.
USER_EVENTS = (*SIGN_IN_EVENTS, 'API key approved', 'API key activated', 'Existing API key saved', 'API key viewed',
    'API key revoked', 'Revoked API key record deleted', 'Feedback submitted', 'Microsoft 365 registration updated',
    'Microsoft 365 mailbox connected', 'Template created', 'Template changed', 'Template deleted', 'User access changed',
    'User access mode changed', 'Outreach batch prepared', 'Email marked sent', 'Correspondence file imported',
    'Imported correspondence linked', 'Imported correspondence dismissed', 'Correspondence deleted',
    'Outlook reply ignored', 'Outlook sent match ignored', 'Manual correspondence edited',
    'Personal response link disabled', 'Reply recorded', 'Reply decision updated', 'Follow-up completed',
    'Follow-up addressed', 'Sources imported', 'Sources deleted', 'Sources restored', 'Candidates deleted',
    'Candidates restored', 'Source remarks updated', SYNC_ACTIVITY)
SAVED_LISTS = {'sourcing_sources': 'Sources', 'sourcing_candidates': 'Candidates pool',
               'sourcing_outreach': 'Outreach list'}
SYNC_SUMMARY = {'replies': ('reply recorded', 'replies recorded'),
                'follow_ups': ('sent follow-up recorded', 'sent follow-ups recorded'),
                'invitations': ('invitation matched', 'invitations matched'),
                'accepted': ('marked accepted', 'marked accepted'), 'declined': ('marked declined', 'marked declined'),
                'sent_review': ('sent invitation to review', 'sent invitations to review'),
                'reply_review': ('reply to review', 'replies to review'),
                'decision_review': ('reply decision to review', 'reply decisions to review')}
FIELD_LABELS = {'contact_id': 'Contact ID', 'invitation_id': 'Invitation ID', 'event_id': 'Message ID', 'id': 'Reference',
                'review_id': 'Review ID', 'campaign_id': 'Batch ID', 'template_id': 'Template ID', 'key_id': 'API key ID'}
SHOWN_ELSEWHERE = {'workspace', 'origin', 'applied_by', 'run_id', 'device_id', 'candidates', 'records', 'changes', 'table'}
CHUNK = 500


def json_column(column, bind):
    return type_coerce(column, JSON) if bind.dialect.name == 'sqlite' else cast(column, JSON)


def saved_records(payload):
    """Saved identifiers by list, including entries that were written once per record."""
    if isinstance(payload.get('records'), dict):
        return payload['records']
    if payload.get('table') in SAVED_LISTS and payload.get('id'):
        return {payload['table']: [payload['id']]}
    return {}


def saved_ids(payload):
    # The same person can be saved in both the pool and the outreach list.
    return list(dict.fromkeys(identifier for identifiers in saved_records(payload).values() for identifier in identifiers))


def applied_by(entry):
    return entry['payload'].get('applied_by') or ('User' if entry['event'] in USER_EVENTS else '')


def _rows(conn, columns, key, identifiers, *where):
    identifiers = list(dict.fromkeys(identifiers))
    for start in range(0, len(identifiers), CHUNK):
        yield from conn.execute(select(*columns).where(key.in_(identifiers[start:start + CHUNK]), *where)).mappings()


def _has_contacts(conn):
    return inspect(conn).has_table('contacts')


def saved_names(conn, payload):
    """Names for one entry's saved records, as {(list, identifier): name}."""
    from sourcing.store import candidates, outreach, sources
    found = {}
    for table in (sources, candidates, outreach):
        identifiers = saved_records(payload).get(table.name, [])
        data = json_column(table.c.payload, conn)
        columns = (table.c.id, data['name'].as_string().label('name'), data['organization'].as_string().label('organization'))
        for row in _rows(conn, columns, table.c.id, identifiers, table.c.workspace == payload.get('workspace')):
            found[table.name, row['id']] = row['name'] or row['organization'] or ''
    return found


def _template_names(conn, entries):
    from outreach.template_library import STARTER_TEMPLATES, saved_templates, starter_overrides
    wanted = {(entry['payload'].get('audience'), entry['payload'].get('template_id')) for entry in entries
              if entry['payload'].get('template_id') and not entry['payload'].get('name')}
    names = {}
    if not wanted:
        return names
    for audience, identifier in wanted:
        if identifier in STARTER_TEMPLATES.get(audience, {}):
            names[audience, identifier] = STARTER_TEMPLATES[audience][identifier].get('label', '')
    if inspect(conn).has_table(starter_overrides.name):
        for row in conn.execute(select(starter_overrides.c.audience, starter_overrides.c.template_id,
                                       starter_overrides.c.label)).mappings():
            names[row['audience'], row['template_id']] = row['label']
    if inspect(conn).has_table(saved_templates.name):
        for row in conn.execute(select(saved_templates.c.id, saved_templates.c.audience, saved_templates.c.name)).mappings():
            names[row['audience'], f"custom:{row['id']}"] = row['name']
    return names


def enrich(conn, entries, *, all_names=False):
    """Add workspace, people, people_count, applied_by and details to each entry.

    Bulk saves are only counted unless ``all_names`` asks for every record, as an export does.
    """
    from outreach.database import contacts
    from prism.responses import invitations
    payloads = [entry['payload'] for entry in entries]
    invited = {row['id']: row for row in _rows(conn, (invitations.c.id, invitations.c.contact_id,
        invitations.c.contact_type, invitations.c.name), invitations.c.id,
        (str(p['invitation_id']) for p in payloads if p.get('invitation_id')))}
    contact_ids = [str(p['contact_id']) for p in payloads if p.get('contact_id')]
    contact_ids += [row['contact_id'] for row in invited.values()]
    people = {}
    if contact_ids and _has_contacts(conn):
        people = {row['contact_id']: row for row in _rows(conn, (contacts.c.contact_id, contacts.c.contact_type,
            contacts.c.name), contacts.c.contact_id, contact_ids)}
    templates = _template_names(conn, entries)
    for entry in entries:
        payload = entry['payload']
        workspace = payload.get('workspace') or AUDIENCE_WORKSPACES.get(payload.get('audience'), '')
        found = list(payload.get('candidates') or [])
        count = len(found)
        sources = []
        invitation = invited.get(str(payload.get('invitation_id') or ''))
        contact_id = str(payload.get('contact_id') or (invitation or {}).get('contact_id') or '')
        if contact_id and not found:
            person = people.get(contact_id) or invitation or {}
            workspace = workspace or AUDIENCE_WORKSPACES.get(person.get('contact_type'), '')
            found, count = [{'id': contact_id, 'name': person.get('name') or contact_id}], 1
        elif records := saved_records(payload):
            candidates = list(dict.fromkeys(identifier for table, identifiers in records.items()
                                            if table != 'sourcing_sources' for identifier in identifiers))
            count = len(candidates)
            if all_names or len(saved_ids(payload)) == 1:
                names = {identifier: name for (_, identifier), name in saved_names(conn, payload).items() if name}
                found = [{'id': identifier, 'name': names.get(identifier) or identifier} for identifier in candidates]
                sources = [names.get(identifier) or identifier for identifier in records.get('sourcing_sources', [])]
        entry.update(workspace=workspace, people=found, people_count=count, applied_by=applied_by(entry))
        template = payload.get('name') or templates.get((payload.get('audience'), payload.get('template_id')), '')
        entry['details'] = describe(entry, template=template, sources=sources)
    return entries


def _change(field):
    label, before, after, count = field['field'], field.get('before'), field.get('after'), field.get('count') or 1
    if label == 'New records':
        return f'{count:,} added'
    if '[hidden]' in (before, after) or not (before or after):
        return f'{label}: {count:,} changed' if count > 1 else f'{label} changed'
    if count > 1:
        return f'{label}: {count:,} ' + (f'changed from {before} to {after}' if before and after else
                                        f'set to {after}' if after else f'cleared from {before}')
    return f'{label}: ' + (f'{before} → {after}' if before and after else f'set to {after}' if after else f'{before} removed')


def _changes(fields, limit=3):
    text = [_change(field) for field in fields[:limit]]
    if (more := len(fields) - limit) > 0:
        text.append(f"{more:,} more change{'s' if more != 1 else ''}")
    return ' · '.join(text)


def _access(payload):
    before, after = payload.get('before') or {}, payload.get('after') or {}
    parts = [payload.get('account', '')]
    if after.get('revoked'):
        parts.append('Access blocked')
    else:
        if before.get('revoked'):
            parts.append('Access unblocked')
        granted = [(label, *((grant.get('tabs') or {}).get(workspace, []) for grant in (before, after)))
                   for workspace, label in WORKSPACES.items()]
        granted.append(('Modules', *(grant.get('modules') or [] for grant in (before, after))))
        for label, old, new in granted:
            added, removed = [tab for tab in new if tab not in old], [tab for tab in old if tab not in new]
            changes = [f"{verb} {', '.join(tabs)}" for verb, tabs in (('added', added), ('removed', removed)) if tabs]
            if changes:
                parts.append(f"{label}: {'; '.join(changes)}")
    return ' · '.join(filter(None, parts))


def _date(value):
    try:
        return datetime.fromisoformat(value).astimezone(ZoneInfo('Asia/Singapore')).strftime('%d %b %Y, %H:%M')
    except (TypeError, ValueError):
        return ''


def describe(entry, *, template='', sources=()):
    """One line that identifies the action without opening the entry."""
    payload, event = entry['payload'], entry['event']
    if event == SYNC_ACTIVITY:
        counts = payload.get('counts') or {}
        text = [f'{count:,} {SYNC_SUMMARY[kind][count != 1]}' for kind in SYNC_SUMMARY if (count := counts.get(kind))]
        return ' · '.join(text) or payload.get('warning', '')
    if people := payload.get('candidates'):
        if len(people) > 1:
            return ''
        fields = people[0].get('fields') or []
        return _changes(fields) if fields else f"Source: {people[0]['source']}" if people[0].get('source') else ''
    if saved_records(payload):
        names = ', '.join(sources[:3]) + (f' and {len(sources) - 3:,} more' if len(sources) > 3 else '')
        changes = payload.get('changes')
        # Entries from before changes were recorded cannot say whether anything changed.
        summary = '' if changes is None else _changes(changes) or 'No visible changes'
        return ' · '.join(filter(None, [names, summary]))
    if event == 'User access changed':
        return _access(payload)
    if event == 'User access mode changed':
        return f"{payload.get('before')} → {payload.get('after')}"
    if event.startswith('Template '):
        return template or 'Template no longer available'
    if payload.get('reply_status') or payload.get('outcome'):
        return ' · '.join(filter(None, [payload.get('reply_status'), payload.get('outcome'), payload.get('evidence')]))
    if isinstance(payload.get('counts'), dict):
        return ' · '.join(f'{label}: {count:,}' for label, count in payload['counts'].items() if count)
    if isinstance(payload.get('fields'), list):
        return 'Changed: ' + ', '.join(str(field).replace('_', ' ') for field in payload['fields'])
    if event == 'Correspondence deleted' and (count := payload.get('count')):
        return f"{count:,} conversation{'s' if count != 1 else ''}"
    if payload.get('sender'):
        return f"From {payload['sender']}"
    if payload.get('sent_at'):
        return f"Sent {_date(payload['sent_at'])}"
    if payload.get('owner'):
        return f"Key owner: {payload['owner']}"
    if payload.get('mailbox'):
        return payload['mailbox']
    if event == 'Feedback submitted':
        return ' · '.join(filter(None, [payload.get('type'), payload.get('page')]))
    return ''


def stored_fields(payload):
    """The remaining simple values for an opened entry, with readable labels."""
    return [{'field': FIELD_LABELS.get(key, key.replace('_', ' ').capitalize()),
             'value': (_date(value) if key == 'sent_at' else '') or str(value)}
            for key, value in payload.items() if key not in SHOWN_ELSEWHERE
            and isinstance(value, (str, int, float)) and not isinstance(value, bool) and value != '']


def workspace_filter(conn, data, workspace):
    """Match the workspace an entry recorded, or the one its template or contact belongs to."""
    from outreach.database import contacts
    from prism.responses import invitations
    audience = AUDIENCES[workspace]
    matches = [data['workspace'].as_string() == workspace, data['audience'].as_string() == audience,
               data['invitation_id'].as_string().in_(select(invitations.c.id).where(invitations.c.contact_type == audience))]
    if _has_contacts(conn):
        matches.append(data['contact_id'].as_string().in_(
            select(contacts.c.contact_id).where(contacts.c.contact_type == audience)))
    return or_(*matches)


def person_matcher(conn, needle):
    """Match entries by candidate name or ID, looking up names the entry did not store."""
    from outreach.database import contacts
    from prism.responses import invitations
    from sourcing.store import candidates, outreach

    def matching(key, name):
        return set(conn.scalars(select(key).where(or_(
            func.lower(name).contains(needle, autoescape=True), func.lower(key).contains(needle, autoescape=True)))))

    saved = {(table.name, identifier) for table in (candidates, outreach)
             for identifier in matching(table.c.id, json_column(table.c.payload, conn)['name'].as_string())}
    contact_ids = matching(contacts.c.contact_id, contacts.c.name) if _has_contacts(conn) else set()
    contact_ids |= matching(invitations.c.contact_id, invitations.c.name)
    invitation_ids = {row['id'] for row in _rows(conn, (invitations.c.id,), invitations.c.contact_id, contact_ids)}

    def matches(payload):
        if people := payload.get('candidates'):
            return any(needle in f"{person['name']} {person['id']}".casefold() for person in people)
        return (payload.get('contact_id') in contact_ids or payload.get('invitation_id') in invitation_ids
                or any((table, identifier) in saved for table, identifiers in saved_records(payload).items()
                       for identifier in identifiers))
    return matches
