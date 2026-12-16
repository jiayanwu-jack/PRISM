"""Delegated, read-only Microsoft 365 reply tracking for online PRISM."""
from datetime import datetime, timedelta
import hashlib
import json
import os
import re
from urllib.parse import quote, urlsplit
import uuid

import requests
from sqlalchemy import Column, MetaData, String, Table, Text, delete, insert, select, update

from prism import outlook_tracking as tracking, responses
from prism.access import actor, auth_required, cloud_mode, require_admin
from prism.collaboration import lock, log
from prism.testing import is_test_instance

SCOPES = 'https://graph.microsoft.com/User.Read https://graph.microsoft.com/Mail.ReadBasic offline_access'
GRAPH = 'https://graph.microsoft.com/v1.0'
REGISTRATION_KEY = 'shared:microsoft_365_registration'
SYNC_INTERVAL = timedelta(minutes=5)
MANUAL_RETRY_INTERVAL = timedelta(seconds=30)
metadata = MetaData()
mailboxes = Table('prism_graph_mailboxes', metadata, Column('owner', String(320), primary_key=True),
    Column('device_id', String(36), nullable=False, unique=True), Column('address', String(320), nullable=False),
    Column('refresh_token', Text, nullable=False), Column('next_sync_at', String(40), nullable=False, default=''))


class ConnectionError(ValueError):
    pass


def _guid(value):
    if not isinstance(value, str):
        return None
    try:
        identifier = uuid.UUID(value.strip())
        return str(identifier) if identifier.int else None
    except ValueError:
        return None


def _config(conn):
    from sourcing.store import preferences
    raw = conn.scalar(select(preferences.c.payload).where(preferences.c.id == REGISTRATION_KEY))
    values = json.loads(raw) if raw is not None else [
        os.getenv('PRISM_GRAPH_CLIENT_ID', ''), os.getenv('PRISM_GRAPH_TENANT_ID', '')]
    if not isinstance(values, list) or len(values) != 2:
        return None
    client, tenant = map(_guid, values)
    return (client, tenant) if client and tenant else None


def config(engine):
    with engine.connect() as conn:
        return _config(conn)


def available():
    return cloud_mode() and auth_required() and not is_test_instance()


def enabled(engine):
    return available() and bool(config(engine))


def _require_config(registration):
    if not registration:
        raise ConnectionError('Microsoft 365 is not configured for this PRISM app.')
    return registration


def save_config(engine, client_id, tenant_id, *, expected):
    require_admin()
    if not available():
        raise ConnectionError('Microsoft 365 registration is available in online PRISM.')
    client, tenant = _guid(client_id), _guid(tenant_id)
    if not client:
        raise ConnectionError('Enter a valid Application (client) ID.')
    if not tenant:
        raise ConnectionError('Enter a valid Directory (tenant) ID.')
    registration = (client, tenant)

    from sourcing.store import preferences
    with engine.begin() as conn:
        lock(conn, 'outreach')
        previous = _config(conn)
        if previous != expected:
            raise ConnectionError('The registration changed in another session. Review the current IDs and try again.')
        payload = json.dumps(registration)
        row = preferences.c.id == REGISTRATION_KEY
        if not conn.execute(update(preferences).where(row).values(payload=payload)).rowcount:
            conn.execute(insert(preferences).values(id=REGISTRATION_KEY, payload=payload))
        if previous != registration:
            # A refresh token belongs to the registration that issued it.
            conn.execute(update(tracking.devices).where(tracking.devices.c.id.in_(select(mailboxes.c.device_id)))
                         .values(active=False, status='Microsoft 365 registration changed'))
            conn.execute(delete(mailboxes))
            log(conn, actor(), 'Microsoft 365 registration updated', {})


def _microsoft(path, client, tenant, **values):
    try:
        response = requests.post(f'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/{path}',
            data={'client_id': client, **values}, timeout=(5, 12), allow_redirects=False)
        if response.is_redirect:
            raise ConnectionError('Microsoft sign-in returned an unexpected redirect.')
        return response.json()
    except (requests.RequestException, ValueError) as exc:
        raise ConnectionError('Microsoft sign-in could not be reached. Try again.') from exc


def start_signin(engine):
    registration = _require_config(config(engine) if available() else None)
    client, tenant = registration
    owner = actor()
    result = _microsoft('devicecode', client, tenant, scope=SCOPES)
    if not result.get('device_code') or not re.fullmatch(r'[A-Z0-9-]{4,20}', result.get('user_code', '')):
        raise ConnectionError('Microsoft stopped sign-in. Check the SMU app registration and its consent settings.')
    now = responses._now()
    return {'owner': owner, 'registration': registration,
        'device_code': result['device_code'], 'user_code': result['user_code'],
        'expires': (now + timedelta(seconds=min(int(result.get('expires_in', 900)), 900))).timestamp(),
        'next_poll': now.timestamp(), 'interval': max(5, int(result.get('interval', 5)))}


def _get(token, url, params=None):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc != 'graph.microsoft.com' or not parsed.path.startswith('/v1.0/me'):
        raise ConnectionError('Microsoft Graph returned an unexpected address.')
    try:
        response = requests.get(url, params=params, headers={'Authorization': 'Bearer ' + token},
                                timeout=(5, 12), allow_redirects=False)
        if response.status_code in (401, 403):
            raise ConnectionError('Microsoft 365 denied mailbox access. Reconnect or check approval with SMU IT.')
        if response.status_code != 200:
            raise ConnectionError('Microsoft 365 could not check the mailbox. Try again later.')
        return response.json()
    except requests.RequestException as exc:
        raise ConnectionError('Microsoft 365 is temporarily unavailable.') from exc


def finish_signin(engine, flow):
    registration = _require_config(config(engine) if available() else None)
    if flow.get('registration') != registration:
        raise ConnectionError('The Microsoft 365 registration changed. Start Microsoft sign-in again.')
    client, tenant = registration
    owner = actor()
    instant = responses._now()
    if flow['owner'] != owner or instant.timestamp() >= flow['expires']:
        raise ConnectionError('This code expired. Start Microsoft sign-in again.')
    if instant.timestamp() < flow['next_poll']:
        return None
    flow['next_poll'] = instant.timestamp() + flow['interval']
    token = _microsoft('token', client, tenant, grant_type='urn:ietf:params:oauth:grant-type:device_code',
                       device_code=flow['device_code'])
    if token.get('error') in ('authorization_pending', 'slow_down'):
        if token['error'] == 'slow_down':
            flow['interval'] += 5
            flow['next_poll'] += 5
        return None
    if not token.get('access_token') or not token.get('refresh_token'):
        raise ConnectionError('Microsoft did not complete sign-in. Check SMU consent and try again.')
    scopes = {value.rsplit('/', 1)[-1].casefold() for value in token.get('scope', '').split()}
    if 'mail.readbasic' not in scopes:
        raise ConnectionError('Microsoft did not grant read access to basic mailbox information.')
    profile = _get(token['access_token'], GRAPH + '/me', {'$select': 'mail,userPrincipalName'})
    address = str(profile.get('mail') or profile.get('userPrincipalName') or '').strip()
    if not address or len(address) > 320 or '@' not in address:
        raise ConnectionError('The signed-in Microsoft account has no usable mailbox.')
    # Check mailbox access before creating a persistent connection.
    _get(token['access_token'], GRAPH + '/me/mailFolders/inbox', {'$select': 'id'})
    encrypted = tracking._cipher().encrypt(token['refresh_token'].encode()).decode()
    device = str(uuid.uuid4())
    with engine.begin() as conn:
        lock(conn, 'outreach')
        if _config(conn) != registration:
            raise ConnectionError('The Microsoft 365 registration changed. Start Microsoft sign-in again.')
        _disconnect(conn, owner)
        conn.execute(insert(tracking.devices).values(id=device, owner=owner, active=True, secret='',
            created_at=instant.isoformat(), status='Microsoft 365 connected'))
        conn.execute(insert(mailboxes).values(owner=owner, device_id=device, address=address,
            refresh_token=encrypted, next_sync_at=''))
        log(conn, owner, 'Microsoft 365 mailbox connected', {'mailbox': address})
    return address


def _disconnect(conn, owner):
    old = conn.scalar(select(mailboxes.c.device_id).where(mailboxes.c.owner == owner))
    if old:
        conn.execute(delete(mailboxes).where(mailboxes.c.owner == owner))
        conn.execute(update(tracking.devices).where(tracking.devices.c.id == old)
                     .values(active=False, status='Microsoft 365 disconnected'))
    return bool(old)


def disconnect(engine):
    owner = actor()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        if _disconnect(conn, owner):
            log(conn, owner, 'Microsoft 365 mailbox disconnected', {})


def status(engine, owner):
    with engine.connect() as conn:
        return conn.execute(select(mailboxes.c.device_id, mailboxes.c.address, tracking.devices.c.status, tracking.devices.c.last_seen)
            .join(tracking.devices, tracking.devices.c.id == mailboxes.c.device_id)
            .where(mailboxes.c.owner == owner)).mappings().first()


def _address(row):
    return str((row or {}).get('emailAddress', {}).get('address') or '').strip().casefold()


def _messages(token, folder, field, properties):
    since = (responses._now() - timedelta(days=30)).strftime('%Y-%m-%dT%H:%M:%SZ')
    url = GRAPH + f'/me/mailFolders/{folder}/messages'
    params = {'$select': properties, '$top': 100, '$filter': field + ' ge ' + since, '$orderby': field + ' desc'}
    for _ in range(5):
        page = _get(token, url, params)
        yield from page.get('value', ())
        url = page.get('@odata.nextLink')
        if not url:
            break
        params = None


def collect_reports(token, work, mailbox):
    recipients = {row['recipient_email'].casefold() for row in work['invitations']}
    subjects = {(row['recipient_email'].casefold(), tracking._subject(row['subject'])) for row in work['invitations']}
    known = {row['message_id'] for row in work['sent_links']}
    seen = set(work['seen_replies'])
    if not recipients:
        return []
    items = []
    for row in _messages(token, 'sentitems', 'sentDateTime', 'internetMessageId,subject,sentDateTime,toRecipients'):
        addresses = [_address(entry) for entry in row.get('toRecipients', ())]
        subject = row.get('subject') or ''
        identifier = tracking._message_id(row.get('internetMessageId'))
        if identifier and identifier not in known and any((email, tracking._subject(subject)) in subjects for email in addresses):
            items.append(dict(kind='sent', message_id=identifier, recipients=addresses,
                              subject=subject, sent_at=row['sentDateTime']))
            known.add(identifier)
    for row in _messages(token, 'inbox', 'receivedDateTime',
                         'id,internetMessageId,subject,receivedDateTime,from,sender,internetMessageHeaders,webLink'):
        sender = _address(row.get('from') or row.get('sender'))
        subject = row.get('subject') or ''
        headers = {str(header.get('name', '')).casefold(): str(header.get('value', ''))
                   for header in row.get('internetMessageHeaders', ())}
        parent = re.findall(r'<[^<>\s]{1,500}>', headers.get('in-reply-to', ''))[:20]
        refs = re.findall(r'<[^<>\s]{1,500}>', headers.get('references', ''))[:20]
        if (sender, tracking._subject(subject)) not in subjects and not known.intersection(parent + refs):
            continue
        identifier = tracking._message_id(row.get('internetMessageId'))
        key = identifier or 'graph:' + str(row.get('id', ''))[:250]
        if hashlib.sha256(key.encode()).hexdigest() in seen:
            continue
        items.append(dict(kind='reply', message_id=identifier, entry_key=key, web_link=row.get('webLink', ''),
            sender=sender, subject=subject,
            received_at=row['receivedDateTime'], mailbox=mailbox, in_reply_to=parent[0] if len(parent) == 1 else '',
            references=refs + (parent if len(parent) > 1 else []),
            automatic=headers.get('auto-submitted', '').casefold().startswith(('auto-replied', 'auto-generated')),
            delivery_failure='delivery-status' in headers.get('content-type', '').casefold()
                or bool(headers.get('x-failed-recipients'))))
    return sorted(items, key=lambda row: (row['kind'] == 'reply', row.get('received_at', row.get('sent_at', ''))))


def _access_token(engine, connection, client, tenant):
    refresh = tracking._cipher().decrypt(connection['refresh_token'].encode()).decode()
    token = _microsoft('token', client, tenant, grant_type='refresh_token', refresh_token=refresh, scope=SCOPES)
    if not token.get('access_token'):
        raise ConnectionError('Microsoft 365 needs you to reconnect this mailbox.')
    if token.get('refresh_token'):
        encrypted = tracking._cipher().encrypt(token['refresh_token'].encode()).decode()
        with engine.begin() as conn:
            conn.execute(update(mailboxes).where(mailboxes.c.device_id == connection['device_id'],
                mailboxes.c.refresh_token == connection['refresh_token']).values(refresh_token=encrypted))
    return token['access_token']


def find_message_link(engine, device_id, locator):
    from prism.outlook_messages import outlook_web_link

    owner = actor()
    with engine.connect() as conn:
        client, tenant = _require_config(_config(conn) if available() else None)
        connection = conn.execute(select(mailboxes).join(tracking.devices, tracking.devices.c.id == mailboxes.c.device_id)
            .where(mailboxes.c.owner == owner, mailboxes.c.device_id == device_id,
                tracking.devices.c.active.is_(True))).mappings().first()
    if not connection:
        raise ConnectionError('Connect the Microsoft 365 mailbox that synced this reply.')
    token = _access_token(engine, connection, client, tenant)
    message_id = tracking._message_id(locator)
    if message_id:
        escaped = message_id.replace("'", "''")
        result = _get(token, GRAPH + '/me/messages', {'$filter': "internetMessageId eq '" + escaped + "'",
            '$select': 'internetMessageId,webLink', '$top': 2})
        matches = result.get('value', ())
        if len(matches) == 1 and not result.get('@odata.nextLink') and matches[0].get('internetMessageId') == message_id:
            link = outlook_web_link(matches[0].get('webLink'))
        else:
            link = ''
    elif locator.startswith('graph:') and 6 < len(locator) <= 256:
        result = _get(token, GRAPH + '/me/messages/' + quote(locator[6:], safe=''), {'$select': 'webLink'})
        link = outlook_web_link(result.get('webLink'))
    else:
        link = ''
    if not link:
        raise ConnectionError('Outlook could not find one matching email in this mailbox.')
    return link


def check(engine):
    owner = actor()
    now = responses._now()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        client, tenant = _require_config(_config(conn) if available() else None)
        eligible = select(mailboxes, tracking.devices.c.last_seen).join(
            tracking.devices, tracking.devices.c.id == mailboxes.c.device_id
        ).where(tracking.devices.c.active.is_(True), mailboxes.c.owner == owner)
        connection = conn.execute(eligible).mappings().first()
        if not connection:
            return False
        if connection['next_sync_at'] > now.isoformat():
            started = datetime.fromisoformat(connection['next_sync_at']) - SYNC_INTERVAL
            last_seen = connection['last_seen']
            if not last_seen or not started <= datetime.fromisoformat(last_seen) <= now - MANUAL_RETRY_INTERVAL:
                return False
        device = connection['device_id']
        conn.execute(update(mailboxes).where(mailboxes.c.device_id == device)
                     .values(next_sync_at=(now + SYNC_INTERVAL).isoformat()))
        work = tracking.work_payload(conn, device, owner=connection['owner'])
    try:
        token = _access_token(engine, connection, client, tenant)
        items = collect_reports(token, work, connection['address'])
        tracking.receive_report(engine, {'id': device, 'scope_owner': connection['owner'], 'transport': 'graph'},
            {'version': 1, 'device_id': device, 'items': items, 'status': 'Microsoft 365 checked'})
        tracking.process_pending(engine, device, scope_owner=connection['owner'], recover_quotes=False)
    except ConnectionError as exc:
        with engine.begin() as conn:
            conn.execute(update(tracking.devices).where(tracking.devices.c.id == device, tracking.devices.c.active.is_(True))
                         .values(status=str(exc)))
        raise
    return True
