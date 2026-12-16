from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime, timezone
from functools import lru_cache
from urllib.parse import urlsplit, urlunsplit

EMAIL = re.compile(r'[A-Za-z0-9_%+\-]+(?:\.[A-Za-z0-9_%+\-]+)*@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+')
SHARED = {'info', 'hello', 'contact', 'admin', 'team', 'support', 'office', 'enquiries', 'enquiry',
          'admissions', 'careers', 'jobs', 'press', 'marketing', 'sales', 'founders', 'founder', 'tto',
          'licensing', 'innovation', 'noreply', 'no-reply'}
POSITIVE = {'valid', 'provider_verified', 'smtp_verified'}
NEGATIVE = {'invalid', 'disposable', 'rejected', 'no_mail_service', 'ownership_rejected', 'domain_mismatch'}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def norm(value) -> str:
    return re.sub(r'\W+', ' ', unicodedata.normalize('NFKC', str(value or '')).casefold()).strip()


def full_name(first_name, last_name) -> str:
    return ' '.join(part for value in (first_name, last_name) if (part := str(value or '').strip()))


def name_parts(row) -> tuple[str, str]:
    name = str(row.get('name') or '').strip()
    first = str(row.get('first_name') or '').strip()
    last = str(row.get('last_name') or '').strip()
    if full_name(first, last).split() == name.split():
        return first, last
    parts = name.split(maxsplit=1)
    return (parts[0], parts[1] if len(parts) > 1 else '') if parts else ('', '')


def stable_id(workspace: str, kind: str, *parts) -> str:
    return f'{workspace[0].upper()}{kind}-' + hashlib.sha256('|'.join(norm(x) for x in parts).encode()).hexdigest()[:24]


def valid_email(value) -> bool:
    return bool(EMAIL.fullmatch(str(value or '').strip()))


def personal_email(value, kind='') -> bool:
    return valid_email(value) and str(value).split('@')[0].casefold() not in SHARED and kind not in {'org_generic', 'company_generic', 'role_shared'}


def web_url(value) -> str:
    return _web_url(str(value or '').strip())


@lru_cache(maxsize=20_000)
def _web_url(value: str) -> str:
    if not value:
        return ''
    if '://' not in value:
        value = 'https://' + value
    try:
        p = urlsplit(value)
        if p.scheme not in {'http', 'https'} or not p.hostname or p.username or p.password:
            return ''
        return urlunsplit((p.scheme, p.netloc, p.path, p.query, ''))
    except ValueError:
        return ''


REMOVED_FROM_OUTREACH = 'Removed from outreach'


def candidate_status(row: dict) -> str:
    membership = row.get('outreach_list_status')
    if membership in {'Outreach ready', 'Needs review', REMOVED_FROM_OUTREACH}:
        return membership
    quality = contact_readiness(row)
    return 'Outreach ready' if quality == 'Ready' else quality


def contact_readiness(row: dict) -> str:
    """Evidence-based contact quality, independent of list membership labels."""
    from .readiness import quality
    if not row.get('email') and not row.get('suppressed'):
        return 'No email'
    return quality(row)


def changed_contact(previous: dict, incoming: dict) -> dict:
    result = {**previous, **incoming}
    if incoming.get('email', previous.get('email', '')).strip().casefold() != previous.get('email', '').strip().casefold():
        for key in ('verified_at', 'verification_method', 'ownership_evidence', 'source_observed_at', 'email_source_url'):
            result[key] = ''
        result.update(verification_status='not_checked', ownership_status='unknown', email_origin='manual')
        result.update(verification_detail='', email_verification_attempts=[], last_email_verification_attempt={})
    result['email'] = str(result.get('email') or '').strip().casefold()
    return result
