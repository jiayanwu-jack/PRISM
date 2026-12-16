"""Classify organisation inboxes for recipient previews and legacy imports."""
from __future__ import annotations

import json

from .preparation import ROLE_LOCALS, UNSUITABLE_LOCALS

ORGANISATION_TYPES = {'org_generic', 'company_generic', 'generic', 'company',
                      'company_email', 'founder_role', 'organization', 'organisation',
                      'role_shared', 'organisation_shared'}
SHARED_LOCALS = ROLE_LOCALS | UNSUITABLE_LOCALS | {'founder', 'founders', 'corpsec', 'webmaster'}


def organization_email(row: dict) -> bool:
    email = str(row.get('email') or '').strip().casefold()
    if not email or '@' not in email:
        return False
    try:
        metadata = json.loads(str(row.get('source_metadata') or '{}'))
    except (ValueError, TypeError):
        metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    if email.partition('@')[0] in SHARED_LOCALS:
        return True
    def classification(source):
        types = {str(source.get(field) or '').strip().casefold()
                 for field in ('email_type', 'mailbox_type')}
        lists = {str(source.get(field) or '').strip().casefold()
                 for field in ('source_email_list', 'email_list')}
        return bool(types & ORGANISATION_TYPES or lists & {'organization emails', 'organisation emails'})
    if classification(row):
        return True
    # Current canonical classification supersedes outdated raw source labels
    # (Task 1 previously stored company_generic on named individual addresses).
    if row.get('mailbox_type') in {'person_specific', 'private_person_specific'} or row.get('source_email_list') == 'Individual emails':
        return False
    return classification(metadata)
