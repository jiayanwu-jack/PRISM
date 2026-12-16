"""Invitation-scoped manual replies and bearer-link responses; no mailbox access."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import uuid
from urllib.parse import urlencode, urlsplit

from sqlalchemy import Boolean, Column, Index, Integer, MetaData, String, Table, Text, case, func, insert, select, tuple_, update

metadata = MetaData()
invitations = Table('prism_invitations', metadata,
    Column('id', String(36), primary_key=True), Column('draft_key', String(64), unique=True, nullable=False),
    Column('contact_id', String(80), nullable=False), Column('contact_type', String(16), nullable=False),
    Column('recipient_email', String(320), nullable=False), Column('name', Text, nullable=False),
    Column('organization', Text, nullable=False), Column('subject', Text, nullable=False),
    Column('created_by', String(320), nullable=False), Column('created_at', String(40), nullable=False),
    Column('is_legacy', Boolean, nullable=False, default=False),
    Column('sent_at', String(40), nullable=False, default=''), Column('expires_at', String(40), nullable=False),
    Column('revoked_at', String(40), nullable=False, default=''), Column('revision', Integer, nullable=False, default=0))
events = Table('prism_invitation_responses', metadata,
    Column('id', String(36), primary_key=True), Column('invitation_id', String(36), nullable=False),
    Column('source', String(24), nullable=False), Column('actor', String(320), nullable=False),
    Column('action', String(16), nullable=False, default='reply'),
    Column('received_at', String(40), nullable=False), Column('recorded_at', String(40), nullable=False),
    Column('reply_status', String(32), nullable=False), Column('outcome', String(32), nullable=False),
    Column('notes', Text, nullable=False), Column('follow_up', Boolean, nullable=False))
import_review = Table('prism_correspondence_import_review', metadata,
    Column('id', String(36), primary_key=True), Column('owner', String(320), nullable=False),
    Column('audience', String(16), nullable=False), Column('payload', Text, nullable=False),
    Column('reason', Text, nullable=False), Column('created_at', String(40), nullable=False))
deleted_threads = Table('prism_deleted_correspondence', metadata,
    Column('id', String(36), primary_key=True), Column('audience', String(16), nullable=False))
Index('ix_prism_invitation_contact', invitations.c.contact_id, invitations.c.created_at)
Index('ix_prism_invitation_response', events.c.invitation_id, events.c.recorded_at)
REPLY_STATUSES = ('Replied', 'Automatic reply', 'Delivery failed')
SENT_ACTION = 'sent'
INVITATION_NOTE_ACTION = 'invitation_note'
OUTLOOK_DECISION_ACTION = 'interpreted'
OUTLOOK_QUOTE_ACTION = 'quoted_reply'
COPILOT_DECISION_ACTION = 'import_decision'
FOLLOW_UP_ADDRESSED_ACTION = 'follow_up_done'
NON_REPLY_ACTIONS = (SENT_ACTION, INVITATION_NOTE_ACTION, FOLLOW_UP_ADDRESSED_ACTION)
EMAIL_ACTIONS = ('reply', SENT_ACTION, OUTLOOK_DECISION_ACTION, OUTLOOK_QUOTE_ACTION)
MANUAL_CORRESPONDENCE_ACTIONS = ('reply', SENT_ACTION, INVITATION_NOTE_ACTION)
OUTCOMES = ('', 'Interested', 'Accepted', 'Declined', 'Question received', 'Follow-up needed')
PUBLIC_OUTCOMES = ('Interested', 'Declined', 'Question received')
OUTLOOK_DECISIONS = ('Accepted', 'Declined')
SETTINGS_KEY = 'prism:response_links:v1'


def initialise(engine):
    metadata.create_all(engine)


def _now():
    return datetime.now(timezone.utc)


def _key():
    """Domain-separated signing uses the existing, backed-up credential key."""
    value = os.getenv('SOURCING_SECRET_KEY')
    if not value:
        from prism.runtime import SOURCING_DIR
        from sourcing.settings import Settings
        Settings(None, data_dir=SOURCING_DIR)._cipher()
        value = (Path(SOURCING_DIR) / '.credentials.key').read_bytes()
    if isinstance(value, str):
        value = value.encode()
    return hmac.new(value, b'prism-personal-response-links-v1', hashlib.sha256).digest()


def token_for(row):
    claim = json.dumps([row['id'], row['contact_type'], row['recipient_email'], row['expires_at']], separators=(',', ':')).encode()
    signature = base64.urlsafe_b64encode(hmac.new(_key(), claim, hashlib.sha256).digest()).decode().rstrip('=')
    return row['id'] + '.' + signature


def validate_base_url(value, *, local_testing=False):
    value = str(value or '').strip().rstrip('/')
    p = urlsplit(value)
    local = p.hostname in {'localhost', '127.0.0.1', '::1'}
    if (not p.hostname or p.username or p.password or p.query or p.fragment or any(c.isspace() or c in '<>"' for c in value)
            or p.scheme != 'https' and not (local_testing and local and p.scheme == 'http')
            or local and not local_testing):
        raise ValueError('Use the HTTPS address of the PRISM response page. Local addresses are allowed only for local testing.')
    return value


def response_url(base_url, row, *, local_testing=False):
    return validate_base_url(base_url, local_testing=local_testing) + '?' + urlencode({'respond': token_for(row)})


def settings(engine):
    from sourcing.store import preferences
    with engine.connect() as conn:
        raw = conn.execute(select(preferences.c.payload).where(preferences.c.id == SETTINGS_KEY)).scalar_one_or_none()
    return {'enabled': False, 'base_url': '', 'local_testing': False, **(json.loads(raw) if raw else {})}


def _contact(conn, contact_id, contact_type):
    from outreach.database import contacts
    from sourcing.outreach_sync import QUEUES
    workspace = 'founders' if contact_type == 'Founder' else 'judges'
    if contact_type not in {'Founder', 'Judge'}:
        raise ValueError('Invalid invitation audience.')
    row = conn.execute(select(contacts).where(contacts.c.contact_id == contact_id,
        contacts.c.contact_type == contact_type, contacts.c.active.is_(True),
        contacts.c.source_queue == QUEUES[workspace])).mappings().first()
    if not row:
        raise ValueError('The invitation is no longer available in the Outreach list.')
    return row


def prepare(engine, contact, subject, body, batch_key, *, legacy=False):
    from prism.access import actor
    from prism.collaboration import lock, log
    owner = actor()
    draft_key = hashlib.sha256(json.dumps([owner, batch_key, contact['contact_id'], subject,
        hashlib.sha256(body.encode()).hexdigest()], separators=(',', ':')).encode()).hexdigest()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        current = _contact(conn, contact['contact_id'], contact['contact_type'])
        if current['email'].casefold() != contact['email'].casefold():
            raise ValueError('The candidate’s address changed. Review recipients again.')
        existing = conn.execute(select(invitations).where(invitations.c.draft_key == draft_key)).mappings().first()
        if existing:
            return dict(existing)
        now = _now()
        row = dict(id=str(uuid.uuid4()), draft_key=draft_key, contact_id=current['contact_id'], contact_type=current['contact_type'],
            recipient_email=current['email'], name=current['name'], organization=current['organization'], subject=subject,
            created_by=owner, created_at=now.isoformat(), sent_at='', is_legacy=legacy,
            expires_at=(now + timedelta(days=180)).isoformat(), revoked_at=now.isoformat() if legacy else '', revision=0)
        conn.execute(insert(invitations).values(**row))
        log(conn, owner, 'Invitation response record prepared', {'invitation_id': row['id'], 'contact_id': current['contact_id'], 'legacy': legacy})
        return row


def mark_sent(conn, invitation_id, contact_id, contact_type, recipient_email, at, owner, *, observed=False):
    row = conn.execute(select(invitations).where(invitations.c.id == invitation_id)).mappings().first()
    if (not row or row['created_by'] != owner or row['contact_id'] != contact_id or row['contact_type'] != contact_type
            or row['recipient_email'].casefold() != recipient_email.casefold()):
        raise ValueError('The send does not match the prepared invitation response record.')
    sent_at = at.isoformat() if observed else row['sent_at'] or at.isoformat()
    conn.execute(update(invitations).where(invitations.c.id == invitation_id).values(sent_at=sent_at))
    _project(conn, row['contact_id'], row['contact_type'])


def _latest(conn, contact_id, contact_type):
    # Unsent previews cannot replace a real invitation in the current summary.
    return conn.execute(select(invitations).where(invitations.c.contact_id == contact_id,
        invitations.c.contact_type == contact_type).order_by(
        _priority().desc(), invitations.c.sent_at.desc(), invitations.c.created_at.desc(), invitations.c.id.desc())).mappings().first()


def _priority():
    return case((invitations.c.sent_at != '', 2), (invitations.c.is_legacy.is_(True), 1), else_=0)


def event_order(*, summary=True):
    imported = events.alias()
    mixed_history = select(imported.c.id).where(imported.c.invitation_id == events.c.invitation_id,
                                               imported.c.source == 'copilot_import').correlate(events).exists()
    date = case((mixed_history, func.coalesce(func.nullif(events.c.received_at, ''), events.c.recorded_at)),
                else_=events.c.recorded_at)
    # Imported automatic messages stay in the history without replacing a human reply in the summary.
    priority = case(((events.c.source == 'copilot_import') & (events.c.reply_status != 'Replied'), 1), else_=0)
    chronological = (date.desc(), events.c.recorded_at.desc(), events.c.id.desc())
    return (priority.asc(), *chronological) if summary else chronological


def _last_event(conn, invitation_id):
    return conn.execute(select(events).where(events.c.invitation_id == invitation_id, events.c.action.not_in(NON_REPLY_ACTIONS))
        .order_by(*event_order()).limit(1)).mappings().first()


def latest_event_id():
    return select(events.c.id).where(events.c.invitation_id == invitations.c.id,
        events.c.action.not_in(NON_REPLY_ACTIONS)).order_by(*event_order()).limit(1).correlate(invitations).scalar_subquery()


def follow_up_addressed(invitation_id):
    marker, reply = events.alias(), events.alias()
    latest_reply = select(func.max(reply.c.recorded_at)).where(
        reply.c.invitation_id == invitation_id, reply.c.reply_status == 'Replied',
        reply.c.action.in_(EMAIL_ACTIONS)).correlate(invitations).scalar_subquery()
    return select(marker.c.id).where(marker.c.invitation_id == invitation_id,
        marker.c.action == FOLLOW_UP_ADDRESSED_ACTION,
        marker.c.recorded_at > func.coalesce(latest_reply, '')).correlate(invitations).exists()


def resolve_follow_ups(conn, contact_type, contacts):
    if not contacts:
        return
    current_events = select(latest_event_id()).where(invitations.c.contact_type == contact_type,
        tuple_(invitations.c.contact_id, func.lower(func.trim(invitations.c.recipient_email))).in_(contacts))
    conn.execute(update(events).where(events.c.id.in_(current_events), events.c.follow_up.is_(True),
        events.c.reply_status != 'Delivery failed').values(follow_up=False))


def _project(conn, contact_id, contact_type, *, candidate_reply=None):
    from outreach.database import contacts, utcnow
    latest = _latest(conn, contact_id, contact_type)
    event = _last_event(conn, latest['id']) if latest else None
    contact = update(contacts).where(contacts.c.contact_id == contact_id, contacts.c.contact_type == contact_type)
    now = utcnow()
    conn.execute(contact.values(response_status=event['reply_status'] if event else 'No reply', updated_at=now))
    # Only a response from the current sent invitation can advance the shared status.
    # A reply cannot overwrite staff confirmation, closure or a restriction.
    if not latest or not latest['sent_at'] or candidate_reply != latest['id'] or not event:
        return
    stage = {'Declined': 'Declined', 'Interested': 'Needs follow-up', 'Question received': 'Needs follow-up'}.get(event['outcome'])
    if stage:
        open_statuses = ('Invited', 'Needs follow-up', 'Accepted') if stage == 'Declined' else ('Invited', 'Needs follow-up')
        conn.execute(contact.where(contacts.c.status.in_(open_statuses), contacts.c.suppression_status != 'blocked')
            .values(status=stage, updated_at=now))


def public_invitation(engine, token):
    if not re.fullmatch(r'[0-9a-f-]{36}\.[A-Za-z0-9_-]{43}', str(token)):
        raise ValueError('This response link is invalid, expired or no longer available.')
    identifier = token.split('.', 1)[0]
    with engine.connect() as conn:
        row = conn.execute(select(invitations).where(invitations.c.id == identifier)).mappings().first()
        if not row or not hmac.compare_digest(token, token_for(row)) or row['revoked_at'] or row['expires_at'] <= _now().isoformat():
            raise ValueError('This response link is invalid, expired or no longer available.')
        contact = _contact(conn, row['contact_id'], row['contact_type'])
        if contact['email'].casefold() != row['recipient_email'].casefold():
            raise ValueError('This response link is no longer available. Contact the organising team.')
        # A public reader receives no address, team notes, account or response history.
        return {k: row[k] for k in ('id', 'name', 'contact_type', 'revision')}


def _apply_outlook_decision(conn, invitation, contact, outcome, received_at, *, existing_event_id=None,
                            replace_outcome=''):
    """Update an open invitation's status and return whether the reply needs review."""
    from outreach.database import contacts

    latest = _latest(conn, contact['contact_id'], contact['contact_type'])
    newer = select(func.max(events.c.received_at)).where(
        events.c.invitation_id == invitation['id'], events.c.reply_status == 'Replied',
        events.c.action.in_(('reply', OUTLOOK_DECISION_ACTION, OUTLOOK_QUOTE_ACTION)))
    if existing_event_id:
        newer = newer.where(events.c.id != existing_event_id)
    newest_reply = conn.scalar(newer)
    if (not latest or latest['id'] != invitation['id'] or not invitation['sent_at']
            or received_at < invitation['sent_at'] or (newest_reply and received_at <= newest_reply)
            or contact['suppression_status'] == 'blocked'):
        return True
    if contact['status'] == outcome:
        return False
    if contact['status'] not in ('Invited', 'Needs follow-up') and (
            not replace_outcome or contact['status'] != replace_outcome):
        return True
    conn.execute(update(contacts).where(contacts.c.id == contact['id']).values(status=outcome))
    return False


def _has_staff_conflict(conn, invitation_id, outcome):
    return bool(conn.scalar(select(events.c.id).where(events.c.invitation_id == invitation_id,
        events.c.source.in_(('manual', 'copilot_import', 'personal_link')), events.c.outcome.in_(OUTLOOK_DECISIONS),
        events.c.outcome != outcome).limit(1)))


def _applied_outlook_outcome(event):
    if event and event['source'] == 'outlook_helper' and event['action'] == OUTLOOK_DECISION_ACTION and not event['follow_up']:
        return event['outcome']
    return ''


def classify_synced_reply(conn, invitation_id, event_id, owner, outcome, *, from_folder=False):
    """Classify an existing, verified Outlook reply without adding another email."""
    from prism.collaboration import log

    event = conn.execute(select(events).where(events.c.id == event_id, events.c.invitation_id == invitation_id,
        events.c.source == 'outlook_helper', events.c.actor == owner,
        events.c.reply_status == 'Replied')).mappings().first()
    if not event or outcome not in OUTLOOK_DECISIONS:
        return
    previous_decision = from_folder and event['action'] == OUTLOOK_DECISION_ACTION
    if previous_decision:
        if event['outcome'] == outcome:
            return
    elif event['action'] != 'reply' or event['outcome']:
        return
    invitation = conn.execute(select(invitations).where(invitations.c.id == invitation_id)).mappings().one()
    try:
        contact = _contact(conn, invitation['contact_id'], invitation['contact_type'])
    except ValueError:
        return
    if contact['email'].casefold() != invitation['recipient_email'].casefold():
        return
    follow_up = _has_staff_conflict(conn, invitation_id, outcome) or _apply_outlook_decision(
        conn, invitation, contact, outcome, event['received_at'], existing_event_id=event_id,
        replace_outcome=_applied_outlook_outcome(event) if from_folder else '')
    conn.execute(update(events).where(events.c.id == event_id).values(
        action=OUTLOOK_DECISION_ACTION, outcome=outcome, follow_up=follow_up))
    conn.execute(update(invitations).where(invitations.c.id == invitation_id)
                 .values(revision=invitations.c.revision + 1))
    _project(conn, invitation['contact_id'], invitation['contact_type'])
    log(conn, owner, 'Outlook reply interpreted', {'invitation_id': invitation_id,
        'contact_id': invitation['contact_id'], 'source': 'outlook_helper', 'outcome': outcome,
        **({'evidence': 'Outlook folder'} if from_folder else {})})


def record(engine, invitation_id, *, reply_status, outcome='', notes='', follow_up=False,
           received_at=None, request_id, expected_revision, public_token=None, action='reply', helper_source=False,
           simulated=False, graph_source=False, imported=False, connected_device=None, from_folder=False, _connection=None):
    from prism.collaboration import lock, log
    from prism.access import actor
    if sum((bool(helper_source), public_token is not None, bool(simulated), bool(graph_source), bool(imported))) > 1:
        raise ValueError('Invalid response source.')
    if simulated:
        from prism.testing import is_test_instance
        if not is_test_instance():
            raise ValueError('Simulated correspondence requires the isolated PRISM Test database.')
        from prism.test_correspondence import require_test_database
        require_test_database(engine)
    source = ('copilot_import' if imported else 'simulation' if simulated else 'personal_link' if public_token is not None
              else 'outlook_helper' if helper_source else 'microsoft_graph' if graph_source else 'manual')
    owner = 'Invitation link respondent' if public_token is not None else actor()
    allowed_actions = (EMAIL_ACTIONS if helper_source else
                       (*MANUAL_CORRESPONDENCE_ACTIONS, COPILOT_DECISION_ACTION) if imported else
                       (*MANUAL_CORRESPONDENCE_ACTIONS, 'decision', 'follow_up', FOLLOW_UP_ADDRESSED_ACTION)
                       if source == 'manual' else ('reply',))
    if action not in allowed_actions:
        raise ValueError('Invalid response action.')
    interpreted = action == OUTLOOK_DECISION_ACTION or (action == OUTLOOK_QUOTE_ACTION and outcome in OUTLOOK_DECISIONS)
    if action == OUTLOOK_QUOTE_ACTION and (not connected_device or reply_status != 'Replied'):
        raise ValueError('A quoted reply requires a connected Outlook helper.')
    if interpreted and (not connected_device or reply_status != 'Replied' or outcome not in OUTLOOK_DECISIONS):
        raise ValueError('An interpreted reply requires a connected Outlook helper and an explicit decision.')
    identifier = str(uuid.UUID(request_id))
    notes = str(notes).strip()
    valid_statuses = {SENT_ACTION: ('Sent',), INVITATION_NOTE_ACTION: ('Recorded',),
                      FOLLOW_UP_ADDRESSED_ACTION: ('Recorded',)}.get(action, REPLY_STATUSES)
    if reply_status not in valid_statuses or outcome not in OUTCOMES or len(notes) > 4000:
        raise ValueError('Choose a valid reply and outcome, with notes of up to 4,000 characters.')
    if reply_status != 'Replied' and outcome:
        raise ValueError('Automatic replies and delivery failures do not establish a candidate decision.')
    if type(follow_up) is not bool or type(expected_revision) is not int:
        raise ValueError('Invalid response version or follow-up value.')
    if source == 'personal_link' and (reply_status != 'Replied' or outcome not in PUBLIC_OUTCOMES):
        raise ValueError('Choose interested, decline or ask a question.')
    if outcome == 'Question received' and not notes:
        raise ValueError('Enter your question before submitting.')
    now = _now()
    received = now if source == 'personal_link' else received_at
    if received is None and action not in (INVITATION_NOTE_ACTION, FOLLOW_UP_ADDRESSED_ACTION):
        received = now
    received_stamp = _correspondence_date(received, now)
    with (engine.begin() if _connection is None else nullcontext(_connection)) as conn:
        if _connection is None:
            lock(conn, 'outreach')
        if connected_device:
            from prism.outlook_tracking import devices
            if not conn.scalar(select(devices.c.active).where(devices.c.id == connected_device)):
                raise ValueError('Mailbox connection was disabled.')
        row = conn.execute(select(invitations).where(invitations.c.id == invitation_id)).mappings().first()
        if not row:
            raise ValueError('Invitation not found. Refresh the Outreach list.')
        if public_token is not None:
            # All token/availability checks run again inside the write lock.
            if (not hmac.compare_digest(str(public_token), token_for(row)) or row['revoked_at']
                    or row['expires_at'] <= now.isoformat()):
                raise ValueError('This response link is invalid, expired or no longer available.')
        contact = _contact(conn, row['contact_id'], row['contact_type'])
        if contact['email'].casefold() != row['recipient_email'].casefold():
            raise ValueError('The invitation address changed. Contact the organising team.')
        previous = conn.execute(select(events).where(events.c.id == identifier)).mappings().first()
        if previous:
            if ((previous['invitation_id'], previous['source'], previous['actor'], previous['reply_status'],
                    previous['outcome'], previous['notes'], previous['action']) != (
                    invitation_id, source, owner, reply_status, outcome, notes, action)
                    or (not interpreted and previous['follow_up'] != follow_up)):
                raise ValueError('Start a new response to save different details.')
            if source != 'personal_link' and previous['received_at'] != received_stamp:
                raise ValueError('Start a new response to change the received date.')
            return row['revision']
        if row['revision'] != expected_revision:
            raise ValueError('A newer response was saved. Refresh and review it before making another change.')
        if source == 'personal_link':
            submitted = conn.scalar(select(func.count()).select_from(events).where(events.c.invitation_id == invitation_id,
                events.c.source == 'personal_link', events.c.recorded_at >= (now - timedelta(hours=1)).isoformat()))
            if submitted >= 10:
                raise ValueError('This response has been updated several times. Please contact the organising team or try again later.')
        last = _last_event(conn, invitation_id)
        if action == FOLLOW_UP_ADDRESSED_ACTION:
            from outreach.config import outreach_status_label

            stage = outreach_status_label(contact['status'], contact['suppression_status'])
            delivery_failure = last and last['reply_status'] == 'Delivery failed' and last['action'] != 'follow_up'
            needs_follow_up = stage == 'Needs follow-up' or (last and last['follow_up'])
            if (stage in ('Accepted', 'Outreach blocked') or delivery_failure or not needs_follow_up or follow_up
                    or conn.scalar(select(follow_up_addressed(invitation_id)))):
                raise ValueError('This correspondence has no outstanding follow-up. Refresh Track replies.')
        if action in {'decision', 'follow_up'}:
            if action == 'decision' and (not last or last['reply_status'] != 'Replied' or reply_status != 'Replied'):
                raise ValueError('Record a human reply before updating the decision.')
            if action == 'follow_up':
                needs_follow_up = last and (last['follow_up'] or
                    (last['reply_status'] == 'Delivery failed' and last['action'] != 'follow_up'))
                if (not needs_follow_up or follow_up or
                        (reply_status, outcome, notes) != (last['reply_status'], last['outcome'], last['notes'])):
                    raise ValueError('Review the latest follow-up before marking it complete.')
            received_stamp = last['received_at']
        if interpreted:
            conflicting_decision = (last and last['action'] not in (OUTLOOK_DECISION_ACTION, OUTLOOK_QUOTE_ACTION)
                                    and last['outcome'] in OUTLOOK_DECISIONS and last['outcome'] != outcome)
            if from_folder:
                conflicting_decision = _has_staff_conflict(conn, invitation_id, outcome)
            follow_up = bool(conflicting_decision) or _apply_outlook_decision(
                conn, row, contact, outcome, received_stamp,
                replace_outcome=_applied_outlook_outcome(last) if from_folder else '')
        # Keep append order when several writes share the same clock tick.
        last_recorded = conn.scalar(select(func.max(events.c.recorded_at)).where(events.c.invitation_id == invitation_id))
        recorded = max(now, datetime.fromisoformat(last_recorded) + timedelta(microseconds=1)) if last_recorded else now
        conn.execute(insert(events).values(id=identifier, invitation_id=invitation_id, source=source, actor=owner,
            received_at=received_stamp, recorded_at=recorded.isoformat(), reply_status=reply_status,
            outcome=outcome, notes=notes, follow_up=bool(follow_up), action=action))
        conn.execute(update(invitations).where(invitations.c.id == invitation_id).values(revision=row['revision'] + 1))
        if action != FOLLOW_UP_ADDRESSED_ACTION:
            _project(conn, row['contact_id'], row['contact_type'],
                     candidate_reply=invitation_id if source == 'personal_link' else None)
        label = {'follow_up': 'Follow-up completed', FOLLOW_UP_ADDRESSED_ACTION: 'Follow-up addressed',
                 'decision': 'Reply decision updated',
                 OUTLOOK_DECISION_ACTION: 'Outlook reply interpreted',
                 OUTLOOK_QUOTE_ACTION: 'Candidate reply recovered from Outlook follow-up',
                 SENT_ACTION: 'Outgoing correspondence recorded', INVITATION_NOTE_ACTION: 'Invitation note recorded'}.get(action)
        log(conn, owner, 'Correspondence imported' if imported else label or ('Candidate response submitted' if source == 'personal_link' else
            'Outlook reply synchronised' if source == 'outlook_helper' else
            'Microsoft Graph reply synchronised' if source == 'microsoft_graph' else
            'Fictitious reply simulated' if source == 'simulation' else 'Reply recorded'),
            {'invitation_id': invitation_id, 'contact_id': row['contact_id'], 'source': source, 'reply_status': reply_status,
             'outcome': outcome, **({'evidence': 'Outlook folder'} if from_folder else {})})
        return row['revision'] + 1


def _correspondence_date(value, now):
    if value is None:
        return ''
    if value.tzinfo is None:
        raise ValueError('Choose a response date with a timezone.')
    value = value.astimezone(timezone.utc)
    if value > now + timedelta(minutes=1):
        raise ValueError('The reply date cannot be in the future.')
    return value.isoformat()


def edit_manual_correspondence(engine, invitation_id, event_id, *, notes, received_at, follow_up, expected_revision):
    from prism.access import actor
    from prism.collaboration import lock, log

    owner = actor()
    notes = notes.strip()
    if not notes or len(notes) > 4000:
        raise ValueError('Enter correspondence or notes of up to 4,000 characters.')
    if type(follow_up) is not bool:
        raise ValueError('Choose a valid follow-up value.')
    received = _correspondence_date(received_at, _now())
    with engine.begin() as conn:
        lock(conn, 'outreach')
        row = conn.execute(select(invitations).where(invitations.c.id == invitation_id)).mappings().first()
        if not row or row['revision'] != expected_revision:
            raise ValueError('Correspondence changed. Reopen it before editing.')
        contact = _contact(conn, row['contact_id'], row['contact_type'])
        if contact['email'].casefold() != row['recipient_email'].casefold():
            raise ValueError('The candidate’s address changed. Reopen the correspondence.')
        match = (events.c.id == event_id, events.c.invitation_id == invitation_id, events.c.source == 'manual',
                 events.c.action.in_(MANUAL_CORRESPONDENCE_ACTIONS))
        event = conn.execute(select(events).where(*match)).mappings().first()
        if not event:
            raise ValueError('Only manually added correspondence can be edited.')
        if not received and event['action'] != INVITATION_NOTE_ACTION:
            raise ValueError('Enter the date and time of the correspondence.')
        changes = {'notes': notes, 'received_at': received}
        if event['action'] == 'reply':
            changes['follow_up'] = follow_up
        changes = {key: value for key, value in changes.items() if event[key] != value}
        if not changes:
            return
        conn.execute(update(events).where(*match).values(**changes))
        conn.execute(update(invitations).where(invitations.c.id == invitation_id).values(revision=expected_revision + 1))
        log(conn, owner, 'Manual correspondence edited', {'invitation_id': invitation_id, 'event_id': event_id,
            'fields': list(changes)})


def list_invitations(engine, contact_id, contact_type):
    from prism.access import actor
    actor()
    with engine.connect() as conn:
        _contact(conn, contact_id, contact_type)
        return [dict(r) for r in conn.execute(select(invitations).where(invitations.c.contact_id == contact_id,
            invitations.c.contact_type == contact_type).order_by(invitations.c.created_at.desc(), invitations.c.id.desc())).mappings()]


def history(engine, invitation_id):
    from prism.access import actor
    actor()
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(events).where(events.c.invitation_id == invitation_id)
            .order_by(*event_order(summary=False))).mappings()]


def revoke(engine, invitation_id, *, expected_revision):
    from prism.access import actor
    from prism.collaboration import lock, log
    owner = actor()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        row = conn.execute(select(invitations).where(invitations.c.id == invitation_id)).mappings().one()
        _contact(conn, row['contact_id'], row['contact_type'])
        if row['revision'] != expected_revision:
            raise ValueError('A newer response was saved. Refresh before disabling this link.')
        conn.execute(update(invitations).where(invitations.c.id == invitation_id).values(
            revoked_at=_now().isoformat(), revision=row['revision'] + 1))
        log(conn, owner, 'Personal response link disabled', {'invitation_id': invitation_id})


def enrich_frame(engine, frame):
    from prism.access import actor
    actor()
    result = frame.copy()
    for key in ('response_outcome', 'response_received_at', 'response_follow_up', 'response_invitation_id'):
        result[key] = ''
    if result.empty:
        return result
    ids = list(result['contact_id'].astype(str))
    with engine.connect() as conn:
        records = [dict(r) for r in conn.execute(select(invitations).where(invitations.c.contact_id.in_(ids))
            .order_by(_priority().desc(), invitations.c.sent_at.desc(), invitations.c.created_at.desc(), invitations.c.id.desc())).mappings()]
        latest = {}
        for row in records:
            latest.setdefault(row['contact_id'], row)
        event_rows = conn.execute(select(events).where(events.c.invitation_id.in_([r['id'] for r in latest.values()]),
            events.c.action.not_in(NON_REPLY_ACTIONS))
            .order_by(*event_order())).mappings()
        last = {}
        for event in event_rows:
            last.setdefault(event['invitation_id'], event)
    for index, contact in result.iterrows():
        row = latest.get(str(contact['contact_id']))
        event = last.get(row['id']) if row else None
        if row:
            result.at[index, 'response_invitation_id'] = row['id']
            result.at[index, 'response_status'] = event['reply_status'] if event else 'No reply'
        if event:
            result.at[index, 'response_outcome'] = event['outcome']
            result.at[index, 'response_received_at'] = event['received_at']
            result.at[index, 'response_follow_up'] = 'Yes' if event['follow_up'] else ''
    return result


def append_link(body, url):
    return body.rstrip() + '\n\nPlease [respond to this invitation](<' + url + '>). You can also reply to this email.'
