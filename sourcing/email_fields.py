"""Email source and verification chosen in imports, manual entry and Edit candidate."""
from __future__ import annotations

from outreach.reliability import IJP_ROSTER_ORIGIN, MANUAL_INPUT_LABEL, MANUAL_INPUT_ORIGIN

from .domain import norm, now

MANUAL_VERIFIED = 'Manually verified'
DEFAULT_SOURCE, DEFAULT_VERIFICATION = MANUAL_INPUT_LABEL, MANUAL_VERIFIED
SOURCES = {MANUAL_INPUT_LABEL: MANUAL_INPUT_ORIGIN, 'Published': 'published', 'Provider': 'provider_email_finder',
           'Inferred': 'inferred', 'IJP roster': IJP_ROSTER_ORIGIN, 'Source unrecorded': 'manual'}
VERIFICATIONS = {MANUAL_VERIFIED: 'manually_verified', 'Not checked': 'not_checked',
                 'Provider verified': 'provider_verified', 'SMTP verified': 'smtp_verified', 'Domain valid': 'mx_valid',
                 'Inconclusive': 'unknown', 'Invalid': 'invalid', 'Rejected': 'rejected'}
# Older files say "Verified" for addresses an organiser confirmed, such as the IJP roster.
VERIFICATION_ALIASES = {**{norm(label): label for label in VERIFICATIONS}, 'verified': MANUAL_VERIFIED,
                        'manual': MANUAL_VERIFIED, 'unchecked': 'Not checked', 'unverified': 'Not checked'}


def verification_label(value):
    """Read an import value. Blank means not supplied; anything unknown is an error."""
    text = norm(value)
    if not text:
        return ''
    if text not in VERIFICATION_ALIASES:
        raise ValueError('Email verification must be one of: ' + ', '.join(VERIFICATIONS) + '.')
    return VERIFICATION_ALIASES[text]


def verification_fields(label, *, method):
    """Stored fields for a chosen verification label."""
    code = VERIFICATIONS[label]
    fields = {'verification_status': code, 'verification_detail': ''}
    if code == 'not_checked':
        fields.update(verification_method='', verified_at='')
    else:
        fields.update(verification_method='manual' if code == 'manually_verified' else method, verified_at=now())
    return fields
