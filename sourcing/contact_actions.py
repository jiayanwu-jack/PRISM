"""Ordered contact actions and shared mailbox eligibility rules."""
from .domain import personal_email, SHARED

CONTACT_ACTIONS = ('Search email', 'Infer email', 'Verify email')
PROFILE_ACTIONS = ('Profile research', 'Eligibility & experience', 'Judge category')
ACTION_ICONS = {'Profile research': 'person_search', 'Eligibility & experience': 'school', 'Judge category': 'category',
                'Search email': 'search', 'Infer email': 'auto_fix_high', 'Verify email': 'verified'}
ROLE_MAILBOXES = SHARED | {'ceo', 'president', 'director', 'dean', 'chair', 'secretary', 'recruitment',
                  'partnerships', 'communications', 'general', 'contactus'}
SHARED_TYPES = {'generic', 'shared', 'role', 'company', 'org_shared', 'org_generic', 'company_generic', 'role_shared',
                'company_email', 'founder_role', 'organization', 'organisation', 'organisation_shared'}
MAILBOX_FIELDS = ('email', 'email_type', 'mailbox_type', 'email_origin', 'email_source_url', 'contact_source_url', 'source_observed_at',
                  'ownership_status', 'ownership_evidence', 'verification_status', 'verified_at',
                  'verification_method', 'verification_detail', 'email_verification_attempts', 'last_email_verification_attempt', 'inference_pattern', 'contact_evidence')


def ordered_actions(actions):
    supported = PROFILE_ACTIONS + CONTACT_ACTIONS
    if not isinstance(actions, (list, tuple)) or not actions or any(action not in supported for action in actions):
        raise ValueError('Select at least one supported enrichment action.')
    return [action for action in supported if action in actions]


def individual_mailbox(person):
    address = str(person.get('email') or '').strip()
    kind = str(person.get('email_type') or '').casefold()
    mailbox = str(person.get('mailbox_type') or '').casefold()
    if (not personal_email(address) or address.partition('@')[0].split('+', 1)[0].casefold() in ROLE_MAILBOXES
            or mailbox in SHARED_TYPES or kind in {'shared', 'role', 'role_shared', 'org_shared'}):
        return False
    # Canonical individual classification supersedes legacy generic tags, as
    # Outreach already does. Role addresses above never inherit this override.
    return mailbox in {'person_specific', 'private_person_specific', 'personal', 'individual'} or kind not in SHARED_TYPES


def eligible(person, action):
    if action in PROFILE_ACTIONS or action == 'Search email':
        return True
    return not individual_mailbox(person) if action == 'Infer email' else individual_mailbox(person)


def preserve_mailbox(previous, result, action):
    # An unsuccessful search must not erase an existing individual address:
    # it still belongs in the final verification stage.
    if action == 'Search email' and individual_mailbox(previous) and not individual_mailbox(result):
        result = dict(result)
        for field in MAILBOX_FIELDS:
            if field in previous:
                result[field] = previous[field]
            else:
                result.pop(field, None)
    return result
