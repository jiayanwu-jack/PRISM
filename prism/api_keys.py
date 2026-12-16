"""Account-bound API key approvals and request authorization."""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os
import re
import secrets

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import (Column, DateTime, ForeignKey, Integer, LargeBinary, MetaData, String,
                        Table, case, delete, insert, select, update)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from prism import user_access
from prism.access import allow_any_google_account, emails, require_admin
from prism.collaboration import audit, log
from prism.testing import is_test_instance

SCOPE = 'candidates:read'
RATE_LIMIT = 60
SCHEMA = 'prism_api'
metadata = MetaData()
keys = Table('prism_api_keys', metadata,
    Column('id', String(32), primary_key=True),
    Column('owner', String(320), nullable=False, index=True),
    Column('issued_by', String(320), nullable=False),
    Column('label', String(100), nullable=False),
    Column('workspace', String(16), nullable=False),
    Column('scope', String(40), nullable=False),
    Column('digest', LargeBinary(32)),
    Column('created_at', DateTime(timezone=True), nullable=False),
    Column('claim_until', DateTime(timezone=True), nullable=False),
    Column('expires_at', DateTime(timezone=True), nullable=False),
    Column('revoked_at', DateTime(timezone=True)),
    Column('last_used_at', DateTime(timezone=True)), schema=SCHEMA)
rates = Table('prism_api_rates', metadata,
    Column('owner', String(320), primary_key=True),
    Column('minute', Integer, nullable=False),
    Column('count', Integer, nullable=False), schema=SCHEMA)
key_secrets = Table('prism_api_key_secrets', metadata,
    Column('key_id', ForeignKey(keys.c.id, ondelete='CASCADE'), primary_key=True),
    Column('encrypted_token', LargeBinary, nullable=False), schema=SCHEMA)


def now():
    return datetime.now(timezone.utc)


def comparison_time(engine):
    stamp = now()
    return stamp.replace(tzinfo=None) if engine.dialect.name == 'sqlite' else stamp


def api_url():
    return os.getenv('PRISM_API_URL', '').rstrip('/')


def secret():
    value = os.getenv('PRISM_API_KEY_SECRET', '').strip().encode()
    if len(value) < 32:
        raise ValueError('The API key service is unavailable.')
    return value


def prefix():
    return 'prism_test_' if is_test_instance() else 'prism_live_'


def digest(token):
    return hmac.digest(secret(), token.encode('ascii'), hashlib.sha256)


def _reveal_cipher():
    try:
        return Fernet(os.environ['PRISM_API_REVEAL_KEY'].strip().encode('ascii'))
    except (KeyError, ValueError) as exc:
        raise ValueError('API key display is unavailable. Contact a PRISM administrator.') from exc


def _save_token(conn, identifier, token):
    cipher = _reveal_cipher()
    conn.execute(insert(key_secrets).values(key_id=identifier, encrypted_token=cipher.encrypt(token.encode('ascii'))))


def can_read(policy, owner, workspace, page='Candidates pool'):
    principal = user_access.account(owner)
    if policy['users'].get(owner, {}).get('revoked'):
        return False
    if not (principal.admin or allow_any_google_account() or owner in emails('PRISM_MEMBER_EMAILS')):
        return False
    return user_access.allows(policy, principal, workspace, page)


def actor():
    from prism.access import auth_required, cloud_mode, current
    principal = current()
    if not (api_url() and cloud_mode() and auth_required() and principal):
        raise ValueError('Sign in to online PRISM to manage API access.')
    return principal


def verified_accounts(engine):
    require_admin()
    actor()
    with engine.connect() as conn:
        return sorted(conn.scalars(select(audit.c.actor).where(audit.c.event == 'Session started').distinct()))


def approve(engine, owner, label, workspace, days):
    require_admin()
    admin = actor()
    label = label.strip()
    if workspace not in user_access.WORKSPACES or not 1 <= len(label) <= 100 or days not in {30, 60, 90}:
        raise ValueError('Choose a workspace, a valid API name, and an expiry.')
    stamp = now()
    identifier = secrets.token_hex(16)
    with engine.begin() as conn:
        verified = conn.scalar(select(audit.c.id).where(audit.c.actor == owner,
            audit.c.event == 'Session started').limit(1))
        if not verified or not can_read(user_access.state(conn), owner, workspace):
            raise ValueError('The account must sign in first and have access to that candidate pool.')
        conn.execute(insert(keys).values(id=identifier, owner=owner, issued_by=admin.email,
            label=label, workspace=workspace, scope=SCOPE, created_at=stamp,
            claim_until=stamp + timedelta(days=7), expires_at=stamp + timedelta(days=days)))
        log(conn, admin.email, 'API key approved', {'key_id': identifier, 'owner': owner, 'workspace': workspace})
    return identifier


def records(engine):
    principal = actor()
    saved = select(key_secrets.c.key_id).where(key_secrets.c.key_id == keys.c.id).exists()
    query = select(*(column for column in keys.c if column.name != 'digest'),
                   keys.c.digest.is_not(None).label('claimed'), saved.label('can_reveal'))
    if not principal.admin:
        query = query.where(keys.c.owner == principal.email)
    with engine.connect() as conn:
        return conn.execute(query.order_by(keys.c.created_at.desc())).mappings().all()


def claim(engine, identifier):
    principal = actor()
    token = f'{prefix()}{identifier}.{secrets.token_urlsafe(32)}'
    stamp = now()
    with engine.begin() as conn:
        query = select(keys.c.owner, keys.c.workspace).where(keys.c.id == identifier)
        if not principal.admin:
            query = query.where(keys.c.owner == principal.email)
        record = conn.execute(query).one_or_none()
        if record is None or not can_read(user_access.state(conn), record.owner, record.workspace):
            raise ValueError('This approval is unavailable.')
        result = conn.execute(update(keys).where(keys.c.id == identifier, keys.c.owner == record.owner,
            keys.c.digest.is_(None), keys.c.revoked_at.is_(None), keys.c.claim_until > stamp,
            keys.c.expires_at > stamp).values(digest=digest(token)))
        if result.rowcount != 1:
            raise ValueError('This approval was already claimed, revoked, or has expired.')
        _save_token(conn, identifier, token)
        log(conn, principal.email, 'API key activated', {'key_id': identifier, 'owner': record.owner})
    return token


def _active_key(conn, principal, identifier):
    query = select(keys.c.owner, keys.c.workspace, keys.c.digest).where(keys.c.id == identifier,
        keys.c.digest.is_not(None), keys.c.revoked_at.is_(None), keys.c.expires_at > now())
    if not principal.admin:
        query = query.where(keys.c.owner == principal.email)
    row = conn.execute(query.with_for_update()).one_or_none()
    if row is None or not can_read(user_access.state(conn), row.owner, row.workspace):
        raise ValueError('This API key is unavailable.')
    return row


def _matches_key(identifier, token, expected_digest):
    return (token_id('Bearer ' + token) == identifier
            and hmac.compare_digest(digest(token), expected_digest))


def save_existing(engine, identifier, token):
    principal = actor()
    token = token.strip()
    with engine.begin() as conn:
        row = _active_key(conn, principal, identifier)
        if not _matches_key(identifier, token, row.digest):
            raise ValueError('The key you pasted does not match this record.')
        if conn.scalar(select(key_secrets.c.key_id).where(key_secrets.c.key_id == identifier)):
            raise ValueError('This key is already saved. Select Show key to view it.')
        _save_token(conn, identifier, token)
        log(conn, principal.email, 'Existing API key saved', {'key_id': identifier, 'owner': row.owner})


def reveal(engine, identifier):
    principal = actor()
    with engine.begin() as conn:
        row = _active_key(conn, principal, identifier)
        envelope = conn.scalar(select(key_secrets.c.encrypted_token).where(key_secrets.c.key_id == identifier))
        if envelope is None:
            raise ValueError('Paste the original key using Save existing key to enable display.')
        try:
            token = _reveal_cipher().decrypt(envelope).decode('ascii')
        except (InvalidToken, UnicodeDecodeError) as exc:
            raise ValueError('This API key could not be decrypted.') from exc
        if not _matches_key(identifier, token, row.digest):
            raise ValueError('The saved key does not match this record.')
        log(conn, principal.email, 'API key viewed', {'key_id': identifier, 'owner': row.owner})
    return token


def revoke(engine, identifier):
    principal = actor()
    command = update(keys).where(keys.c.id == identifier, keys.c.revoked_at.is_(None))
    if not principal.admin:
        command = command.where(keys.c.owner == principal.email)
    with engine.begin() as conn:
        if conn.execute(command.values(revoked_at=now())).rowcount != 1:
            raise ValueError('This key is unavailable or already revoked.')
        conn.execute(delete(key_secrets).where(key_secrets.c.key_id == identifier))
        log(conn, principal.email, 'API key revoked', {'key_id': identifier})


def delete_revoked(engine, identifier):
    require_admin()
    principal = actor()
    with engine.begin() as conn:
        owner = conn.scalar(delete(keys).where(keys.c.id == identifier, keys.c.revoked_at.is_not(None))
                            .returning(keys.c.owner))
        if owner is None:
            raise ValueError('Only revoked API key records can be deleted.')
        log(conn, principal.email, 'Revoked API key record deleted', {'key_id': identifier, 'owner': owner})


def token_id(authorization):
    pattern = r'Bearer ' + prefix() + r'([a-f0-9]{32})\.[A-Za-z0-9_-]{43}'
    match = re.fullmatch(pattern, authorization, re.IGNORECASE | re.ASCII)
    return match[1] if match else None


def authenticate(conn, authorization):
    identifier = token_id(authorization)
    row = conn.execute(select(keys).where(keys.c.id == identifier, keys.c.digest.is_not(None),
        keys.c.revoked_at.is_(None), keys.c.expires_at > now())).mappings().one_or_none()
    if row is None or not hmac.compare_digest(row['digest'], digest(authorization[7:])):
        return None
    return row


def consume_request(conn, key):
    stamp = now()
    minute = int(stamp.timestamp() // 60)
    put = sqlite_insert if conn.dialect.name == 'sqlite' else pg_insert
    rolled = rates.c.minute < minute
    command = put(rates).values(owner=key['owner'], minute=minute, count=1).on_conflict_do_update(
        index_elements=[rates.c.owner],
        set_={'minute': case((rolled, minute), else_=rates.c.minute),
              'count': case((rolled, 1), else_=rates.c.count + 1)},
        where=rolled | (rates.c.count < RATE_LIMIT))
    if conn.scalar(command.returning(rates.c.count)) is None:
        return False
    conn.execute(update(keys).where(keys.c.id == key['id'],
        (keys.c.last_used_at.is_(None) | (keys.c.last_used_at < stamp))).values(last_used_at=stamp))
    return True
