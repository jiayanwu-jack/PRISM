"""Open only the original message linked to a reply visible to this account."""
import base64
from dataclasses import dataclass
import json
import re
from urllib.parse import parse_qsl, urlsplit
import uuid

from sqlalchemy import insert, select, update

from prism import outlook_tracking as tracking, responses
from prism.access import actor, cloud_mode, current
from prism.collaboration import lock, log


OUTLOOK_HOSTS = {'outlook.office.com', 'outlook.office365.com', 'outlook.live.com'}
HELPER_PREFIX = 'prism-outlook://message/?data='


@dataclass(frozen=True)
class MessageTarget:
    kind: str
    location: str
    device: str = ''
    entry_id: str = ''
    store_id: str = ''


def outlook_web_link(value):
    if not isinstance(value, str) or not value or len(value) > 4096 or any(
            char.isspace() or ord(char) < 32 or char == '\\' for char in value):
        return ''
    try:
        parsed = urlsplit(value)
        if parsed.scheme != 'https' or parsed.netloc.casefold() not in OUTLOOK_HOSTS:
            return ''
        if re.fullmatch(r'/mail/(?:[\w-]+/)*(?:id|read)/[A-Za-z0-9_+=%.-]+/?', parsed.path, re.I):
            return value
        if re.fullmatch(r'/owa(?:/[^/]+)?/?', parsed.path, re.I) and any(
                name.casefold() == 'itemid' and item for name, item in parse_qsl(parsed.query, max_num_fields=30)):
            return value
    except ValueError:
        pass
    return ''


def mapi_id(value):
    return value if isinstance(value, str) and re.fullmatch(r'[0-9a-fA-F]{8,2048}', value) else ''


def message_texts(engine, invitation_id):
    """Read synced text within the invitation's Track replies workspace."""
    owner = actor()
    inbox, devices = tracking.inbox, tracking.devices
    online = cloud_mode()
    with engine.connect() as conn:
        query = select(inbox.c.id, inbox.c.payload).where(
            inbox.c.invitation_id == invitation_id, inbox.c.state == 'recorded')
        if online:
            from prism import user_access
            audience = conn.scalar(select(responses.invitations.c.contact_type)
                                   .where(responses.invitations.c.id == invitation_id))
            workspace = {'Founder': 'founders', 'Judge': 'judges'}.get(audience)
            if not workspace or not user_access.allows(user_access.state(conn), current(), workspace, 'Track replies'):
                return {}
        else:
            query = query.select_from(inbox.join(devices, devices.c.id == inbox.c.device_id)).where(devices.c.owner == owner)
        rows = conn.execute(query).all()
    result = {}
    for identifier, raw in rows:
        entry = json.loads(raw)
        if 'message_text' in entry and (not online or entry.get('shared_text') is True):
            event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'prism-outlook:' + identifier))
            result[event_id] = entry
    return result


def synced_target(data, device):
    locator = data.get('message_id') or ''
    if data.get('graph'):
        if link := outlook_web_link(data.get('web_link')):
            return MessageTarget('web', link)
        if tracking._message_id(locator):
            return MessageTarget('classic', locator)
    else:
        entry, store = mapi_id(data.get('entry_id')), mapi_id(data.get('store_id'))
        if (entry and store) or tracking._message_id(locator):
            return MessageTarget('classic', tracking._message_id(locator), device, entry, store)
    return None


def targets(engine, invitation_id):
    owner = actor()
    inbox, devices, links = tracking.inbox, tracking.devices, tracking.message_links
    events = responses.events
    with engine.connect() as conn:
        event_ids = set(conn.scalars(select(events.c.id).where(events.c.invitation_id == invitation_id,
            events.c.action.in_((*responses.EMAIL_ACTIONS, responses.COPILOT_DECISION_ACTION)))))
        own_links = conn.execute(select(links.c.event_id, links.c.location, links.c.device_id).where(
            links.c.event_id.in_(event_ids), links.c.owner == owner)).all()
        active_ids = set(conn.scalars(select(devices.c.id).where(devices.c.owner == owner, devices.c.active.is_(True))))
        synced = conn.execute(select(inbox.c.id, inbox.c.payload, inbox.c.device_id).where(
            inbox.c.invitation_id == invitation_id, inbox.c.state == 'recorded',
            inbox.c.reason != tracking.QUOTED_REPLY_REASON, inbox.c.device_id.in_(active_ids))).all()
    result = {}
    for event_id, location, device in own_links:
        if link := outlook_web_link(location):
            result[event_id] = MessageTarget('web', link)
        elif device in active_ids and tracking._message_id(location):
            result[event_id] = MessageTarget('classic', location, device)
    for identifier, raw, device in synced:
        event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'prism-outlook:' + identifier))
        if event_id not in event_ids:
            continue
        if target := synced_target(json.loads(raw), device):
            result[event_id] = target
    return result


def classic_uri(engine, target, *, reply_request=''):
    if target.kind != 'classic':
        return ''
    devices = tracking.devices
    query = select(devices.c.id, devices.c.secret).where(
        devices.c.active.is_(True), devices.c.owner == actor(), devices.c.secret != '')
    if target.device:
        query = query.where(devices.c.id == target.device)
    else:
        from prism.helper_relay import pairings
        paired = devices.c.id.in_(select(pairings.c.device_id))
        query = query.where(paired if cloud_mode() else ~paired).order_by(devices.c.created_at.desc()).limit(1)
    with engine.connect() as conn:
        device = conn.execute(query).first()
    if not device:
        return ''
    key = tracking._cipher().decrypt(device.secret.encode()).decode()
    packet = {'version': 1, 'device_id': device.id, 'created': int(responses._now().timestamp()),
              'message_id': target.location, 'entry_id': target.entry_id, 'store_id': target.store_id}
    if reply_request:
        packet['reply_request'] = reply_request
    envelope = json.dumps(tracking.pack(packet, key), separators=(',', ':')).encode()
    return HELPER_PREFIX + base64.urlsafe_b64encode(envelope).decode().rstrip('=')


def save_manual(engine, invitation_id, event_id, value):
    from prism.graph_mailbox import mailboxes
    from prism.helper_relay import pairings

    owner = actor()
    value = value.strip()
    location = outlook_web_link(value) or tracking._message_id(value)
    if not location:
        raise ValueError('Paste a direct Outlook message link or its Internet Message-ID, including angle brackets.')
    devices, links, events = tracking.devices, tracking.message_links, responses.events
    with engine.begin() as conn:
        lock(conn, 'outreach')
        if not conn.scalar(select(events.c.id).where(events.c.id == event_id, events.c.invitation_id == invitation_id,
                events.c.source == 'manual', events.c.action.in_(responses.EMAIL_ACTIONS))):
            raise ValueError('This correspondence is no longer available to link.')
        device = ''
        if location.startswith('<'):
            pairing = devices.c.id.in_(select(pairings.c.device_id))
            device = conn.scalar(select(devices.c.id).where(devices.c.owner == owner, devices.c.active.is_(True),
                devices.c.secret != '', ~devices.c.id.in_(select(mailboxes.c.device_id)),
                pairing if cloud_mode() else ~pairing).order_by(devices.c.created_at.desc()).limit(1))
            if not device:
                raise ValueError('Connect the Windows helper in Settings → Reply tracking to link a Message-ID.')
        match = (links.c.event_id == event_id, links.c.owner == owner)
        values = {'location': location, 'device_id': device}
        if not conn.execute(update(links).where(*match).values(**values)).rowcount:
            conn.execute(insert(links).values(event_id=event_id, owner=owner, **values))
        log(conn, owner, 'Original Outlook message linked', {'invitation_id': invitation_id, 'event_id': event_id})
