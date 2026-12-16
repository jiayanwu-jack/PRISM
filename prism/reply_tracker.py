"""Staff view of sent invitations and their most recent reply."""
from collections import defaultdict
from contextlib import nullcontext
from datetime import timedelta
import hashlib
import json
import uuid

from sqlalchemy import delete, insert, select, update

from outreach.config import outreach_status_label
from outreach.database import campaigns, contacts, messages, replies, update_contact_status
from prism import responses
from prism.access import actor
from prism.collaboration import lock, log, stamp
from sourcing.domain import REMOVED_FROM_OUTREACH
from sourcing.outreach_sync import QUEUES, decode_metadata


def _send_key(row):
    return (row['contact_id'], row['recipient_email'].strip().casefold(), row['subject'], stamp(row['sent_at']))


def _historical_id(row):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"prism-sent:{row['message_id']}:{_send_key(row)}"))


def _sends(audience):
    return select(messages.c.id.label('message_id'), messages.c.invitation_id, messages.c.contact_id,
        messages.c.recipient_email, messages.c.subject, messages.c.sent_at,
        campaigns.c.id.label('campaign_id'), campaigns.c.name.label('campaign_name'),
        campaigns.c.created_at.label('campaign_created_at'),
        campaigns.c.audience_type.label('contact_type')).join(campaigns).where(
            campaigns.c.audience_type == audience, messages.c.status == 'Sent')


def list_rows(engine, workspace, audience, *, _connection=None):
    actor()
    invitations, events = responses.invitations, responses.events
    latest_event = responses.latest_event_id()
    manual_history = select(events.c.id).where(events.c.invitation_id == invitations.c.id,
        events.c.source == 'manual').correlate(invitations).exists()
    quote = events.alias()
    quoted_date = select(quote.c.id).where(quote.c.invitation_id == invitations.c.id,
        quote.c.action == responses.OUTLOOK_QUOTE_ACTION, quote.c.received_at == events.c.received_at,
        events.c.action.in_((responses.OUTLOOK_QUOTE_ACTION, 'decision', 'follow_up'))).correlate(invitations, events).exists()
    with (engine.connect() if _connection is None else nullcontext(_connection)) as conn:
        deleted = set(conn.scalars(select(responses.deleted_threads.c.id)
                                  .where(responses.deleted_threads.c.audience == audience)))
        rows = {row['id']: dict(row) for row in conn.execute(select(
            invitations.c.id, invitations.c.contact_id, invitations.c.contact_type, invitations.c.recipient_email,
            invitations.c.name, invitations.c.organization, invitations.c.subject, invitations.c.sent_at,
            invitations.c.created_at, invitations.c.is_legacy, invitations.c.expires_at, invitations.c.revoked_at,
            invitations.c.revision, events.c.reply_status, events.c.outcome, events.c.received_at,
            events.c.follow_up, events.c.action, quoted_date.label('received_at_quoted'),
            responses.follow_up_addressed(invitations.c.id).label('follow_up_addressed')
            ).select_from(invitations.outerjoin(events, events.c.id == latest_event))
            .where(invitations.c.contact_type == audience,
                   (invitations.c.sent_at != '') | events.c.id.is_not(None) | manual_history)).mappings()}
        sends = [dict(row) for row in conn.execute(_sends(audience).order_by(messages.c.sent_at.desc())).mappings()]
        people = {row['contact_id']: dict(row) for row in conn.execute(select(contacts.c.contact_id, contacts.c.name,
            contacts.c.organization, contacts.c.email, contacts.c.active, contacts.c.source_queue,
            contacts.c.status, contacts.c.suppression_status, contacts.c.updated_at, contacts.c.source_metadata).where(
                contacts.c.contact_type == audience)).mappings()}

    # Old send records predate the explicit link. Reuse a response record only
    # when the saved send time, address, subject and contact agree exactly.
    by_send = defaultdict(list)
    for invitation in rows.values():
        if invitation['sent_at']:
            by_send[_send_key(invitation)].append(invitation)
    for message in sorted(sends, key=lambda row: not row['invitation_id']):
        historical_id = _historical_id(message)
        if message['invitation_id'] in deleted or historical_id in deleted:
            continue
        row = rows.get(message['invitation_id'] or historical_id)
        if row is None and not message['invitation_id']:
            exact = by_send[_send_key(message)]
            if len(exact) == 1 and 'message_id' not in exact[0]:
                row = exact[0]
        if row is None:
            person = people.get(message['contact_id'], {})
            identifier = historical_id
            row = rows[identifier] = {**message, 'id': identifier, 'sent_at': stamp(message['sent_at']),
                'name': person.get('name') or message['recipient_email'], 'organization': person.get('organization', ''),
                'is_legacy': True, 'revision': None, 'created_at': stamp(message['sent_at'])}
        row.setdefault('message_id', message['message_id'])
        row.setdefault('campaign_id', message['campaign_id'])
        row.setdefault('campaign_name', message['campaign_name'])
        row['campaign_created_at'] = stamp(message['campaign_created_at'])

    candidate_ids = {identifier: decode_metadata(person['source_metadata']).get('prism_candidate_id')
                     for identifier, person in people.items()}
    listed = {identifier: person for identifier, person in people.items()
              if person['active'] and person['source_queue'] == QUEUES[workspace]}
    listed_candidates = {candidate_ids[identifier]: person for identifier, person in listed.items()
                         if candidate_ids[identifier]}
    for row in rows.values():
        row['candidate_id'] = candidate_ids.get(row['contact_id'])
        # An address change gives the candidate a new contact. Their earlier invitations
        # show and update the status of the contact listed in Outreach.
        person = listed.get(row['contact_id']) or listed_candidates.get(row['candidate_id'])
        row['current_contact'] = bool(person and person['contact_id'] == row['contact_id']
            and person['email'].strip().casefold() == row['recipient_email'].strip().casefold())
        row['status_contact_id'] = person['contact_id'] if person else ''
        row['status_contact_email'] = person['email'] if person else ''
        row['contact_version'] = stamp(person['updated_at']) if person else ''
        # A contact kept only as history has left Outreach, so there is no current status to show.
        row['contact_status'] = (outreach_status_label(person['status'], person['suppression_status']) if person
                                 else REMOVED_FROM_OUTREACH if row['contact_id'] in people else '')
        row['blocked'] = row['contact_status'] == 'Outreach blocked'
        row['reply_status'] = row.get('reply_status') or 'Awaiting reply'
        row['outcome'] = row.get('outcome') or ''
        row['campaign_name'] = row.get('campaign_name') or ('Earlier invitation' if row['is_legacy']
                                                          else 'Invitation without a recorded campaign')
    return sorted(rows.values(), key=lambda row: (row['sent_at'] or row['created_at'], row['id']), reverse=True)


def delete_correspondence(engine, workspace, audience, selection):
    """Delete selected threads transactionally while retaining send accounting."""
    from prism import outlook_tracking, user_access
    from prism.access import cloud_mode, current

    if {'founders': 'Founder', 'judges': 'Judge'}.get(workspace) != audience or not selection:
        raise ValueError('Select correspondence in the current workspace.')
    owner = actor()
    identifiers = set(selection)
    with engine.begin() as conn:
        lock(conn, 'outreach')
        if cloud_mode() and not user_access.allows(user_access.state(conn), current(), workspace, 'Track replies'):
            raise ValueError('You no longer have access to Track replies in this workspace.')
        rows = {row['id']: row for row in list_rows(engine, workspace, audience, _connection=conn)
                if row['id'] in identifiers}
        if any(identifier not in rows or row['revision'] != rows[identifier]['revision']
               for identifier, row in selection.items()):
            raise ValueError('The selected correspondence changed. Close this window and select it again.')

        legacy_sends = {row['message_id'] for row in rows.values() if row.get('message_id') is not None}
        linked_sends = set(conn.scalars(select(messages.c.id).where(messages.c.invitation_id.in_(identifiers))))
        aliases = {_historical_id(row) for row in conn.execute(
            _sends(audience).where(messages.c.id.in_(legacy_sends))).mappings()}
        conn.execute(insert(responses.deleted_threads),
                     [{'id': identifier, 'audience': audience} for identifier in sorted(identifiers | aliases)])

        events = responses.events
        links = outlook_tracking.message_links
        inbox = outlook_tracking.inbox
        conn.execute(delete(links).where(links.c.event_id.in_(select(events.c.id)
                     .where(events.c.invitation_id.in_(identifiers)))))
        conn.execute(delete(events).where(events.c.invitation_id.in_(identifiers)))
        conn.execute(delete(replies).where(replies.c.sent_message_id.in_(legacy_sends | linked_sends)))
        # Preserve the message identity only so a mailbox rescan cannot restore the thread.
        conn.execute(update(inbox).where(inbox.c.invitation_id.in_(identifiers))
                     .values(state='deleted', payload='{}', suggestions='[]', reason='Correspondence deleted'))
        conn.execute(delete(responses.invitations).where(responses.invitations.c.id.in_(identifiers)))
        log(conn, owner, 'Correspondence deleted', {'workspace': workspace, 'count': len(identifiers)})
    return len(identifiers)


def open_historical_send(engine, audience, message_id, identifier, *, _connection=None):
    """Create a reply record for a specific old send only when staff save a reply."""
    owner = actor()
    invitations = responses.invitations
    with (engine.begin() if _connection is None else nullcontext(_connection)) as conn:
        if _connection is None:
            lock(conn, 'outreach')
        if conn.scalar(select(responses.deleted_threads.c.id).where(responses.deleted_threads.c.id == identifier)):
            raise ValueError('This correspondence was deleted.')
        message = conn.execute(_sends(audience).where(messages.c.id == message_id)).mappings().first()
        if not message or message['invitation_id'] or _historical_id(message) != identifier:
            raise ValueError('This invitation changed. Refresh Track replies before saving.')
        person = responses._contact(conn, message['contact_id'], audience)
        if person['email'].casefold() != message['recipient_email'].casefold():
            raise ValueError('This invitation no longer matches the current email address.')
        existing = conn.execute(select(invitations).where(invitations.c.id == identifier)).mappings().first()
        if existing:
            return dict(existing)
        now = responses._now()
        row = dict(id=identifier, draft_key=hashlib.sha256(identifier.encode()).hexdigest(),
            contact_id=person['contact_id'], contact_type=audience, recipient_email=message['recipient_email'],
            name=person['name'], organization=person['organization'], subject=message['subject'],
            created_by=owner, created_at=stamp(message['sent_at']), sent_at=stamp(message['sent_at']),
            is_legacy=True, expires_at=(now + timedelta(days=180)).isoformat(), revoked_at=now.isoformat(), revision=0)
        conn.execute(invitations.insert().values(**row))
        return row


def address_follow_up(engine, row, request_id, *, status=None):
    with engine.begin() as conn:
        lock(conn, 'outreach')
        status_changed = status is not None and status != row['contact_status']
        already_recorded = status_changed and conn.scalar(select(responses.events.c.id).where(
            responses.events.c.id == str(uuid.UUID(request_id))))
        revision = row['revision']
        if revision is None:
            open_historical_send(engine, row['contact_type'], row['message_id'], row['id'], _connection=conn)
            revision = 0
        responses.record(engine, row['id'], reply_status='Recorded', request_id=request_id,
                         expected_revision=revision, action=responses.FOLLOW_UP_ADDRESSED_ACTION, _connection=conn)
        if status_changed and not already_recorded:
            update_contact_status(engine, [row['contact_id']], status, row['contact_type'],
                expected_versions={row['contact_id']: row['contact_version']},
                invitation_email=row['recipient_email'], _connection=conn)


def review_decision(engine, row, latest, request_id, *, status=None):
    """Mark a flagged reply decision as reviewed, saving a changed outreach status with it."""
    with engine.begin() as conn:
        lock(conn, 'outreach')
        status_changed = status is not None and status != row['contact_status']
        identifier = str(uuid.UUID(request_id))
        already_recorded = conn.scalar(select(responses.events.c.id).where(responses.events.c.id == identifier))
        person = select(contacts.c.updated_at).where(contacts.c.contact_id == row['status_contact_id'],
                                                     contacts.c.contact_type == row['contact_type'])
        if status_changed and not already_recorded and stamp(conn.scalar(person)) != row['contact_version']:
            raise ValueError('This candidate changed in another session. Close this window and open the correspondence again.')
        responses.record(engine, row['id'], reply_status=latest['reply_status'], outcome=latest['outcome'],
                         notes=latest['notes'], request_id=identifier, expected_revision=row['revision'],
                         action='follow_up', _connection=conn)
        if status_changed and not already_recorded:
            # Recording the review updates the contact, so its version is read again.
            update_contact_status(engine, [row['status_contact_id']], status, row['contact_type'],
                expected_versions={row['status_contact_id']: conn.scalar(person)},
                invitation_email=row['status_contact_email'], _connection=conn)


def correspondence_contacts(engine, workspace, audience):
    actor()
    fields = (contacts.c.contact_id, contacts.c.name, contacts.c.organization, contacts.c.email,
              contacts.c.status, contacts.c.suppression_status, contacts.c.updated_at)
    with engine.connect() as conn:
        return {row['contact_id']: dict(row) for row in conn.execute(select(*fields).where(
            contacts.c.contact_type == audience, contacts.c.active.is_(True),
            contacts.c.source_queue == QUEUES[workspace]).order_by(contacts.c.name, contacts.c.contact_id)).mappings()}


def record_correspondence(engine, audience, contact, *, invitation=None, subject='', notes,
                          reply_status, outcome, follow_up, received_at, outreach_status, request_id,
                          action='reply', _connection=None):
    owner = actor()
    subject = subject.strip()
    if invitation is None and not subject:
        raise ValueError('Enter the subject of the correspondence.')
    if not notes.strip():
        raise ValueError('Enter the correspondence or a summary before saving.')
    if action not in responses.MANUAL_CORRESPONDENCE_ACTIONS:
        raise ValueError('Choose a supported correspondence type.')
    contact_id = contact['contact_id']
    invitations = responses.invitations
    with (engine.begin() if _connection is None else nullcontext(_connection)) as conn:
        if _connection is None:
            lock(conn, 'outreach')
        person = responses._contact(conn, contact_id, audience)
        if person['email'].casefold() != contact['email'].casefold():
            raise ValueError('The candidate’s address changed. Reopen the form before saving.')

        if invitation is not None:
            identifier, revision = invitation['id'], invitation['revision']
            if revision is None:
                row = open_historical_send(engine, audience, invitation['message_id'], identifier, _connection=conn)
                revision = 0
            else:
                row = conn.execute(select(invitations).where(invitations.c.id == identifier)).mappings().first()
            if not row or row['contact_type'] != audience or row['contact_id'] != contact_id:
                raise ValueError('Choose correspondence for the selected candidate.')
        else:
            key = json.dumps([audience, contact_id, person['email'].casefold(), subject.casefold()])
            identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, 'prism:manual-correspondence:' + key))
            while conn.scalar(select(responses.deleted_threads.c.id).where(responses.deleted_threads.c.id == identifier)):
                identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, identifier))
            revision = conn.scalar(select(invitations.c.revision).where(invitations.c.id == identifier))
            if revision is None:
                now = responses._now().isoformat()
                revision = 0
                conn.execute(invitations.insert().values(id=identifier,
                    draft_key=hashlib.sha256(identifier.encode()).hexdigest(), contact_id=contact_id,
                    contact_type=audience, recipient_email=person['email'], name=person['name'],
                    organization=person['organization'], subject=subject, created_by=owner, created_at=now,
                    sent_at='', is_legacy=True, expires_at=now, revoked_at=now, revision=revision))

        event_id = str(uuid.UUID(request_id))
        recorded = conn.scalar(select(responses.events.c.id).where(responses.events.c.id == event_id))
        if outreach_status is not None and not recorded:
            update_contact_status(engine, [contact_id], outreach_status, audience,
                expected_versions={contact_id: contact['updated_at']}, invitation_email=person['email'], _connection=conn)
            if (outreach_status != 'Needs follow-up' and reply_status != 'Delivery failed'
                    and outreach_status != outreach_status_label(person['status'], person['suppression_status'])):
                follow_up = False
        responses.record(engine, identifier, reply_status=reply_status, outcome=outcome, notes=notes,
            follow_up=follow_up, received_at=received_at, request_id=event_id, expected_revision=revision,
            action=action, _connection=conn)
        return identifier
