from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from .config import AUDIENCES
from .domain import NEGATIVE, POSITIVE, contact_readiness, personal_email


def fresh(value):
    try:
        checked = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if not checked.tzinfo:
            checked = checked.replace(tzinfo=timezone.utc)
        return 0 <= (datetime.now(timezone.utc) - checked).total_seconds() <= 30 * 86400
    except (ValueError, TypeError):
        return False


def export_row(workspace, row, rank):
    from .provenance import preserve_source
    from .sectors import normalise
    row = normalise(preserve_source(row))
    audience = AUDIENCES[workspace]
    email = row['email'].strip().casefold()
    original = row.get('outreach_original') or {}
    original_address = bool(original.get('contact_id')) and email == str(original.get('email', '')).strip().casefold()
    from .readiness import issues
    quality_issues = issues(row)
    # A person keeps their candidate ID; a different email gets its own tracking ID.
    id = 'S-' + audience[0] + '-' + hashlib.sha256((row['id'] + '|' + email).encode()).hexdigest()[:24]
    from .outreach_sync import sourcing_record
    from .outreach_sync import decode_metadata
    original_evidence = decode_metadata(original.get('source_metadata'))
    baseline = sourcing_record(workspace, original, row['id']) if original_address else {}
    policy_unchanged = original_address and original_evidence.get('sourcing_contact_policy') == 'individual-preferred-no-ownership-v1' and not row.get('reconciliation_hold') and not row.get('source_review_required') and all(row.get(k, '') == baseline.get(k, '') for k in
        ('focus_policy', 'focus_areas', 'focus_review_required', 'qualification', 'qualification_reason', 'ownership_status', 'verification_status', 'verification_method', 'verified_at', 'email_origin', 'team_eligibility', 'eligibility_evidence'))
    if original_address:
        id = original['contact_id']
    blocked = row.get('suppressed') or row.get('verification_status') in NEGATIVE or row.get('status') == 'Do not contact'
    verified = row.get('verification_status') in POSITIVE and fresh(row.get('verified_at'))
    ready = contact_readiness(row) == 'Ready' and personal_email(email)
    tier = 'E' if blocked else 'A' if verified and ready else 'D-P'
    purposes = []
    if tier == 'A':
        if workspace == 'judges':
            purposes = ['judge_interest', 'judge_invitation']
        else:
            purposes = ['eligibility_check']
            if row.get('team_eligibility') in {'organiser_confirmed', 'self_declared'} and row.get('eligibility_evidence'):
                purposes.append('competition_invitation')
    candidate_id = original_evidence.get('candidate_id') or row['id']
    metadata = {**original_evidence, **{k: v for k, v in row.items() if k != 'outreach_original'},
                'candidate_id': candidate_id, 'primary_sector': str(row.get('sector') or '').split(';')[0].strip(),
                'industry': row.get('sector', ''),
                'sourcing_contact_policy': 'individual-preferred-no-ownership-v1', 'ownership_check_required': False}
    result = {'contact_id': id, 'candidate_id': candidate_id, 'previous_contact_id': original.get('contact_id', ''),
            'linked_contact_ids': row.get('outreach_linked_contact_ids', []), 'contact_type': audience,
            'name': row.get('name') or '', 'organization': row.get('organization') or '', 'email': email, 'country': row.get('country', ''),
            'linkedin_url': row.get('linkedin_url', ''), 'source_url': row.get('source_url', ''), 'organization_url': row.get('organization_url', ''),
            'source_rank': rank, 'source_queue': 'Task 1 Ready to invite' if workspace == 'founders' else 'Task 2 Ready to invite',
            'source_eligibility': 'Qualified' if row.get('qualification') == 'qualified' else 'Review',
            'source_contact_quality': contact_readiness(row), 'source_metadata': json.dumps(metadata, ensure_ascii=False),
            'quality_policy': 'outreach-tiers-v3', 'outreach_tier': tier, 'event_year': '2027',
            'allowed_purposes': ';'.join(purposes), 'manual_approval_required': '0', 'import_eligible': '1',
            'mailbox_type': 'person_specific' if personal_email(email) else 'role_shared',
            'verification_status': row.get('verification_status', 'not_checked'), 'verification_method': row.get('verification_method', ''),
            'verified_at': row.get('verified_at', ''), 'ownership_status': row.get('ownership_status', 'unknown'),
            'team_eligibility': row.get('team_eligibility', 'unknown'), 'judge_suitability': row.get('qualification', 'review'),
            'email_origin': row.get('email_origin', ''), 'suppression_status': 'blocked' if blocked else '',
            'status': 'Do not contact' if blocked else 'Not contacted', 'response_status': 'No reply',
            'tier_reason': 'Sourcing evidence reviewed; delivery rules are rechecked in Outreach' if tier == 'A' else 'Contact verification or suitability needs review',
            'source_observed_at': row.get('source_observed_at', ''), 'qualification_reason': row.get('qualification_reason', '')}
    if policy_unchanged:
        # Opening an existing contact in Sourcing must not reclassify its
        # Outreach policy or replace its tracking identity on a round trip.
        fields = ('quality_policy', 'quality_group', 'quality_bucket', 'import_eligible', 'qualification_reason',
                  'mailbox_type', 'verification_status', 'verification_method', 'verified_at', 'ownership_status',
                  'suppression_status', 'freshness_days', 'outreach_tier', 'tier_label', 'tier_reason', 'team_eligibility',
                  'eligibility_basis', 'allowed_purposes', 'manual_approval_required', 'source_observed_at',
                  'mail_domain_status', 'mail_domain_checked_at', 'affiliation_status', 'judge_suitability',
                  'research_contact_type', 'research_contact_reason', 'preparation_metadata', 'source_eligibility', 'source_contact_quality')
        result.update({key: original[key] for key in fields if key in original})
        result['status'] = original.get('status') or result['status']
        result['response_status'] = original.get('response_status') or result['response_status']
        if blocked:
            result.update(status='Do not contact', suppression_status='blocked', outreach_tier='E', allowed_purposes='')
    if quality_issues:
        result.update(manual_approval_required='1', allowed_purposes='',
                      outreach_tier='E' if blocked else 'D-P',
                      tier_reason=' '.join(item['reason'] for item in quality_issues),
                      source_contact_quality='Held' if any(item['severity'] == 'failure' for item in quality_issues) else 'Needs review')
        if original_address:
            result.update(status='Do not contact' if blocked else row.get('status') or original.get('status') or result['status'],
                          response_status=row.get('response_status') or original.get('response_status') or result['response_status'])
            # Keep the reviewed list membership and its existing canonical
            # classification while conflicting legacy tags are investigated.
            if not any(item['severity'] == 'failure' for item in quality_issues):
                result['mailbox_type'] = original.get('mailbox_type') or result['mailbox_type']
    if original_address:
        result.update(status='Do not contact' if blocked else row.get('status') or original.get('status') or result['status'],
                      response_status=row.get('response_status') or original.get('response_status') or result['response_status'])
    return result
