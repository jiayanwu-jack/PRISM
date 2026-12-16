"""Authenticated mailbox metadata bridge for the Windows Outlook helper."""
import json
import os
import re
import secrets
import threading
import urllib.request
import uuid
from datetime import timedelta

from sqlalchemy import Column, MetaData, String, Table, Text, delete, insert, select, update

from prism import outlook_tracking as tracking, responses
from prism.access import actor, auth_required, cloud_mode, current
from prism.collaboration import lock, log
from prism.testing import is_test_instance

HOSTS = frozenset()  # Populate with deployment-approved relay origins when self-hosting.
metadata = MetaData()
pairings = Table('prism_cloud_helper_pairings', metadata, Column('device_id', String(36), primary_key=True))
nonces = Table('prism_cloud_helper_nonces', metadata, Column('device_id', String(36), primary_key=True),
    Column('nonce', String(32), primary_key=True), Column('created_at', String(40), nullable=False))
reply_requests = Table('prism_cloud_reply_previews', metadata,
    Column('id', String(32), primary_key=True), Column('device_id', String(36), nullable=False),
    Column('expires_at', String(40), nullable=False), Column('body', Text))


def enabled_url():
    url = os.getenv('PRISM_HELPER_RELAY_URL', '').rstrip('/')
    return url if url in HOSTS and cloud_mode() and auth_required() and current() and not is_test_instance() else ''


def wake():
    """Start the relay before the Windows helper calls it.

    The relay stops when idle and needs about 15 seconds to start, which is as long as
    helpers before 2.6.23 wait. The request carries no data, and its answer does not matter.
    """
    url = enabled_url()
    if not url:
        return

    def call():
        try:
            # A GET is refused by the app itself. Google answers /healthz without starting the relay.
            with urllib.request.urlopen(url + '/v1/sync', timeout=60):
                pass
        except OSError:
            pass

    threading.Thread(target=call, name='prism-relay-wake', daemon=True).start()


def create_pairing(engine):
    url = enabled_url()
    if not url:
        raise ValueError('Online Outlook helper pairing is unavailable.')
    owner = actor()
    device_id, secret = str(uuid.uuid4()), secrets.token_hex(32)
    with engine.begin() as conn:
        lock(conn, 'outreach')
        devices = tracking.devices
        conn.execute(update(devices).where(devices.c.owner == owner, devices.c.id.in_(select(pairings.c.device_id)))
                     .values(active=False, secret='', status='Replaced by a new online pairing'))
        conn.execute(insert(devices).values(id=device_id, owner=owner, active=True,
            secret=tracking._cipher().encrypt(secret.encode()).decode(), created_at=responses._now().isoformat(),
            status='Waiting for Windows helper'))
        conn.execute(insert(pairings).values(device_id=device_id))
        log(conn, owner, 'Online Outlook helper paired', {'device_id': device_id})
    return tracking.connection_uri(device_id, secret, relay_url=url)


def disconnect(engine, device_id):
    owner = actor()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        devices = tracking.devices
        count = conn.execute(update(devices).where(devices.c.id == device_id, devices.c.owner == owner,
            devices.c.id.in_(select(pairings.c.device_id))).values(active=False, secret='', status='Disconnected')).rowcount
        if count != 1:
            raise ValueError('This connection is not available.')
        log(conn, owner, 'Online Outlook helper disconnected', {'device_id': device_id})


def known_device(engine, identifier):
    if not re.fullmatch(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', identifier):
        return None
    with engine.connect() as conn:
        devices = tracking.devices
        row = conn.execute(select(devices).join(pairings, pairings.c.device_id == devices.c.id).where(
            devices.c.id == identifier, devices.c.active.is_(True))).mappings().first()
        return dict(row) if row else None


def request_reply_text(engine, invitation_id, event_id):
    from prism import outlook_messages
    target = outlook_messages.targets(engine, invitation_id).get(event_id)
    if not enabled_url() or not target or target.kind != 'classic':
        return '', ''
    identifier = uuid.uuid4().hex
    uri = outlook_messages.classic_uri(engine, target, reply_request=identifier)
    if not uri:
        return '', ''
    now = responses._now()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        devices = tracking.devices
        if not conn.scalar(select(devices.c.id).join(pairings, pairings.c.device_id == devices.c.id)
                .where(devices.c.id == target.device, devices.c.owner == actor(), devices.c.active.is_(True))):
            return '', ''
        conn.execute(delete(reply_requests).where(reply_requests.c.expires_at <= now.isoformat()))
        conn.execute(insert(reply_requests).values(id=identifier, device_id=target.device,
            expires_at=(now + timedelta(minutes=5)).isoformat()))
    return identifier, uri


def take_reply_text(engine, identifier):
    """Consume the temporary preview once, only in the pairing owner's session."""
    devices = tracking.devices
    now = responses._now().isoformat()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        conn.execute(delete(reply_requests).where(reply_requests.c.expires_at <= now))
        match = reply_requests.c.id == identifier
        row = conn.execute(select(reply_requests.c.body).join(devices, devices.c.id == reply_requests.c.device_id)
            .where(match, reply_requests.c.expires_at > now, devices.c.active.is_(True),
                   devices.c.owner == actor())).first()
        if row is None:
            return False, None
        if row.body is not None:
            conn.execute(delete(reply_requests).where(match))
            return True, tracking._cipher().decrypt(row.body.encode()).decode()
    return True, None


def _receive_reply_text(conn, device, identifier, body, now):
    from prism.reply_intent import authored_reply
    if (not isinstance(identifier, str) or not re.fullmatch(r'[0-9a-f]{32}', identifier)
            or not isinstance(body, str) or len(body) > 24000):
        raise ValueError('Invalid reply preview.')
    encrypted = tracking._cipher().encrypt(authored_reply(body).encode()).decode()
    if conn.execute(update(reply_requests).where(reply_requests.c.id == identifier,
            reply_requests.c.device_id == device, reply_requests.c.expires_at > now.isoformat(),
            reply_requests.c.body.is_(None)).values(body=encrypted)).rowcount != 1:
        raise ValueError('Invalid or expired reply preview.')


def exchange(engine, device, envelope):
    now = responses._now()
    secret = tracking._cipher().decrypt(device['secret'].encode()).decode()
    packet = tracking.unpack(envelope, secret)
    nonce, timestamp = packet.get('nonce'), packet.get('timestamp')
    if (packet.get('version') != 2 or packet.get('device_id') != device['id']
            or not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce)
            or type(timestamp) is not int or abs(now.timestamp() - timestamp) > 120):
        raise ValueError('Invalid or expired helper request.')
    operation = packet.get('operation')
    if operation not in ('work', 'report', 'folders', 'reply_text'):
        raise ValueError('Invalid helper operation.')
    with engine.begin() as conn:
        lock(conn, 'outreach')
        if not conn.scalar(select(tracking.devices.c.active).where(tracking.devices.c.id == device['id'])):
            raise ValueError('Inactive helper.')
        if cloud_mode():
            from prism import user_access
            if not user_access.admitted(user_access.state(conn), user_access.account(device['owner'])):
                raise ValueError('This account no longer has access to PRISM.')
        cutoff = (now - timedelta(minutes=3)).isoformat()
        conn.execute(delete(nonces).where(nonces.c.created_at < cutoff))
        if conn.scalar(select(nonces.c.nonce).where(nonces.c.device_id == device['id'], nonces.c.nonce == nonce)):
            raise ValueError('Request already used.')
        conn.execute(insert(nonces).values(device_id=device['id'], nonce=nonce, created_at=now.isoformat()))
        tracking.record_helper_version(conn, device['id'], packet.get('helper_version'))
        conn.execute(delete(reply_requests).where(reply_requests.c.expires_at <= now.isoformat()))
        if operation == 'work':
            work = tracking.work_payload(conn, device['id'], owner=device['owner'], classify_replies=True)
        elif operation == 'reply_text':
            _receive_reply_text(conn, device['id'], packet.get('reply_request'), packet.get('items'), now)
            work = {'version': 1, 'device_id': device['id'], 'received': True}
    if operation == 'report':
        ready = packet.get('ready') is True
        status = 'Connected · online Outlook Classic helper'
        if packet.get('cancelled') is True:
            status = 'Outlook folder selection cancelled.'
        elif packet.get('limited') is True:
            status = 'Connected · Outlook scan limit or a folder restriction was reached'
        if packet.get('scan_request'):
            status = str(packet.get('scan_status') or status)[:500]
        tracking.receive_report(engine, {**device, 'scope_owner': device['owner']},
            {'version': 1, 'device_id': device['id'], 'items': packet.get('items'),
             'complete': packet.get('complete'), 'status': status, 'ready': ready,
             'scan_request': packet.get('scan_request'), 'scan_state': packet.get('scan_state')})
        if not ready and not (packet.get('scan_request') and packet.get('complete') is not False):
            tracking.process_pending(engine, device['id'], scope_owner=device['owner'],
                                     recover_quotes=packet.get('complete') is not False)
        work = {'version': 1, 'device_id': device['id'], 'received': True}
    if operation == 'folders':
        from prism.outlook_folders import receive_catalog
        receive_catalog(engine, device['id'], packet.get('folder_request'), packet.get('items'))
        work = {'version': 1, 'device_id': device['id'], 'received': True}
    return tracking.pack(work, secret)


def application(engine):
    from starlette.applications import Starlette
    from starlette.requests import ClientDisconnect
    from starlette.responses import JSONResponse, PlainTextResponse
    from starlette.routing import Route
    from starlette.concurrency import run_in_threadpool
    from cryptography.fernet import InvalidToken

    async def health(_request):
        return PlainTextResponse('ok')

    async def sync(request):
        if is_test_instance():
            return PlainTextResponse('Mailbox sync is disabled in PRISM Test.', status_code=403)
        identifier = request.headers.get('x-prism-device', '')
        device = await run_in_threadpool(known_device, engine, identifier)
        if not device:
            return PlainTextResponse('Pair this helper in PRISM.', status_code=401)
        raw = bytearray()
        try:
            async for chunk in request.stream():
                if len(raw) + len(chunk) > tracking.MAX_BYTES * 2:
                    return PlainTextResponse('Report too large.', status_code=413)
                raw.extend(chunk)
            data = await run_in_threadpool(exchange, engine, device, json.loads(raw))
        except (ValueError, TypeError, KeyError, InvalidToken, ClientDisconnect):
            return PlainTextResponse('Invalid or expired helper request.', status_code=400)
        return JSONResponse(data, headers={'Cache-Control': 'no-store'})

    return Starlette(routes=[Route('/healthz', health), Route('/v1/sync', sync, methods=['POST'])])


def main():
    import uvicorn
    from prism.runtime import configure
    configure()
    from sourcing.store import Store
    store = Store(os.environ['PRISM_DATABASE_URL'], immediate_outreach=True)
    uvicorn.run(application(store.engine), host='0.0.0.0', port=int(os.getenv('PORT', '8080')), access_log=False)


if __name__ == '__main__':
    main()
