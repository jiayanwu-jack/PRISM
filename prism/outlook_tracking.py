"""Opt-in local Outlook metadata exchange; never reads a mailbox in Python."""
from datetime import datetime, timedelta, timezone
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import threading
import uuid

from sqlalchemy import Boolean, Column, Index, MetaData, String, Table, Text, and_, delete, func, insert, or_, select, update
from prism import collaboration, responses
from prism.reply_intent import infer_decision, quoted_reply, windows_rules

HELPER_READY_STATUS = 'Ready to sync replies'
SYNC_ACTIVITY = 'Sync replies'

metadata = MetaData()
devices = Table('prism_outlook_devices', metadata,
    Column('id', String(36), primary_key=True), Column('owner', String(320), nullable=False),
    Column('secret', Text, nullable=False), Column('active', Boolean, nullable=False),
    Column('created_at', String(40), nullable=False), Column('last_seen', String(40), nullable=False, default=''),
    Column('status', Text, nullable=False, default='Waiting for helper'))
helper_versions = Table('prism_outlook_helper_versions', metadata,
    Column('device_id', String(36), primary_key=True), Column('version', String(23), nullable=False))
sent_links = Table('prism_outlook_sent_links', metadata,
    Column('message_id', String(512), primary_key=True), Column('invitation_id', String(36), nullable=False),
    Column('sent_at', String(40), nullable=False), Column('device_id', String(36), nullable=False))
inbox = Table('prism_outlook_inbox', metadata,
    Column('id', String(64), primary_key=True), Column('device_id', String(36), nullable=False),
    Column('payload', Text, nullable=False), Column('suggestions', Text, nullable=False),
    Column('invitation_id', String(36), nullable=False, default=''), Column('state', String(24), nullable=False),
    Column('reason', Text, nullable=False), Column('created_at', String(40), nullable=False))
Index('ix_prism_outlook_review', inbox.c.state, inbox.c.created_at)
Index('ix_prism_outlook_invitation', inbox.c.invitation_id, inbox.c.state)
message_links = Table('prism_outlook_message_links', metadata, Column('event_id', String(36), primary_key=True),
    Column('owner', String(320), primary_key=True), Column('location', Text, nullable=False),
    Column('device_id', String(36), nullable=False, default=''))
folder_catalogs = Table('prism_outlook_folder_catalogs', metadata,
    Column('device_id', String(36), primary_key=True), Column('request_id', String(32), primary_key=True),
    Column('expires_at', String(40), nullable=False), Column('payload', Text, nullable=False))
folder_preferences = Table('prism_outlook_folder_preferences', metadata,
    Column('device_id', String(36), primary_key=True), Column('label', Text, nullable=False))
workspace_folders = Table('prism_outlook_workspace_folders', metadata,
    Column('device_id', String(36), primary_key=True), Column('workspace', String(16), primary_key=True),
    Column('selection', Text, nullable=False))
scan_reports = Table('prism_outlook_scan_reports', metadata,
    Column('device_id', String(36), primary_key=True), Column('request_id', String(32), primary_key=True),
    Column('updated_at', String(40), nullable=False), Column('complete', Boolean, nullable=False),
    Column('state', String(16), nullable=False), Column('detail', Text, nullable=False),
    Column('baseline', Text, nullable=False))
MAX_BYTES = 2 * 1024 * 1024
MAX_MESSAGE_TEXT = 24000
_services = {}
_service_lock = threading.Lock()


def initialise(engine):
    metadata.create_all(engine)
    for index in inbox.indexes:
        index.create(engine, checkfirst=True)


def _cipher():
    from sourcing.settings import Settings
    from prism.runtime import SOURCING_DIR
    return Settings(None, data_dir=SOURCING_DIR)._cipher()


def directory(engine, root=None):
    # Always outside the synced project, and separate for every database.
    base = Path(root) if root else Path(os.getenv('LOCALAPPDATA', Path.home() / 'AppData/Local')) / 'PRISM/OutlookTracking'
    return base / hashlib.sha256(str(engine.url).encode()).hexdigest()[:16]


def _local():
    from prism.access import cloud_mode
    if cloud_mode():
        raise ValueError('Outlook reply tracking is available in the local PRISM app. Online reply sync needs a separate connection.')


def pack(payload, secret):
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()
    return {'payload': base64.b64encode(raw).decode(), 'signature': hmac.new(bytes.fromhex(secret), raw, hashlib.sha256).hexdigest()}


def unpack(envelope, secret):
    raw = base64.b64decode(envelope['payload'], validate=True)
    if len(raw) > MAX_BYTES or not hmac.compare_digest(envelope['signature'], hmac.new(bytes.fromhex(secret), raw, hashlib.sha256).hexdigest()):
        raise ValueError('Invalid helper report signature or size.')
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError('Invalid helper report.')
    return payload


def _atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.writing')
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)


def connect(engine, *, root=None):
    _local()
    from prism.access import actor
    from prism.collaboration import log, lock
    owner = actor()
    identifier, secret = str(uuid.uuid4()), secrets.token_hex(32)
    with engine.begin() as conn:
        lock(conn, 'outreach')
        previous = [dict(r) for r in conn.execute(select(devices).where(devices.c.owner == owner, devices.c.active.is_(True))).mappings()]
        conn.execute(update(devices).where(devices.c.owner == owner, devices.c.active.is_(True)).values(active=False, status='Replaced by a new helper connection'))
        conn.execute(insert(devices).values(id=identifier, owner=owner, secret=_cipher().encrypt(secret.encode()).decode(),
            active=True, created_at=responses._now().isoformat(), last_seen='', status='Waiting for mailbox selection in Windows helper'))
        log(conn, owner, 'Outlook reply helper connection prepared', {'device_id': identifier})
    for row in previous:
        _disabled_work(engine, row, root)
    service = start(engine, root=root)
    service.tick()
    return connection_uri(identifier, secret, work_path=str(directory(engine, root) / identifier / 'work.json'))


def connection_uri(identifier, secret, **destination):
    payload = {'version': 1, 'created': int(responses._now().timestamp()), 'device_id': identifier,
        'secret': secret, **destination}
    import gzip
    encoded = base64.urlsafe_b64encode(gzip.compress(json.dumps(payload).encode(), mtime=0)).decode().rstrip('=')
    return 'prism-outlook://track/?data=' + encoded


def disconnect(engine, device_id, *, root=None):
    from prism.access import actor
    from prism.collaboration import lock, log
    owner = actor()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        row = conn.execute(select(devices).where(devices.c.id == device_id)).mappings().one()
        if row['owner'] != owner:
            raise ValueError('Only the paired user can disconnect this helper.')
        conn.execute(update(devices).where(devices.c.id == device_id).values(active=False, status='Disconnected'))
        log(conn, owner, 'Outlook reply helper disconnected', {'device_id': device_id})
    _disabled_work(engine, row, root)


def _disabled_work(engine, row, root):
    secret = _cipher().decrypt(row['secret'].encode()).decode()
    _atomic(directory(engine, root) / row['id'] / 'work.json', pack(dict(version=1, device_id=row['id'],
        created=int(responses._now().timestamp()), enabled=False, invitations=[], sent_links=[]), secret))


def _subject(value):
    return re.sub(r'^(?:(?:re|fw|fwd|aw)\s*:\s*)+', '', str(value).strip(), flags=re.I).casefold()


def _date(value):
    result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if result.tzinfo is None or result > responses._now() + timedelta(minutes=5):
        raise ValueError('Invalid Outlook date.')
    return result.astimezone(timezone.utc)


def _message_id(value):
    value = str(value or '').strip()
    return value if re.fullmatch(r'<[^<>\s]{1,500}>', value) else ''


WORK_LIMIT = 1000


def _work(conn, owner=None, *, limit=WORK_LIMIT, invitation_id=None):
    from outreach.database import contacts
    from prism.access import cloud_mode
    from sourcing.outreach_sync import QUEUES
    query = select(responses.invitations).join(contacts,
        contacts.c.contact_id == responses.invitations.c.contact_id).where(contacts.c.active.is_(True),
        contacts.c.source_queue.in_(list(QUEUES.values())), contacts.c.email == responses.invitations.c.recipient_email,
        or_(responses.invitations.c.is_legacy.is_(False),
            responses.invitations.c.id.in_(select(sent_links.c.invitation_id))),
        or_(responses.invitations.c.sent_at != '',
            responses.invitations.c.created_at >= (responses._now() - timedelta(days=180)).isoformat()))
    if invitation_id is not None:
        query = query.where(responses.invitations.c.id == invitation_id)
    if owner:
        query = query.where(responses.invitations.c.created_by == owner)
        if cloud_mode():
            from prism import user_access
            policy = user_access.state(conn)
            principal = user_access.account(owner)
            queues = [queue for workspace, queue in QUEUES.items()
                      if user_access.allows(policy, principal, workspace, 'Track replies')]
            query = query.where(contacts.c.source_queue.in_(queues))
    query = query.order_by(responses.invitations.c.created_at.desc())
    if limit is not None:
        query = query.limit(limit)
    records = conn.execute(query).mappings()
    return [dict(r) for r in records]


def work_payload(conn, device_id, *, owner=None, classify_replies=False):
    work = _work(conn, owner, limit=WORK_LIMIT + 1)
    work_limited = len(work) > WORK_LIMIT
    work = work[:WORK_LIMIT]
    from outreach.database import messages
    invitation_ids = [row['id'] for row in work]
    confirmed = set(conn.scalars(select(messages.c.invitation_id).where(
        messages.c.invitation_id.in_(invitation_ids), messages.c.status == 'Sent')))
    links = [{**row, 'confirmed': row['invitation_id'] in confirmed} for row in conn.execute(select(sent_links).where(
        sent_links.c.invitation_id.in_(invitation_ids))).mappings()]
    include_text = owner is None and _local_message_text({})
    share_text = bool(owner and classify_replies)
    owned_devices = set(conn.scalars(select(devices.c.id).where(devices.c.owner == owner))) if share_text else set()
    existing_threads = list(conn.execute(select(inbox.c.id, inbox.c.invitation_id, inbox.c.payload,
        inbox.c.reason, inbox.c.device_id).where(
        inbox.c.invitation_id.in_(invitation_ids), inbox.c.state == 'recorded')
        .order_by(inbox.c.created_at.desc()).limit(3000)).mappings())
    thread_ids, text_keys, with_text, folder_decisions = [], [], set(), []
    for row in existing_threads:
        mail = json.loads(row['payload'])
        if row['device_id'] == device_id and (outcome := mail.get('folder_outcome')):
            folder_decisions.append(f"{row['id']}|{outcome}")
        if original_id := _message_id(mail.get('message_id')):
            thread_ids.append(original_id)
        if 'message_text' in mail and row['reason'] != QUOTED_REPLY_REASON and (not share_text or mail.get('shared_text')):
            with_text.add(mail['message_id'])
        elif include_text or (row['device_id'] in owned_devices and
                (row['reason'] != QUOTED_REPLY_REASON or row['device_id'] == device_id)):
            text_keys.append(row['id'])
    if include_text or share_text:
        for link in links:
            link['needs_text'] = link['message_id'] not in with_text
    seen_query = select(inbox.c.id).where(inbox.c.created_at >= (responses._now() - timedelta(days=30)).isoformat())
    if owner:
        seen_query = seen_query.where(inbox.c.device_id == device_id)
    seen = list(conn.execute(seen_query.order_by(inbox.c.created_at.desc()).limit(10000)).scalars())
    review_rows = conn.execute(select(inbox.c.id, inbox.c.payload).where(inbox.c.device_id == device_id,
        inbox.c.state == 'review', inbox.c.reason == REVIEW_MATCH_REASON).limit(1000)).mappings()
    project_reviews = []
    for row in review_rows:
        mail = json.loads(row['payload'])
        if not mail.get('project_recipients'):
            project_reviews.append(row['id'])
        if outcome := mail.get('folder_outcome'):
            folder_decisions.append(f"{row['id']}|{outcome}")
    result = {'version': 1, 'device_id': device_id, 'created': int(responses._now().timestamp()),
        'invitations': [{k: row[k] for k in ('id', 'recipient_email', 'subject', 'created_at', 'sent_at', 'created_by')}
                        for row in work],
        'sent_links': links, 'seen_replies': seen, 'project_review_keys': project_reviews,
        'thread_ids': thread_ids, 'include_message_text': include_text, 'share_message_text': share_text,
        'message_text_keys': text_keys, 'reply_folder_decisions': folder_decisions,
        'work_limited': work_limited}
    if classify_replies:
        by_id = {invitation['id']: invitation for invitation in work}
        result['reply_decision_rules'] = windows_rules()
        result['reply_decision_keys'] = [row['id'] for row in existing_threads
            if row['device_id'] == device_id and row['reason'] in DECISION_MATCH_REASONS
            and (mail := json.loads(row['payload']))
            and 'folder_outcome' not in mail and 'reply_decision' not in mail
            and not (mail.get('automatic') or mail.get('delivery_failure'))
            and mail.get('sender') == by_id[row['invitation_id']]['recipient_email'].casefold()]
    return result


def _local_message_text(device):
    from prism.access import cloud_mode
    return not cloud_mode() and not device.get('scope_owner') and device.get('transport') != 'graph'


def _message_text(device, item):
    value = item.get('message_text')
    if not _local_message_text(device) or not isinstance(value, str):
        return {}
    return {'message_text': value[:MAX_MESSAGE_TEXT],
            'text_truncated': len(value) > MAX_MESSAGE_TEXT or item.get('text_truncated') is True}


def _shared_message_text(device, item):
    value = item.get('shared_message_text')
    if (not device.get('scope_owner') or device.get('transport') == 'graph'
            or not isinstance(value, str) or not value.strip()):
        return {}
    return {'message_text': value[:MAX_MESSAGE_TEXT], 'shared_text': True,
            'text_truncated': len(value) > MAX_MESSAGE_TEXT or item.get('text_truncated') is True}


def _store_invitation_email(engine, conn, invitation, paired, item, at, subject, text):
    if not text:
        return
    from prism.access import _principal, Principal
    from prism.outlook_messages import mapi_id
    mid = item['message_id'].strip()
    identifier = hashlib.sha256(mid.encode()).hexdigest()
    previous = conn.execute(select(inbox.c.invitation_id, inbox.c.state, inbox.c.payload)
        .where(inbox.c.id == identifier)).mappings().first()
    if previous and previous['state'] in {'recorded', 'ignored'}:
        if previous['state'] == 'recorded' and previous['invitation_id'] == invitation['id'] and text.get('shared_text'):
            payload = json.loads(previous['payload'])
            if not payload.get('shared_text'):
                conn.execute(update(inbox).where(inbox.c.id == identifier)
                             .values(payload=json.dumps({**payload, **text})))
        return
    event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'prism-outlook:' + identifier))
    revision = conn.scalar(select(responses.invitations.c.revision).where(
        responses.invitations.c.id == invitation['id']))
    token = _principal.set(Principal(paired['owner']))
    try:
        responses.record(engine, invitation['id'], reply_status='Sent', notes='Subject: ' + subject,
            received_at=at, request_id=event_id, expected_revision=revision,
            helper_source=True, action=responses.SENT_ACTION, _connection=conn)
    finally:
        _principal.reset(token)
    data = dict(message_id=mid, original_invitation=True, **text,
                entry_id=mapi_id(item.get('entry_id')), store_id=mapi_id(item.get('store_id')))
    values = dict(device_id=paired['id'], invitation_id=invitation['id'], payload=json.dumps(data),
                  state='recorded', reason='Original Outlook invitation', suggestions='[]')
    if previous:
        conn.execute(update(inbox).where(inbox.c.id == identifier).values(**values))
    else:
        conn.execute(insert(inbox).values(id=identifier, created_at=responses._now().isoformat(), **values))


def _record_classic_send(conn, row, device, at, subject):
    from outreach.database import OUTLOOK_SYNC_BATCH_PREFIX, campaigns, contacts, messages, utcnow
    from prism.collaboration import log, stamp

    existing = conn.execute(select(messages.c.id, messages.c.sent_at).where(
        messages.c.invitation_id == row['id'], messages.c.status == 'Sent')).first()
    if existing:
        # Confirmation is per invitation; scanning the same message again
        # or finding another copy must not create a second send record.
        sent_at = min(at, datetime.fromisoformat(stamp(existing.sent_at)))
        conn.execute(update(messages).where(messages.c.id == existing.id).values(sent_at=sent_at))
    else:
        sent_at = at
        audience = row['contact_type']
        reference = f'{OUTLOOK_SYNC_BATCH_PREFIX}{audience.upper()}-{at:%Y%m%d}'
        batch = conn.scalar(select(campaigns.c.id).where(campaigns.c.campaign_ref == reference))
        if batch is None:
            batch = conn.execute(insert(campaigns).values(campaign_ref=reference, name='Outlook Classic sync',
                audience_type=audience, subject_template='', body_template='', mode='outlook_classic', created_at=at)
                ).inserted_primary_key[0]
        conn.execute(insert(messages).values(campaign_id=batch, contact_id=row['contact_id'], subject=subject or row['subject'],
            recipient_email=row['recipient_email'], recorded_by=device['owner'], status='Sent', sent_at=sent_at,
            invitation_id=row['id']))
    person = responses._contact(conn, row['contact_id'], row['contact_type'])
    previous = stamp(person['last_contacted_at'])
    if not previous or at >= datetime.fromisoformat(previous):
        status = person['status']
        if person['suppression_status'] != 'blocked' and status in {'', 'Not contacted', 'Ready', 'Send failed'}:
            status = 'Invited'
        conn.execute(update(contacts).where(contacts.c.id == person['id']).values(
            status=status, last_contacted_at=at, updated_at=utcnow()))
    responses.mark_sent(conn, row['id'], row['contact_id'], row['contact_type'], row['recipient_email'], sent_at,
                        row['created_by'], observed=True)
    log(conn, device['owner'], 'Invitation detected in Outlook', {
        'invitation_id': row['id'], 'contact_id': row['contact_id'], 'device_id': device['id'], 'sent_at': at.isoformat()})


def _record_project_message_identity(conn, matches, mid, at, subject):
    """Use the actual send as the identity when several unsent drafts are equivalent."""
    candidate = matches[0]
    identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, 'prism:project-send:' + mid))
    row = {**candidate, 'id': identifier, 'draft_key': hashlib.sha256(identifier.encode()).hexdigest(),
           'subject': subject, 'created_at': at.isoformat(), 'revision': 0,
           'expires_at': (at + timedelta(days=180)).isoformat(), 'revoked_at': at.isoformat()}
    conn.execute(insert(responses.invitations).values(**row))
    return row


def _register_sent(engine, device, item):
    from outreach.database import messages
    from prism.collaboration import lock
    from prism.outlook_messages import mapi_id

    mid = _message_id(item.get('message_id'))
    if not mid:
        return
    at = _date(item['sent_at'])
    recipients = {value.strip().casefold() for value in item.get('recipients', []) if isinstance(value, str)}
    subject = str(item.get('subject') or '').strip()[:998]
    graph = device.get('transport') == 'graph'
    project_copy = not graph and item.get('source') == 'project_folder'
    body = _message_text(device, item)
    shared_body = _shared_message_text(device, item)
    preview = {**body, **{field: locator for field in ('entry_id', 'store_id')
                          if (locator := mapi_id(item.get(field)))}}
    sender = str(item.get('sender') or '').strip().casefold()
    review_id = hashlib.sha256(('prism:sent:' + mid).encode()).hexdigest()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        paired = conn.execute(select(devices.c.id, devices.c.owner).where(
            devices.c.id == device['id'], devices.c.active.is_(True))).mappings().first()
        if not paired:
            return
        linked = conn.scalar(select(sent_links.c.invitation_id).where(sent_links.c.message_id == mid))
        if linked and (body or shared_body):
            confirmed = next((row for row in _work(conn, device.get('scope_owner') if shared_body else None,
                                                  limit=None) if row['id'] == linked), None)
            if confirmed and confirmed['recipient_email'].casefold() in recipients and confirmed['sent_at']:
                _store_invitation_email(engine, conn, confirmed, paired, item, at, subject, body or shared_body)
        tagged = item.get('invitation_id')
        if tagged and conn.scalar(select(responses.deleted_threads.c.id).where(
                responses.deleted_threads.c.id == tagged)):
            return
        if project_copy and tagged and not conn.scalar(select(responses.invitations.c.id).where(
                responses.invitations.c.id == tagged)):
            # A copied message can carry a marker from another PRISM instance.
            # A marker known to this database still takes precedence.
            tagged = ''
        owner = device.get('scope_owner') if project_copy else paired['owner']
        matches = [row for row in _work(conn, owner, limit=None)
            if row['recipient_email'].casefold() in recipients
            and not row['is_legacy']
            and (not project_copy or _project_sender_matches(row, sender, item.get('sender_is_account')))
            and (row['id'] == tagged if tagged else row['subject'].strip().casefold() == subject.casefold())
            and _date(row['created_at']) - timedelta(minutes=5) <= at <= _date(row['created_at']) + timedelta(days=30)]
        if not tagged:
            matches = [row for row in matches if at >= _date(row['created_at']) and
                abs((at - _date(row['sent_at'] or row['created_at'])).total_seconds()) <= 86400]
        if not matches:
            return
        if project_copy:
            # Older helpers saw project copies in Inbox and could queue them
            # as replies. A verified outgoing copy supersedes that suggestion.
            conn.execute(update(inbox).where(inbox.c.id == hashlib.sha256(mid.encode()).hexdigest(),
                inbox.c.device_id == paired['id'], inbox.c.state.in_(['review', 'pending']),
                inbox.c.reason.in_([REVIEW_MATCH_REASON, SENT_MATCH_REASON]))
                .values(state='sent_copy', reason='Outgoing invitation filed in the Outlook project folder'))
        if not graph and not tagged:
            review_state = conn.scalar(select(inbox.c.state).where(inbox.c.id == review_id))
            if review_state == 'sent_ignored':
                return
            if project_copy and not linked and len(matches) > 1 and not any(row['sent_at'] for row in matches):
                people = {(row['contact_id'], row['contact_type'], row['recipient_email'].casefold(),
                           row['created_by'].casefold()) for row in matches}
                if len(people) == 1:
                    matches = [_record_project_message_identity(conn, matches, mid, at, subject)]
            if len(matches) > 1:
                choices = [row['id'] for row in matches if not linked or linked == row['id']]
                if choices and not review_state:
                    if linked and conn.scalar(select(messages.c.id).where(messages.c.invitation_id == linked,
                            messages.c.status == 'Sent').limit(1)):
                        return
                    conn.execute(insert(inbox).values(id=review_id, device_id=paired['id'], invitation_id='',
                        suggestions=json.dumps(choices), created_at=responses._now().isoformat(), state='sent_review',
                        payload=json.dumps({'message_id': mid, 'recipients': sorted(recipients), 'subject': subject,
                                            'sent_at': at.isoformat(), 'project_copy': project_copy,
                                            'sender': sender, 'sender_is_account': item.get('sender_is_account') is True,
                                            'scope_owner': owner, **preview}),
                        reason='Confirm which PRISM invitation was sent from Outlook.'))
                elif review_state == 'sent_review' and preview:
                    saved = conn.scalar(select(inbox.c.payload).where(inbox.c.id == review_id,
                        inbox.c.device_id == paired['id'], inbox.c.state == 'sent_review'))
                    if saved:
                        payload = json.loads(saved)
                        additions = {field: value for field, value in preview.items() if field not in payload}
                        if additions:
                            conn.execute(update(inbox).where(inbox.c.id == review_id, inbox.c.state == 'sent_review')
                                         .values(payload=json.dumps({**payload, **additions})))
                return
        if len(matches) != 1:
            return
        row = matches[0]
        if linked:
            if graph or linked != row['id'] or conn.scalar(select(messages.c.id).where(
                    messages.c.invitation_id == row['id'], messages.c.status == 'Sent').limit(1)):
                return
        else:
            conn.execute(insert(sent_links).values(message_id=mid, invitation_id=row['id'],
                sent_at=at.isoformat(), device_id=paired['id']))
        if graph:
            conn.execute(update(responses.invitations).where(responses.invitations.c.id == row['id'],
                responses.invitations.c.sent_at == '').values(sent_at=at.isoformat()))
        else:
            _record_classic_send(conn, row, paired, at, subject)
            _store_invitation_email(engine, conn, row, paired, item, at, subject, body or shared_body)
            conn.execute(update(inbox).where(inbox.c.id == review_id, inbox.c.state == 'sent_review')
                         .values(state='sent_recorded', invitation_id=row['id']))


def _project_sender_matches(invitation, sender, sender_is_account):
    creator = invitation['created_by'].strip().casefold()
    return bool(sender and (sender == creator or creator == 'local' and sender_is_account is True))


def review_sent(engine, identifier, invitation_id):
    from prism.access import actor
    from prism.collaboration import lock, log

    owner = actor()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        item = conn.execute(select(inbox).join(devices, devices.c.id == inbox.c.device_id)
            .where(inbox.c.id == identifier, inbox.c.state == 'sent_review', devices.c.owner == owner)).mappings().first()
        if not item:
            raise ValueError('This sent invitation has already been reviewed or is unavailable.')
        if invitation_id is None:
            conn.execute(update(inbox).where(inbox.c.id == identifier).values(state='sent_ignored'))
            log(conn, owner, 'Outlook sent match ignored', {'id': identifier})
            return
        if invitation_id not in json.loads(item['suggestions']):
            raise ValueError('Select a candidate invitation from the match list.')
        payload = json.loads(item['payload'])
        if item['reason'] == OUTGOING_REVIEW_REASON:
            work = {row['id']: row for row in _work(conn, limit=None)}
            suggestions, _, reason = _match_reply(conn, work, payload)
            if invitation_id not in suggestions or reason not in (OUTGOING_REVIEW_REASON, PROJECT_OUTGOING_REASON):
                raise ValueError('The outgoing Outlook thread no longer matches this invitation.')
            row = work[invitation_id]
            responses.record(engine, invitation_id, reply_status='Sent', action=responses.SENT_ACTION,
                notes='Email sent from ' + payload['sender'] + '\nTo: ' + ', '.join(payload['project_recipients']) +
                      '\nSubject: ' + payload['subject'] + '\nMailbox: ' + payload['mailbox'],
                received_at=_date(payload['project_sent_at']), expected_revision=row['revision'],
                request_id=str(uuid.uuid5(uuid.NAMESPACE_URL, 'prism-outlook:' + identifier)),
                helper_source=True, _connection=conn)
            conn.execute(update(inbox).where(inbox.c.id == identifier).values(state='recorded', invitation_id=invitation_id,
                reason=PROJECT_OUTGOING_REASON))
            return
        project_copy = payload.get('project_copy') is True
        scope = payload.get('scope_owner') if project_copy else owner
        row = next((row for row in _work(conn, scope, limit=None if project_copy else 1000)
                    if row['id'] == invitation_id), None)
        if not row or row['recipient_email'].casefold() not in payload['recipients']:
            raise ValueError('The invitation or recipient changed. Start a new sync or use manual confirmation.')
        if project_copy and not _project_sender_matches(row, payload.get('sender', ''), payload.get('sender_is_account')):
            raise ValueError('The project folder sender could not be verified for this invitation.')
        mid, at = payload['message_id'], _date(payload['sent_at'])
        linked = conn.scalar(select(sent_links.c.invitation_id).where(sent_links.c.message_id == mid))
        if linked and linked != invitation_id:
            raise ValueError('This Outlook message is already linked to another invitation.')
        if not linked:
            conn.execute(insert(sent_links).values(message_id=mid, invitation_id=invitation_id,
                sent_at=at.isoformat(), device_id=item['device_id']))
        paired = {'id': item['device_id'], 'owner': owner}
        _record_classic_send(conn, row, paired, at, payload['subject'])
        _store_invitation_email(engine, conn, row, paired, payload, at, payload['subject'], _message_text(paired, payload))
        conn.execute(update(inbox).where(inbox.c.id == identifier).values(state='sent_recorded', invitation_id=invitation_id))


REVIEW_MATCH_REASON = 'Confirm the invitation or sender before recording this reply'
THREAD_MATCH_REASON = 'Exact original-message reference'
SENT_MATCH_REASON = 'Unique sent invitation matching sender, subject and time'
PROJECT_OUTGOING_REASON = 'Outgoing correspondence linked to the original Outlook invitation'
QUOTED_REPLY_REASON = 'Candidate reply recovered from a verified Outlook follow-up'
ORGANISER_MAIL_REASON = 'Message sent by the invitation organiser'
OUTGOING_REVIEW_REASON = 'The organiser sent this follow-up to a different address'
ALTERNATE_MATCH_REASON = 'Exact thread and previously verified candidate address'
DECISION_MATCH_REASONS = (THREAD_MATCH_REASON, SENT_MATCH_REASON)
FOLDER_MATCH_REASONS = (*DECISION_MATCH_REASONS, ALTERNATE_MATCH_REASON)


def _from_invitation_organiser(invitation, mail):
    return not mail.get('delivery_failure') and _project_sender_matches(
        invitation, mail['sender'], mail.get('sender_is_account'))


def _verified_alternate(conn, invitation, address):
    """Require an earlier, automatically verified human reply from this candidate."""
    from outreach.database import contacts

    if not address or conn.scalar(select(contacts.c.id).where(contacts.c.active.is_(True),
            contacts.c.contact_id != invitation['contact_id'], func.lower(contacts.c.email) == address).limit(1)):
        return False
    history = responses.invitations
    saved = conn.scalars(select(inbox.c.payload).join(history, inbox.c.invitation_id == history.c.id).where(
        history.c.contact_id == invitation['contact_id'], history.c.contact_type == invitation['contact_type'],
        history.c.id != invitation['id'], func.lower(history.c.recipient_email) == address,
        history.c.sent_at != '', history.c.sent_at < invitation['sent_at'], inbox.c.state == 'recorded',
        inbox.c.reason.in_((THREAD_MATCH_REASON, SENT_MATCH_REASON))))
    return any(mail.get('sender') == address and mail.get('received_at', '') < invitation['sent_at']
               and not mail.get('automatic') and not mail.get('delivery_failure')
               for mail in map(json.loads, saved))


def _match_reply(conn, work, mail, *, allow_sent_match=False):
    """Prefer a known thread, then a unique earlier sent invitation."""
    sender = mail['sender']
    parent = _message_id(mail.get('in_reply_to'))
    refs = [_message_id(value) for value in (mail.get('references') or []) if value]

    def linked(ids):
        if not ids:
            return set()
        direct = set(conn.scalars(select(sent_links.c.invitation_id).where(sent_links.c.message_id.in_(ids))))
        keys = [hashlib.sha256(value.encode()).hexdigest() for value in ids]
        verified = or_(inbox.c.state.in_(('recorded', 'deleted')), and_(inbox.c.state == 'pending',
            inbox.c.reason.in_([THREAD_MATCH_REASON, ALTERNATE_MATCH_REASON, PROJECT_OUTGOING_REASON])))
        return direct | set(conn.scalars(select(inbox.c.invitation_id).where(
            inbox.c.id.in_(keys), verified, inbox.c.invitation_id != '')))

    # Look up all known references before limiting matches to the available
    # invitations. An older or out-of-scope thread must not be reassigned
    # to a different invitation just because its subject happens to match.
    known = linked([parent]) if parent else set()
    if not known:
        known = linked([value for value in refs if value])
    matched = known & work.keys()
    same_subject = {row['id'] for row in work.values()
                    if not row['is_legacy'] and row['recipient_email'].casefold() == sender
                    and _subject(row['subject']) == _subject(mail['subject'])}
    # An exact address and earlier invitation can be offered for review when the
    # subject changed. Only verified threads or same-subject matches can auto-link.
    changed_subject = set()
    if not known and not same_subject and not mail.get('automatic') and not mail.get('delivery_failure'):
        changed_subject = {row['id'] for row in work.values()
                           if not row['is_legacy'] and row['recipient_email'].casefold() == sender and row['sent_at']
                           and _date(row['sent_at']) < _date(mail['received_at'])}
    candidates = matched if known else same_subject or changed_subject
    suggestions = {identifier for identifier in candidates if not _from_invitation_organiser(work[identifier], mail)}
    if not _message_id(mail['message_id']):
        return suggestions, '', ORGANISER_MAIL_REASON if candidates and not suggestions else REVIEW_MATCH_REASON

    if len(known) == 1 and matched:
        target = next(iter(matched))
        original = work[target]
        recipient = original['recipient_email'].casefold()
        if _from_invitation_organiser(original, mail):
            recipients = mail.get('project_recipients', [])
            if (recipients and original['sent_at'] and mail.get('project_sent_at')
                    and _date(original['sent_at']) < _date(mail['project_sent_at'])):
                if recipient in recipients or (len(recipients) == 1 and _verified_alternate(conn, original, recipients[0])):
                    return {target}, target, PROJECT_OUTGOING_REASON
                return {target}, '', OUTGOING_REVIEW_REASON
        elif sender == recipient or mail.get('delivery_failure'):
            return suggestions, target, THREAD_MATCH_REASON
        elif (original['sent_at'] and _date(original['sent_at']) < _date(mail['received_at'])
                and _verified_alternate(conn, original, sender)):
            return suggestions, target, ALTERNATE_MATCH_REASON

    if candidates and not suggestions:
        return suggestions, '', ORGANISER_MAIL_REASON

    if allow_sent_match and not known and not mail.get('delivery_failure') and _subject(mail['subject']):
        received = _date(mail['received_at'])
        sent = {identifier for identifier in suggestions & same_subject if work[identifier]['sent_at']
                and _date(work[identifier]['sent_at']) < received}
        if len(sent) == 1:
            return suggestions, next(iter(sent)), SENT_MATCH_REASON

    return suggestions, '', REVIEW_MATCH_REASON


def _receive(engine, device, item):
    sender = str(item.get('sender', '')).strip().casefold()
    subject = str(item.get('subject', ''))[:998]
    at = _date(item['received_at']).isoformat()
    mid = _message_id(item.get('message_id')) or str(item.get('entry_key', ''))[:300]
    if not mid:
        return
    key = hashlib.sha256(mid.encode()).hexdigest()
    parent = _message_id(item.get('in_reply_to'))
    refs = [_message_id(x) for x in item.get('references', [])[:100]]
    with engine.begin() as conn:
        from prism.collaboration import lock
        lock(conn, 'outreach')
        if not conn.scalar(select(devices.c.active).where(devices.c.id == device['id'])):
            return
        existing = conn.execute(select(inbox.c.state, inbox.c.device_id, inbox.c.reason, inbox.c.payload, inbox.c.invitation_id)
            .where(inbox.c.id == key)).mappings().first()
        body = _message_text(device, item)
        shared_body = _shared_message_text(device, item)
        offset = item.get('project_utc_offset_minutes')
        quote_timezone = ({'project_utc_offset_minutes': offset}
                          if type(offset) is int and -840 <= offset <= 840 else {})
        decision = item.get('reply_decision')
        folder_outcome = item.get('folder_outcome')
        if (device.get('transport') == 'graph' or folder_outcome not in responses.OUTLOOK_DECISIONS
                or item.get('automatic') or item.get('delivery_failure') or item.get('project_sent_at')):
            folder_outcome = None
        screened = bool(device.get('scope_owner') and device.get('transport') != 'graph'
                        and isinstance(decision, str) and decision in ('', *responses.OUTLOOK_DECISIONS)
                        and not (item.get('automatic') or item.get('delivery_failure')))
        if existing and existing['state'] == 'recorded':
            same_device = existing['device_id'] == device['id']
            if not same_device:
                previous_owner = conn.scalar(select(devices.c.owner).where(devices.c.id == existing['device_id']))
                if not shared_body or previous_owner != device.get('scope_owner'):
                    return
            original = json.loads(existing['payload'])
            if same_device and existing['reason'] == QUOTED_REPLY_REASON:
                if (sender == original['sender'] and not item.get('automatic') and not item.get('delivery_failure')
                        and (_local_message_text(device) or (shared_body and original.get('shared_text')
                             and _work(conn, device['scope_owner'], invitation_id=existing['invitation_id'])))):
                    _verify_recovered_reply(conn, key, original, at, body or shared_body, item)
                return
            elif body and 'message_text' not in original:
                original.update(body)
                conn.execute(update(inbox).where(inbox.c.id == key).values(payload=json.dumps(original)))
            if (shared_body and not original.get('shared_text') and existing['reason'] != QUOTED_REPLY_REASON
                    and original.get('sender') == sender and original.get('received_at') == at
                    and any(row['id'] == existing['invitation_id']
                            for row in _work(conn, device['scope_owner'], limit=None))):
                from prism.outlook_messages import mapi_id
                original.update(shared_body)
                entry_id, store_id = mapi_id(item.get('entry_id')), mapi_id(item.get('store_id'))
                if entry_id and store_id:
                    original.update(entry_id=entry_id, store_id=store_id)
                if existing['reason'] == PROJECT_OUTGOING_REASON:
                    original.update(quote_timezone)
                conn.execute(update(inbox).where(inbox.c.id == key)
                             .values(payload=json.dumps(original), device_id=device['id']))
            if (same_device and folder_outcome and folder_outcome != original.get('folder_outcome')
                    and existing['reason'] in FOLDER_MATCH_REASONS and original.get('sender') == sender
                    and original.get('received_at') == at
                    and not (original.get('automatic') or original.get('delivery_failure'))):
                invitation = next(iter(_work(conn, device.get('scope_owner'),
                                             invitation_id=existing['invitation_id'])), None)
                if (invitation and (invitation['recipient_email'].casefold() == sender
                        or (existing['reason'] == ALTERNATE_MATCH_REASON and _verified_alternate(conn, invitation, sender)))):
                    responses.classify_synced_reply(conn, existing['invitation_id'],
                        str(uuid.uuid5(uuid.NAMESPACE_URL, 'prism-outlook:' + key)), device['owner'], folder_outcome,
                        from_folder=True)
                    original['folder_outcome'] = folder_outcome
                    original.pop('decision_evidence', None)
                    conn.execute(update(inbox).where(inbox.c.id == key).values(payload=json.dumps(original)))
            elif (same_device and screened and existing['reason'] in DECISION_MATCH_REASONS
                    and 'folder_outcome' not in original and 'reply_decision' not in original
                    and original.get('sender') == sender and original.get('received_at') == at
                    and not (original.get('automatic') or original.get('delivery_failure'))):
                invitation = conn.execute(select(responses.invitations.c.recipient_email,
                    responses.invitations.c.created_by).where(
                    responses.invitations.c.id == existing['invitation_id'])).mappings().first()
                if invitation and invitation['created_by'] == device['scope_owner'] and invitation['recipient_email'].casefold() == sender:
                    if decision:
                        responses.classify_synced_reply(conn, existing['invitation_id'],
                            str(uuid.uuid5(uuid.NAMESPACE_URL, 'prism-outlook:' + key)), device['scope_owner'], decision)
                    original['reply_decision'] = decision
                    conn.execute(update(inbox).where(inbox.c.id == key).values(payload=json.dumps(original)))
            return
        payload = {'message_id': mid, 'sender': sender, 'subject': subject, 'received_at': at,
            'automatic': item.get('automatic') is True, 'delivery_failure': item.get('delivery_failure') is True,
            'mailbox': str(item.get('mailbox', ''))[:200], 'in_reply_to': parent, 'references': refs,
            'graph': device.get('transport') == 'graph'}
        if not payload['graph'] and item.get('source') in {'project_folder', 'sent_folder'} and item.get('project_sent_at'):
            payload.update(project_recipients=[addr.strip().casefold() for addr in item.get('project_recipients', [])
                if isinstance(addr, str)], project_sent_at=_date(item['project_sent_at']).isoformat(),
                sender_is_account=item.get('sender_is_account') is True)
            payload.update(quote_timezone)
        if existing:
            if existing['state'] not in ('review', 'pending') or existing['device_id'] != device['id']:
                return
            original = json.loads(existing['payload'])
            if (existing['state'] != 'review' or existing['reason'] != REVIEW_MATCH_REASON
                    or not payload.get('project_recipients') or original.get('project_recipients')):
                if (folder_outcome and folder_outcome != original.get('folder_outcome')
                        and original['sender'] == sender and original['received_at'] == at
                        and not (original.get('project_sent_at') or original.get('automatic') or original.get('delivery_failure'))):
                    original['folder_outcome'] = folder_outcome
                    conn.execute(update(inbox).where(inbox.c.id == key).values(payload=json.dumps(original)))
                return
        work = {r['id']: r for r in _work(conn, device.get('scope_owner'), limit=None)}
        suggestions, target, reason = _match_reply(conn, work, payload)
        if not suggestions:
            return  # Unrelated mailbox messages are not retained.
        if body:
            payload.update(body)
        if shared_body and (target or _match_reply(conn, work, payload, allow_sent_match=True)[1]):
            payload.update(shared_body)
        if screened:
            payload['reply_decision'] = decision
        if folder_outcome and reason not in (PROJECT_OUTGOING_REASON, OUTGOING_REVIEW_REASON):
            payload['folder_outcome'] = folder_outcome
        if payload['graph']:
            from prism.outlook_messages import outlook_web_link
            payload['web_link'] = outlook_web_link(item.get('web_link'))
        else:
            from prism.outlook_messages import mapi_id
            payload.update(entry_id=mapi_id(item.get('entry_id')), store_id=mapi_id(item.get('store_id')))
        state = 'sent_review' if reason == OUTGOING_REVIEW_REASON else 'pending' if target else 'review'
        values = dict(payload=json.dumps(payload), suggestions=json.dumps(sorted(suggestions)),
                      invitation_id=target, state=state, reason=reason)
        if existing:
            conn.execute(update(inbox).where(inbox.c.id == key).values(**values))
        else:
            conn.execute(insert(inbox).values(id=key, device_id=device['id'],
                created_at=responses._now().isoformat(), **values))


def _verify_recovered_reply(conn, identifier, payload, received_at, text, item):
    """Replace a quoted timestamp when the Outlook copy of that exact reply arrives."""
    from prism.outlook_messages import mapi_id

    event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'prism-outlook:' + identifier))
    event = conn.execute(select(responses.events).where(responses.events.c.id == event_id,
        responses.events.c.action == responses.OUTLOOK_QUOTE_ACTION)).mappings().first()
    if not event:
        return
    action = responses.OUTLOOK_DECISION_ACTION if event['outcome'] in responses.OUTLOOK_DECISIONS else 'reply'
    notes = event['notes'].removesuffix('\nDate taken from the quoted Outlook Sent header.')
    follow_up = event['follow_up']
    if text and not text['text_truncated']:
        decision = infer_decision(text['message_text'])
        if event['outcome'] and (not decision or decision.outcome != event['outcome']):
            notes += '\nReview the original reply. Its wording differs from the quoted decision.'
            follow_up = True
        if decision and decision.outcome == event['outcome']:
            payload['decision_evidence'] = decision.evidence
    conn.execute(update(responses.events).where(responses.events.c.id == event_id)
        .values(received_at=received_at, action=action, notes=notes, follow_up=follow_up))
    conn.execute(update(responses.events).where(responses.events.c.invitation_id == event['invitation_id'],
        responses.events.c.action.in_(('decision', 'follow_up')),
        responses.events.c.received_at == event['received_at']).values(received_at=received_at))
    conn.execute(update(responses.invitations).where(responses.invitations.c.id == event['invitation_id'])
        .values(revision=responses.invitations.c.revision + 1))
    payload.update(text, received_at=received_at, entry_id=mapi_id(item.get('entry_id')),
                   store_id=mapi_id(item.get('store_id')))
    conn.execute(update(inbox).where(inbox.c.id == identifier)
        .values(reason=THREAD_MATCH_REASON, payload=json.dumps(payload)))


def apply_reply(engine, identifier, *, invitation_id=None, manual=False):
    from prism.access import actor, _principal, Principal
    from prism.collaboration import lock

    with engine.begin() as conn:
        lock(conn, 'outreach')
        row = conn.execute(select(inbox).where(inbox.c.id == identifier)).mappings().one()
        device = conn.execute(select(devices).where(devices.c.id == row['device_id'])).mappings().one()
        if row['state'] not in ('pending', 'review'):
            if manual:
                raise ValueError('This reply is no longer awaiting a match.')
            return
        if manual and row['state'] != 'review':
            raise ValueError('This reply is already being matched by Outlook sync.')
        if not device['active'] and not manual:
            return
        target = invitation_id or row['invitation_id']
        if target not in json.loads(row['suggestions']):
            raise ValueError('Choose one of the candidate invitations.')
        invitation = conn.execute(select(responses.invitations).where(responses.invitations.c.id == target)).mappings().one()
        prior = responses._last_event(conn, target)
        payload = json.loads(row['payload'])
        outgoing = row['reason'] == PROJECT_OUTGOING_REASON
        if not outgoing and _from_invitation_organiser(invitation, payload):
            raise ValueError('This message was sent by the invitation organiser. It cannot be recorded as a candidate reply.')
        status = ('Sent' if outgoing else 'Delivery failed' if payload['delivery_failure']
                  else 'Automatic reply' if payload['automatic'] else 'Replied')
        if not outgoing and status != 'Replied' and prior and prior['reply_status'] == 'Replied':
            conn.execute(update(inbox).where(inbox.c.id == identifier).values(state='recorded', invitation_id=target,
                reason='Automatic message retained without replacing the existing human reply'))
            return
        graph = payload.get('graph') is True
        quoted = row['reason'] == QUOTED_REPLY_REASON
        shared_quote = quoted and payload.get('shared_text') is True
        if shared_quote and not _work(conn, device['owner'], invitation_id=target):
            return
        decision = None
        verified_sender = payload['sender'] == invitation['recipient_email'].casefold() or (
            row['reason'] == ALTERNATE_MATCH_REASON and _verified_alternate(conn, invitation, payload['sender']))
        folder_outcome = payload.get('folder_outcome')
        use_folder = (status == 'Replied' and not graph and not quoted and verified_sender and device['active']
                      and folder_outcome in responses.OUTLOOK_DECISIONS
                      and (manual or row['reason'] in FOLDER_MATCH_REASONS))
        if (status == 'Replied' and not use_folder and not manual and not graph
                and (shared_quote or _local_message_text(device))
                and not payload.get('text_truncated') and verified_sender):
            decision = infer_decision(payload.get('message_text', ''))
        outcome = (prior['outcome'] if prior and status == 'Replied' and not quoted
                   and prior['action'] not in (responses.OUTLOOK_DECISION_ACTION, responses.OUTLOOK_QUOTE_ACTION) else '')
        action = responses.SENT_ACTION if outgoing else 'reply'
        reported_decision = payload.get('reply_decision')
        if use_folder:
            outcome, action = folder_outcome, responses.OUTLOOK_DECISION_ACTION
        elif decision:
            outcome, action = decision.outcome, responses.OUTLOOK_DECISION_ACTION
        elif (status == 'Replied' and not manual and not graph and row['reason'] in DECISION_MATCH_REASONS
              and payload['sender'] == invitation['recipient_email'].casefold() and reported_decision in responses.OUTLOOK_DECISIONS):
            outcome, action = reported_decision, responses.OUTLOOK_DECISION_ACTION
        if quoted:
            action = responses.OUTLOOK_QUOTE_ACTION

        context = _principal.set(Principal(actor() if manual else device['owner']))
        try:
            responses.record(engine, target, reply_status=status,
                outcome=outcome,
                notes=('Email sent from ' if outgoing else 'Reply from ') + payload['sender'] +
                      '\nSubject: ' + payload['subject'] + '\nMailbox: ' + payload['mailbox'] +
                      ('\nDate taken from the quoted Outlook Sent header.' if quoted else ''),
                follow_up=not outgoing and status != 'Automatic reply',
                received_at=_date(payload['project_sent_at'] if outgoing else payload['received_at']),
                request_id=str(uuid.uuid5(uuid.NAMESPACE_URL, 'prism-outlook:' + identifier)),
                expected_revision=invitation['revision'], helper_source=not graph, graph_source=graph,
                connected_device=None if manual and not use_folder else device['id'], action=action,
                from_folder=use_folder, _connection=conn)
        finally:
            _principal.reset(context)
        values = dict(state='recorded', invitation_id=target)
        if decision:
            # The evidence follows the same access rules as the saved email text.
            payload['decision_evidence'] = decision.evidence
            values['payload'] = json.dumps(payload)
        conn.execute(update(inbox).where(inbox.c.id == identifier).values(**values))


def ignore_reply(engine, identifier):
    from prism.access import actor
    from prism.collaboration import lock, log

    owner = actor()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        if not conn.execute(update(inbox).where(inbox.c.id == identifier, inbox.c.state == 'review')
                .values(state='ignored')).rowcount:
            raise ValueError('This reply is no longer awaiting a match.')
        log(conn, owner, 'Outlook reply ignored', {'id': identifier})


def record_scan_start(engine, owner, workspace, pending):
    device_id, request = pending['device'], pending['request']
    audit = collaboration.audit
    with engine.begin() as conn:
        collaboration.lock(conn, 'outreach')
        if conn.scalar(select(audit.c.id).where(audit.c.id == request)):
            return
        collaboration.log(conn, owner, SYNC_ACTIVITY, {
            'workspace': workspace, 'origin': 'Track replies', 'device_id': device_id,
            'deadline': pending['deadline'].isoformat(),
        }, entry_id=request, at=pending['started'])
        # The Windows helper can finish before the browser reports that it opened the scan.
        report = conn.execute(select(scan_reports).where(scan_reports.c.device_id == device_id,
            scan_reports.c.request_id == request, scan_reports.c.complete.is_(True))).mappings().first()
        if report:
            _finish_scan_activity(conn, owner, device_id, request, report)


def record_scan_interruption(engine, owner, pending, state, warning, baseline):
    with engine.begin() as conn:
        collaboration.lock(conn, 'outreach')
        _finish_scan_activity(conn, owner, pending['device'], pending['request'], {
            'state': state, 'detail': warning, 'baseline': baseline, 'complete': False,
        })


def _finish_scan_activity(conn, owner, device_id, request, report):
    audit = collaboration.audit
    match = (audit.c.id == request, audit.c.actor == owner, audit.c.event == SYNC_ACTIVITY)
    payload = json.loads(conn.scalar(select(audit.c.detail).where(*match)) or '{}')
    if payload.get('device_id') != device_id or (payload.get('state') and not report['complete']):
        return
    state = report['state']
    counts, _ = scan_changes(conn, owner, device_id, report['baseline'])
    payload.update(state=state, counts=counts, warning=report['detail'] if state != 'complete' else '')
    conn.execute(update(audit).where(*match).values(detail=json.dumps(payload, ensure_ascii=False)))


def record_helper_version(conn, device_id, value):
    """Record the version reported by a signed Windows helper, with the outreach lock held."""
    from outreach.desktop_helper import helper_version_parts

    if value is not None and helper_version_parts(value) is None:
        return
    version = value or ''  # Helpers before version telemetry omit the field.
    match = helper_versions.c.device_id == device_id
    previous = conn.scalar(select(helper_versions.c.version).where(match))
    if previous is None:
        conn.execute(insert(helper_versions).values(device_id=device_id, version=version))
    elif version != previous:
        conn.execute(update(helper_versions).where(match).values(version=version))


def forget_helper_version(engine, device_id):
    """After an update the recorded version is stale; the helper reports its own on next contact."""
    from prism.access import actor

    with engine.begin() as conn:
        collaboration.lock(conn, 'outreach')
        if conn.scalar(select(devices.c.id).where(devices.c.id == device_id, devices.c.owner == actor())):
            conn.execute(delete(helper_versions).where(helper_versions.c.device_id == device_id))


def receive_report(engine, device, report):
    with engine.connect() as conn:
        owner = conn.scalar(select(devices.c.owner).where(devices.c.id == device['id'], devices.c.active.is_(True)))
        if owner is None:
            return
    if report.get('version') != 1 or report.get('device_id') != device['id']:
        raise ValueError('Invalid helper connection.')
    request = report.get('scan_request')
    if request is not None and (not isinstance(request, str) or not re.fullmatch(r'[0-9a-f]{32}', request)):
        raise ValueError('Invalid Outlook scan request.')
    if _local_message_text(device):
        with engine.begin() as conn:
            collaboration.lock(conn, 'outreach')
            if conn.scalar(select(devices.c.active).where(devices.c.id == device['id'])):
                record_helper_version(conn, device['id'], report.get('helper_version'))
    if 'folder_request' in report:
        from prism.outlook_folders import receive_catalog
        receive_catalog(engine, device['id'], report['folder_request'], report.get('items'))
        return
    items = report.get('items', [])
    if not isinstance(items, list) or len(items) > 1000 or any(not isinstance(item, dict) for item in items):
        raise ValueError('Invalid helper batch.')
    if report.get('ready') is True:
        if items or report.get('complete') is False:
            raise ValueError('Invalid helper readiness report.')
        with engine.begin() as conn:
            conn.execute(update(devices).where(devices.c.id == device['id'], devices.c.active.is_(True),
                devices.c.last_seen == '', devices.c.status != 'Importing Outlook messages').values(status=HELPER_READY_STATUS))
        return
    if request:
        match = (scan_reports.c.device_id == device['id'], scan_reports.c.request_id == request)
        with engine.connect() as conn:
            existing_scan = conn.execute(select(scan_reports.c.complete, scan_reports.c.baseline).where(*match)).first()
        if existing_scan and existing_scan.complete:
            return
        baseline = ''
        if report.get('scan_state') == 'scanning' and existing_scan:
            return
        if not (existing_scan and existing_scan.baseline) and report.get('scan_state') != 'scanning':
            baseline = json.dumps({kind: sorted(ids) for kind, ids in sync_snapshot(engine, owner, device['id']).items()})
    for item in items:
        if item.get('kind') == 'sent':
            _register_sent(engine, device, item)
    for item in items:
        if item.get('kind') == 'reply':
            _receive(engine, device, item)
    complete = report.get('complete') is not False
    if request and complete:
        process_pending(engine, device['id'], scope_owner=device.get('scope_owner'),
                        recover_quotes=device.get('transport') != 'graph')
    values = {'last_seen': responses._now().isoformat(), 'status': str(report.get('status', 'Connected'))[:500]} if complete else {
        'status': 'Importing Outlook messages'}
    with engine.begin() as conn:
        if request:
            collaboration.lock(conn, 'outreach')
        conn.execute(update(devices).where(devices.c.id == device['id'], devices.c.active.is_(True)).values(**values))
        if request:
            now = responses._now()
            state = report.get('scan_state')
            if state not in ('scanning', 'complete', 'partial', 'failed', 'cancelled'):
                state = 'complete'
            match = (scan_reports.c.device_id == device['id'], scan_reports.c.request_id == request)
            conn.execute(delete(scan_reports).where(scan_reports.c.updated_at < (now - timedelta(days=1)).isoformat()))
            scan = {'updated_at': now.isoformat(), 'complete': complete, 'state': state,
                    'detail': str(report.get('status', ''))[:500]}
            if baseline:
                scan['baseline'] = baseline
            if not conn.execute(update(scan_reports).where(*match, scan_reports.c.complete.is_(False)).values(**scan)).rowcount:
                if not conn.scalar(select(scan_reports.c.request_id).where(*match)):
                    scan.setdefault('baseline', '')
                    conn.execute(insert(scan_reports).values(device_id=device['id'], request_id=request, **scan))
                else:
                    return
            if complete:
                if 'baseline' not in scan:
                    scan['baseline'] = conn.scalar(select(scan_reports.c.baseline).where(*match))
                _finish_scan_activity(conn, owner, device['id'], request, scan)


def sync_snapshot(engine, owner, device_id):
    """Track matching outcomes for one mailbox without reading message bodies."""
    with engine.connect() as conn:
        return _sync_snapshot(conn, owner, device_id)


def _sync_snapshot(conn, owner, device_id):
    if not conn.scalar(select(devices.c.id).where(devices.c.id == device_id, devices.c.owner == owner)):
        return {}
    invitations = set(conn.scalars(select(sent_links.c.invitation_id).where(sent_links.c.device_id == device_id)))
    rows = conn.execute(select(inbox.c.id, inbox.c.state, inbox.c.reason).where(inbox.c.device_id == device_id,
        inbox.c.state.in_(('recorded', 'review', 'sent_review')))).all()
    event_ids = [str(uuid.uuid5(uuid.NAMESPACE_URL, 'prism-outlook:' + row.id))
                 for row in rows if row.state == 'recorded']
    events = responses.events
    decisions = conn.execute(select(events.c.id, events.c.outcome, events.c.follow_up).where(
        events.c.id.in_(event_ids), events.c.outcome.in_(responses.OUTLOOK_DECISIONS),
        events.c.action.in_((responses.OUTLOOK_DECISION_ACTION, responses.OUTLOOK_QUOTE_ACTION)))).all()
    review_ids = [item.id for item in decisions if item.follow_up]
    invitation_table = responses.invitations
    from outreach.database import contacts
    # Track replies does not list an acceptance from a candidate who is already Accepted.
    agreed = select(contacts.c.id).where(contacts.c.contact_id == invitation_table.c.contact_id,
        contacts.c.contact_type == invitation_table.c.contact_type, contacts.c.status == 'Accepted',
        func.coalesce(contacts.c.suppression_status, '') != 'blocked',
        events.c.outcome == 'Accepted').correlate(invitation_table, events).exists()
    decision_review = set(conn.scalars(select(events.c.id).join(
        invitation_table, events.c.invitation_id == invitation_table.c.id)
        .where(events.c.id.in_(review_ids), events.c.id == responses.latest_event_id(), ~agreed,
               ~responses.follow_up_addressed(invitation_table.c.id)))) if review_ids else set()
    return {
        'invitations': invitations,
        'replies': {item.id for item in rows if item.state == 'recorded'
                    and item.reason not in ('Original Outlook invitation', PROJECT_OUTGOING_REASON)},
        'follow_ups': {item.id for item in rows if item.state == 'recorded' and item.reason == PROJECT_OUTGOING_REASON},
        'sent_review': {item.id for item in rows if item.state == 'sent_review'},
        'reply_review': {item.id for item in rows if item.state == 'review'},
        'accepted': {item.id for item in decisions if item.outcome == 'Accepted' and not item.follow_up},
        'declined': {item.id for item in decisions if item.outcome == 'Declined' and not item.follow_up},
        'decision_review': decision_review,
    }


def scan_changes(conn, owner, device_id, baseline):
    if not baseline:
        return {}, 0
    before = json.loads(baseline)
    after = _sync_snapshot(conn, owner, device_id)
    counts = {kind: len(ids.difference(before.get(kind, ()))) for kind, ids in after.items()}
    return counts, sum(len(after.get(kind, ())) for kind in ('sent_review', 'reply_review', 'decision_review'))


def _reconcile_reviews(engine, device_id, *, scope_owner=None):
    """Recheck unresolved matches after all available send records arrive."""
    from prism.collaboration import lock
    with engine.begin() as conn:
        lock(conn, 'outreach')
        if not conn.scalar(select(devices.c.active).where(devices.c.id == device_id)):
            return
        reviews = list(conn.execute(select(inbox).where(inbox.c.device_id == device_id,
            inbox.c.state == 'review', inbox.c.reason == REVIEW_MATCH_REASON)).mappings())
        if not reviews:
            return
        # The helper receives at most 1,000 invitation records. Uniqueness must
        # consider the whole eligible workspace, including earlier sent records.
        work = {row['id']: row for row in _work(conn, scope_owner, limit=None)}
        for review in reviews:
            mail = json.loads(review['payload'])
            suggestions, target, reason = _match_reply(conn, work, mail, allow_sent_match=True)
            if target:
                values = dict(state='pending', invitation_id=target, suggestions=json.dumps([target]), reason=reason)
            elif reason == OUTGOING_REVIEW_REASON:
                values = dict(state='sent_review', suggestions=json.dumps(sorted(suggestions)), reason=reason)
            elif reason == ORGANISER_MAIL_REASON:
                values = dict(state='sent_copy', invitation_id='', suggestions='[]', reason=reason)
            elif suggestions and sorted(suggestions) != json.loads(review['suggestions']):
                values = dict(suggestions=json.dumps(sorted(suggestions)))
            else:
                continue
            conn.execute(update(inbox).where(inbox.c.id == review['id'], inbox.c.state == 'review',
                inbox.c.reason == REVIEW_MATCH_REASON).values(**values))


def process_pending(engine, device_id, *, scope_owner=None, recover_quotes=True):
    _reconcile_reviews(engine, device_id, scope_owner=scope_owner)
    if recover_quotes and (scope_owner or _local_message_text({})):
        _queue_quoted_replies(engine, device_id, scope_owner=scope_owner)
    with engine.connect() as conn:
        pending = conn.execute(select(inbox.c.id, inbox.c.payload).where(
            inbox.c.device_id == device_id, inbox.c.state == 'pending')).mappings().all()
    # A scan can return several replies in reverse chronological order.
    # Apply the oldest first so the newest reply in the batch is shown last.
    for item in sorted(pending, key=lambda row: _date(json.loads(row['payload'])['received_at'])):
        identifier = item['id']
        try:
            apply_reply(engine, identifier)
        except ValueError:
            with engine.begin() as conn:
                conn.execute(update(inbox).where(inbox.c.id == identifier, inbox.c.state == 'pending')
                             .values(state='review', reason='Candidate or response changed; review before saving'))


def _queue_quoted_replies(engine, device_id, *, scope_owner=None):
    """Recover the exact parent of a verified outgoing message when Outlook only has its quote."""
    from prism.collaboration import lock

    invitations = responses.invitations
    with engine.begin() as conn:
        lock(conn, 'outreach')
        if not conn.scalar(select(devices.c.active).where(devices.c.id == device_id)):
            return
        sources = (device_id,)
        if scope_owner:
            from prism.helper_relay import pairings
            sources = tuple(conn.scalars(select(devices.c.id).join(pairings,
                pairings.c.device_id == devices.c.id).where(devices.c.owner == scope_owner)))
            if device_id not in sources:
                return
            permitted = {invitation['id'] for invitation in _work(conn, scope_owner, limit=None)}
        outgoing = conn.execute(select(inbox.c.payload, invitations.c.id, invitations.c.recipient_email,
            invitations.c.created_by, invitations.c.sent_at, invitations.c.subject).join(
                invitations, inbox.c.invitation_id == invitations.c.id).where(
                inbox.c.device_id.in_(sources), inbox.c.state.in_(('recorded', 'pending')),
                inbox.c.reason == PROJECT_OUTGOING_REASON)).mappings().all()
        for invitation in outgoing:
            mail = json.loads(invitation['payload'])
            if scope_owner and (invitation['id'] not in permitted or mail.get('shared_text') is not True):
                continue
            parent = _message_id(mail.get('in_reply_to'))
            if (not parent or not invitation['sent_at'] or mail.get('graph') or mail.get('text_truncated')
                    or mail.get('automatic') or mail.get('delivery_failure')
                    or not mail.get('message_text') or not _project_sender_matches(
                        invitation, mail['sender'], mail.get('sender_is_account'))):
                continue
            key = hashlib.sha256(parent.encode()).hexdigest()
            if (conn.scalar(select(inbox.c.id).where(inbox.c.id == key))
                    or conn.scalar(select(sent_links.c.message_id).where(sent_links.c.message_id == parent))):
                continue
            candidate = invitation['recipient_email'].casefold()
            # Older paired helpers did not send Outlook's offset. PRISM's project dates use SGT.
            offset = mail.get('project_utc_offset_minutes', 480 if scope_owner else None)
            quoted_timezone = timezone(timedelta(minutes=offset)) if offset is not None else None
            reply = quoted_reply(mail['message_text'], candidate, mail['sender'], quoted_timezone=quoted_timezone)
            if not reply:
                continue
            at, subject, body = reply
            if (_subject(subject) != _subject(invitation['subject']) or subject == invitation['subject']
                    or not _date(invitation['sent_at']) <= at <= _date(mail['project_sent_at'])):
                continue
            payload = dict(message_id=parent, sender=candidate, subject=subject, received_at=at.isoformat(),
                           automatic=False, delivery_failure=False, graph=False, message_text=body,
                           mailbox=mail['mailbox'], text_truncated=False)
            if scope_owner:
                decision = infer_decision(body)
                if not decision or decision.outcome != 'Accepted':
                    continue
                payload['shared_text'] = True
            conn.execute(insert(inbox).values(id=key, device_id=device_id, invitation_id=invitation['id'],
                created_at=responses._now().isoformat(), state='pending', reason=QUOTED_REPLY_REASON,
                payload=json.dumps(payload), suggestions=json.dumps([invitation['id']])))


class Service:
    def __init__(self, engine, root):
        self.engine, self.root = engine, root
        self.stop = threading.Event()
        self.mutex = threading.Lock()
        self.thread = threading.Thread(target=self.run, name='PRISM Outlook reply sync', daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.wait(15):
            try:
                self.tick()
            except Exception:
                # Keep reports for retry and expose a useful status without private content.
                try:
                    with self.engine.begin() as conn:
                        conn.execute(update(devices).where(devices.c.active.is_(True)).values(
                            status='Local reply sync could not finish. Sync replies again or reconnect the helper.'))
                except Exception:
                    pass

    def tick(self):
        with self.mutex:
            with self.engine.connect() as conn:
                paired = [dict(r) for r in conn.execute(select(devices).where(
                    devices.c.active.is_(True), devices.c.secret != '')).mappings()]
            for device in paired:
                secret = _cipher().decrypt(device['secret'].encode()).decode()
                folder = directory(self.engine, self.root) / device['id']
                outbox = folder / 'outbox'
                outbox.mkdir(parents=True, exist_ok=True)
                for file in sorted(outbox.glob('*.json'))[:30]:
                    if not re.fullmatch(r'[0-9a-f]{32}\.json', file.name) or file.is_symlink():
                        continue
                    try:
                        if file.stat().st_size > MAX_BYTES * 2:
                            raise ValueError('Oversized helper batch')
                        report = unpack(json.loads(file.read_text(encoding='utf-8')), secret)
                        receive_report(self.engine, device, report)
                    except (ValueError, KeyError, TypeError):
                        file.rename(file.with_suffix('.invalid'))
                    else:
                        file.unlink()
                process_pending(self.engine, device['id'])
                with self.engine.connect() as conn:
                    if not conn.scalar(select(devices.c.active).where(devices.c.id == device['id'])):
                        continue
                    payload = work_payload(conn, device['id'])
                _atomic(folder / 'work.json', pack(payload, secret))


def start(engine, *, root=None):
    _local()
    key = (str(engine.url), str(root))
    with _service_lock:
        if key not in _services or _services[key].stop.is_set():
            _services[key] = Service(engine, root)
        return _services[key]


def resume(engine):
    from prism.access import cloud_mode
    if cloud_mode():
        return
    with engine.connect() as conn:
        active = conn.scalar(select(func.count()).select_from(devices).where(devices.c.active.is_(True)))
    if active:
        start(engine)
