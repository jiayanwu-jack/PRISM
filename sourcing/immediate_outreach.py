"""Synchronise listed candidates within the same transaction as a pool change."""
import json
from sqlalchemy import select, insert, update

from prism.collaboration import stamp
from .config import AUDIENCES
from .handoff import export_row
from .outreach_sync import decode_metadata, QUEUES


class OutreachEmailConflict(ValueError):
    """The address cannot be assigned to this candidate in Outreach."""

    def __init__(self, message, contacts):
        super().__init__(message)
        self.names = [outreach_candidate_name(contact) for contact in contacts]


def outreach_candidate_name(row):
    return str(row.get('name') or '').strip() or f"Unnamed candidate ({row['id']})"


def describe_email_conflict(row, names):
    candidate = outreach_candidate_name(row)
    peers = [f'another candidate named {name}' if name.casefold() == candidate.casefold() else name
             for name in dict.fromkeys(names)]
    return f"{candidate} shares an email address with {', '.join(peers)}."


def _index(cache, record):
    cache['by_id'][record['contact_id']] = record
    email = str(record.get('email') or '').strip().casefold()
    cache['by_email'].setdefault(email, {})[record['contact_id']] = record
    evidence = decode_metadata(record.get('source_metadata'))
    candidate_id = evidence.get('prism_candidate_id') or evidence.get('candidate_id')
    if candidate_id:
        cache['by_candidate'].setdefault(candidate_id, {})[record['contact_id']] = record


def _contacts_cache(conn, workspace):
    """Reuse contact indices for one write transaction; never across commits."""
    from outreach.database import contacts
    transaction = conn.get_transaction()
    entry = conn.info.get('prism:contact_indices')
    if entry is None or entry['transaction'] is not transaction:
        entry = {'transaction': transaction, 'workspaces': {}}
        conn.info['prism:contact_indices'] = entry
    if workspace not in entry['workspaces']:
        cache = {'by_id': {}, 'by_email': {}, 'by_candidate': {}, 'rank': 0}
        for record in conn.execute(select(contacts).where(contacts.c.contact_type == AUDIENCES[workspace])).mappings():
            record = dict(record)
            _index(cache, record)
            if record.get('source_queue') == QUEUES[workspace]:
                cache['rank'] = max(cache['rank'], int(record.get('source_rank') or 0))
        entry['workspaces'][workspace] = cache
    return entry['workspaces'][workspace]


def _contact_matches(cache, workspace, candidate_id, record):
    # Legacy candidate IDs can group several separately listed addresses.
    # PRISM's pool ID identifies the particular membership being edited.
    previous_ids = {record.get('previous_contact_id'), *record.get('linked_contact_ids', [])}
    related_by_id = {id: cache['by_id'][id] for id in previous_ids if id in cache['by_id']}
    related_by_id.update(cache['by_candidate'].get(candidate_id, {}))
    related = list(related_by_id.values())
    same_email = list(cache['by_email'].get(record['email'].casefold(), {}).values())
    matched = cache['by_id'].get(record['contact_id'])
    if matched is None:
        identity = (record['name'].strip().casefold(), record['organization'].strip().casefold())
        matches = [r for r in same_email if r in related or (
            (r.get('source_queue') != QUEUES[workspace]
             or not decode_metadata(r.get('source_metadata')).get('prism_candidate_id'))
            and (r['name'].strip().casefold(), r['organization'].strip().casefold()) == identity)]
        if len(matches) > 1:
            raise OutreachEmailConflict('Several historical contacts match this candidate. Resolve the duplicate before saving.', matches)
        matched = next(iter(matches), None)
    conflicts = [r for r in same_email if r not in related
            and (matched is None or r['contact_id'] != matched['contact_id'])
            and (matched is None or r.get('source_queue') == QUEUES[workspace])]
    if record['email'] and conflicts:
        raise OutreachEmailConflict('This email already belongs to a different Outreach contact. The candidate change was not saved.', conflicts)
    return matched, related, same_email


def check_outreach_email(conn, workspace, row):
    from .email_preference import prefer_individual

    record = export_row(workspace, prefer_individual(row), 0)
    _contact_matches(_contacts_cache(conn, workspace), workspace, row['id'], record)
    return record['email']


def sync_contact(conn, workspace, row):
    from outreach.config import outreach_status_label
    from outreach.database import contacts, utcnow
    record = export_row(workspace, row, row.get('source_rank') or 0)
    evidence = decode_metadata(record.get('source_metadata'))
    evidence['prism_candidate_id'] = row['id']
    record['source_metadata'] = json.dumps(evidence, ensure_ascii=False)
    cache = _contacts_cache(conn, workspace)
    matched, related, same_email = _contact_matches(cache, workspace, row['id'], record)
    blocked = record.get('suppression_status') == 'blocked' or any(
        r['status'] == 'Do not contact' or r.get('suppression_status') == 'blocked'
        for r in [*related, *same_email, *([matched] if matched else [])])
    if matched:
        # Correspondence belongs to a particular contact/address, not a profile
        # edit. Keep its tracking identity, timestamps and response history.
        record.update(contact_id=matched['contact_id'], status=matched['status'],
            response_status=matched['response_status'], last_contacted_at=matched['last_contacted_at'])
    else:
        record.update(status='Not contacted', response_status='No reply', last_contacted_at=None)
    # The outreach status belongs to the candidate, so it follows them to a new address.
    listed = [r for r in related if r['active'] and r['source_queue'] == QUEUES[workspace]]
    if listed and (matched is None or all(r['contact_id'] != matched['contact_id'] for r in listed)):
        status = max(listed, key=lambda r: stamp(r['updated_at']))['status']
        if outreach_status_label(status):
            record['status'] = status
    record['source_rank'] = (row.get('source_rank') or (matched or {}).get('source_rank') or
        cache['rank'] + 1)
    cache['rank'] = max(cache['rank'], int(record['source_rank']))
    if blocked:
        record.update(status='Do not contact', suppression_status='blocked', outreach_tier='E', allowed_purposes='')
    for previous in related:
        if matched is None or previous['contact_id'] != matched['contact_id']:
            conn.execute(update(contacts).where(contacts.c.id == previous['id']).values(source_queue='', updated_at=utcnow()))
            previous['source_queue'] = ''
    values = {column.name: record[column.name] for column in contacts.columns
              if column.name in record and column.name not in {'id', 'created_at', 'updated_at'}}
    values.update(active=True, source_queue=QUEUES[workspace], updated_at=utcnow())
    if matched:
        conn.execute(update(contacts).where(contacts.c.id == matched['id']).values(**values))
        matched.update(values)
        _index(cache, matched)
    else:
        result = conn.execute(insert(contacts).values(**values, created_at=utcnow()))
        _index(cache, {**values, 'id': result.inserted_primary_key[0]})
    return values['contact_id']


def remove_contact(conn, workspace, row):
    from outreach.database import contacts, utcnow
    original = row.get('outreach_original') or {}
    contact_ids = {row.get('outreach_contact_id'), original.get('contact_id'),
                   *row.get('outreach_linked_contact_ids', [])}
    for old in conn.execute(select(contacts).where(contacts.c.contact_type == AUDIENCES[workspace])).mappings():
        evidence = decode_metadata(old.get('source_metadata'))
        canonical_id = evidence.get('prism_candidate_id') or evidence.get('candidate_id')
        if old['contact_id'] in contact_ids or canonical_id == row['id']:
            conn.execute(update(contacts).where(contacts.c.id == old['id']).values(source_queue='', updated_at=utcnow()))
