"""One contact-quality policy for admission, display, review and handoff."""
from datetime import datetime, timezone

from .domain import NEGATIVE, POSITIVE, valid_email
from .contact_actions import ROLE_MAILBOXES, individual_mailbox


def timestamp(value):
    try:
        result = datetime.fromisoformat(str(value or '').replace('Z', '+00:00'))
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result
    except (TypeError, ValueError):
        return None


def fresh(value, at=None):
    checked = timestamp(value)
    return bool(checked and 0 <= ((at or datetime.now(timezone.utc)) - checked).total_seconds() <= 30 * 86400)


def issues(row, at=None):
    result = []
    def add(code, text, severity='review'):
        result.append({'code': code, 'reason': text, 'severity': severity})
    address = str(row.get('email') or '').strip()
    kind = str(row.get('email_type') or '').strip().casefold()
    mailbox = str(row.get('mailbox_type') or '').strip().casefold()
    verification = str(row.get('verification_status') or '').strip().casefold()
    if not str(row.get('name') or '').strip() or not str(row.get('organization') or '').strip():
        add('missing_identity', 'Candidate name or organisation is missing.', 'failure')
    if row.get('suppressed') or str(row.get('status') or '').casefold() == 'do not contact':
        add('suppressed', 'Do-not-contact or suppression is recorded.', 'failure')
    if not valid_email(address):
        add('missing_email' if not address else 'invalid_format', 'No valid outreach email is recorded.', 'failure')
    elif address.partition('@')[0].split('+', 1)[0].casefold() in ROLE_MAILBOXES or kind in {'role_shared', 'org_shared', 'shared', 'role'} or mailbox in {'role_shared', 'org_shared', 'organisation_shared'}:
        add('shared_mailbox', 'The outreach address is an explicitly shared or role mailbox.', 'failure')
    elif not individual_mailbox(row):
        add('mailbox_conflict', 'No individual mailbox is recorded; search for an individual address.')
    if verification in NEGATIVE:
        add('negative_verification', 'The outreach email has a negative verification result: ' + verification + '.', 'failure')
    elif verification not in POSITIVE:
        add('verification_needed', 'Individual mailbox verification is required (' + (verification or 'not checked') + ').')
    elif not fresh(row.get('verified_at'), at):
        add('verification_outdated', 'Successful verification has no date, is over 30 days old, or has an invalid date.')
    if row.get('qualification') == 'not_qualified':
        add('not_qualified', 'The candidate is recorded as not qualified.', 'failure')
    elif row.get('qualification') != 'qualified':
        add('qualification_needed', 'Candidate suitability/eligibility needs review.')
    if row.get('focus_review_required'):
        add('focus_review', 'Competition focus-area fit needs evidence or review.')
    if row.get('source_review_required'):
        add('source_review', 'The discovery source needs review.')
    historical = row.get('reconciliation_issues') or []
    identity_hold = row.get('reconciliation_hold') and (not historical or any('ownership' not in str(reason).casefold() for reason in historical))
    if identity_hold:
        add('identity_conflict', 'An identity or historical contact conflict needs review.')
    return result


def quality(row, at=None):
    found = issues(row, at)
    return 'Held' if any(item['severity'] == 'failure' for item in found) else 'Needs review' if found else 'Ready'


def eligible(row, at=None):
    return not issues(row, at)


def admissible(row, at=None):
    """Allow automatic list additions only when there is no recorded failure."""
    return not any(item['severity'] == 'failure' for item in issues(row, at))
