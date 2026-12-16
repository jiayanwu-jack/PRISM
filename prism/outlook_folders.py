"""Owner-scoped Outlook folder choices and saved selections by workspace."""
import base64
from datetime import timedelta
import json
import re

from sqlalchemy import delete, insert, select, update

from prism import outlook_tracking as tracking, responses
from prism.access import actor
from prism.collaboration import lock


FOLDER_SEPARATOR = ' → '
SYSTEM_FOLDER_ROOTS = frozenset({
    'conversation history', 'deleted items', 'deleted messages', 'drafts', 'files',
    'junk e-mail', 'junk email', 'outbox', 'quick step settings', 'rss feeds', 'rss subscriptions',
    'sent items', 'social activity notifications', 'sync issues', 'yammer root',
})


def display_path(label):
    return label.partition(FOLDER_SEPARATOR)[2] or label


def _is_reply_folder(label):
    # The helper sends mailbox → folder → subfolder. Only exclude branches at the mailbox root.
    path = label.partition(FOLDER_SEPARATOR)[2]
    root = path.partition(FOLDER_SEPARATOR)[0].strip().casefold()
    return root not in SYSTEM_FOLDER_ROOTS


def _match_legacy_label(folders, label):
    matches = [folder for folder in folders if folder['label'] == label and _is_reply_folder(label)]
    if len(matches) == 1:
        return matches[0]
    return next((folder for folder in matches if folder['saved']), None)


def _decode_preference(value, cipher):
    # Older PRISM versions saved just an encrypted display label.
    text = cipher.decrypt(value.encode()).decode()
    return json.loads(text[3:]) if text.startswith('v1:') else {'label': text, 'choice': ''}


def _encode_preference(folder, cipher):
    payload = 'v1:' + json.dumps({'label': folder['label'], 'choice': folder['choice']})
    return cipher.encrypt(payload.encode()).decode()


def saved_selection(engine, device, workspace):
    preferences, catalogs, devices = tracking.folder_preferences, tracking.folder_catalogs, tracking.devices
    workspace_folders = tracking.workspace_folders
    scope = (devices.c.id == device, devices.c.active.is_(True), devices.c.owner == actor())
    cipher = tracking._cipher()
    with engine.connect() as conn:
        saved = conn.scalar(select(workspace_folders.c.selection).join(devices, devices.c.id == workspace_folders.c.device_id)
                            .where(*scope, workspace_folders.c.workspace == workspace))
        if saved:
            return _decode_preference(saved, cipher)
        legacy = conn.scalar(select(preferences.c.label).join(devices, devices.c.id == preferences.c.device_id).where(*scope))
        if not legacy:
            return None
        preference = _decode_preference(legacy, cipher)
        if preference['choice']:
            return preference
        recent = conn.scalar(select(catalogs.c.payload).join(devices, devices.c.id == catalogs.c.device_id).where(*scope)
                             .order_by(catalogs.c.expires_at.desc()).limit(1))
    reported = _match_legacy_label(json.loads(cipher.decrypt(recent.encode())), preference['label']) if recent else None
    if reported:
        return {'label': reported['label'], 'choice': reported['choice']}
    return preference


def remember_selection(engine, device, workspace, request, choice):
    options = catalog(engine, device, request) or []
    folder = next((folder for folder in options if folder['choice'] == choice), None)
    if not folder:
        return
    folders, devices = tracking.workspace_folders, tracking.devices
    owner = actor()
    encrypted = _encode_preference(folder, tracking._cipher())
    with engine.begin() as conn:
        lock(conn, 'outreach')
        if not conn.scalar(select(devices.c.id).where(devices.c.id == device, devices.c.active.is_(True), devices.c.owner == owner)):
            return
        match = (folders.c.device_id == device, folders.c.workspace == workspace)
        if not conn.execute(update(folders).where(*match).values(selection=encrypted)).rowcount:
            conn.execute(insert(folders).values(device_id=device, workspace=workspace, selection=encrypted))


def _key(engine, device):
    devices = tracking.devices.c
    with engine.connect() as conn:
        secret = conn.scalar(select(devices.secret).where(devices.id == device, devices.active.is_(True), devices.owner == actor()))
    return tracking._cipher().decrypt(secret.encode()).decode() if secret else ''


def _action_uri(key, device, created, action, **fields):
    packet = {'version': 1, 'device_id': device, 'created': created, 'action': action, **fields}
    envelope = json.dumps(tracking.pack(packet, key), separators=(',', ':')).encode()
    return 'prism-outlook://folder-action/?data=' + base64.urlsafe_b64encode(envelope).decode().rstrip('=')


def action_uri(engine, device, action, **fields):
    key = _key(engine, device)
    return _action_uri(key, device, int(responses._now().timestamp()), action, **fields) if key else ''


def scan_options(engine, device, folders, *, request=None, days=30):
    key = _key(engine, device)
    if not key:
        return []
    created = int(responses._now().timestamp())
    return [{'label': folder['label'], 'path': display_path(folder['label']), 'choice': folder['choice'],
             'uri': _action_uri(key, device, created, 'check', scope='folder', choice=folder['choice'],
                                request=request, days=days)} for folder in folders]


def receive_catalog(engine, device, request, items):
    if (not isinstance(request, str) or not re.fullmatch(r'[0-9a-f]{32}', request)
            or not isinstance(items, list) or len(items) > 400):
        raise ValueError('Invalid Outlook folder list.')
    folders = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('Invalid Outlook folder option.')
        label, token = item.get('label'), item.get('choice')
        if (not isinstance(label, str) or not 1 <= len(label) <= 500 or not isinstance(token, str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,4096}', token)):
            raise ValueError('Invalid Outlook folder option.')
        folders.append({'label': label, 'choice': token, 'saved': item.get('saved') is True})
    catalog = tracking.folder_catalogs
    now = responses._now()
    cipher = tracking._cipher()
    payload = cipher.encrypt(json.dumps(folders).encode()).decode()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        if not conn.scalar(select(tracking.devices.c.active).where(tracking.devices.c.id == device)):
            return
        conn.execute(delete(catalog).where(catalog.c.expires_at <= now.isoformat()))
        match = (catalog.c.device_id == device, catalog.c.request_id == request)
        if conn.scalar(select(catalog.c.request_id).where(*match)) is None:
            conn.execute(insert(catalog).values(device_id=device, request_id=request, payload=payload,
                                                expires_at=(now + timedelta(minutes=10)).isoformat()))
            preferences = tracking.folder_preferences
            current = conn.scalar(select(preferences.c.label).where(preferences.c.device_id == device))
            prior = _decode_preference(current, cipher) if current else None
            if prior and not prior['choice']:
                if reported := _match_legacy_label(folders, prior['label']):
                    conn.execute(update(preferences).where(preferences.c.device_id == device)
                                 .values(label=_encode_preference(reported, cipher)))


def catalog(engine, device, request):
    catalogs, devices = tracking.folder_catalogs, tracking.devices
    with engine.connect() as conn:
        value = conn.scalar(select(catalogs.c.payload).join(devices, devices.c.id == catalogs.c.device_id).where(
            catalogs.c.device_id == device, catalogs.c.request_id == request,
            catalogs.c.expires_at > responses._now().isoformat(), devices.c.active.is_(True), devices.c.owner == actor()))
    if value is not None:
        folders = json.loads(tracking._cipher().decrypt(value.encode()))
        return [folder for folder in folders if _is_reply_folder(folder['label'])]
