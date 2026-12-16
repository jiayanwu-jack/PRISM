"""Human-readable email provenance and verification, kept as separate facts."""
from __future__ import annotations

import json

from .tiers import metadata


IJP_ROSTER_ORIGIN = 'ijp_roster'
IJP_ROSTER_LABEL = 'IJP roster'
MANUAL_INPUT_ORIGIN = 'manual_input'
MANUAL_INPUT_LABEL = 'Manual input'

SOURCE_EXPLANATIONS = {
    IJP_ROSTER_LABEL: 'The address is listed for this person in the completed 12th LKYGBPC IJP roster.',
    MANUAL_INPUT_LABEL: 'A PRISM user entered this email address by hand.',
    'Published': 'Found on a public webpage, directory or roster. This describes the source of the address; mailbox verification is a separate check.',
    'Provider': 'Supplied by an email-finding provider, such as Hunter or Apollo. Finding an address does not by itself verify the mailbox.',
    'Inferred': 'Suggested from a name and an organisation\'s email pattern. The address may not exist or belong to this person; review its evidence and verification.',
    'Source unrecorded': 'No recognised source for this address is recorded. This does not establish whether the mailbox is valid.',
}
VERIFICATION_EXPLANATIONS = {
    'Manually verified': 'Recorded when a candidate is added by hand. Use Profile enrichment to check mailbox deliverability.',
    'Not checked': 'No completed mailbox verification result is recorded for this address.',
    'Inconclusive': 'A check was attempted but could not confirm or reject the mailbox, for example because SMTP was blocked or timed out. This is not a verified result.',
    'SMTP verified': 'SMTP accepted this recipient and rejected a random recipient. This is a positive mailbox check, not a guarantee of delivery or proof that the address belongs to this person.',
    'Provider verified': 'A verification provider reported the address as deliverable. Review the method and check date; this does not by itself prove ownership.',
    'Domain valid': 'The domain can receive email, but the individual mailbox has not been confirmed.',
    'Invalid': 'The address is malformed or a provider reported it as undeliverable. It needs correction before outreach.',
    'Rejected': 'The mail server explicitly rejected this recipient as nonexistent. This is a negative mailbox result.',
    'No mail service': 'The email domain does not exist, has no mail route, or explicitly declines email.',
    'Verification failed': 'The verification process failed technically. It did not establish whether the mailbox is valid; inspect the saved check details.',
    'Recent correspondence': 'A recent reply was recorded from this address. This is correspondence evidence; review its date and the current contact-readiness requirements.',
    'Webmail': 'The address uses a public email service, such as Gmail or Outlook. This describes the address type and does not verify the mailbox.',
    'Disposable': 'The address uses a temporary or disposable email service. PRISM treats this as a blocking risk result.',
    'Ownership rejected': 'The address was determined not to belong to the intended person. This attribution problem blocks outreach.',
    'Domain mismatch': 'The email domain does not match the expected affiliation. Ownership or affiliation needs review before outreach.',
}


def email_value_tooltips(source, verification, raw_status=''):
    """Explain displayed values without changing their stored classifications."""
    raw_status = str(raw_status or '').strip().casefold()
    source_tip = SOURCE_EXPLANATIONS.get(source, 'Recorded email source: ' + source + '. Mailbox verification is a separate check.') if source else ''
    verification_tip = VERIFICATION_EXPLANATIONS.get(verification,
        'Recorded verification classification: ' + verification + '. Review the saved method, date and evidence before treating it as verified.') if verification else ''
    if verification == 'Domain valid':
        if raw_status == 'accept_all':
            verification_tip = 'Catch-all domain: the server accepts arbitrary recipient addresses. This specific mailbox remains unconfirmed.'
        elif raw_status == 'mx_valid':
            verification_tip = 'A mail route exists for the domain (MX/DNS). The individual mailbox has not been confirmed.'
        elif raw_status == 'mx_valid_unverified':
            verification_tip = 'A mail route exists, but this mailbox is unconfirmed. The SMTP or catch-all check was not conclusive.'
    elif verification == 'Provider verified' and raw_status == 'valid':
        verification_tip = 'Legacy valid result, displayed as Provider verified. The code alone does not identify the verification method; review the saved method and date.'
    elif verification == 'Verified' and source == IJP_ROSTER_LABEL:
        verification_tip = 'The address matches the completed 12th LKYGBPC IJP roster. Mailbox deliverability is a separate check.'
    elif 'university roster verified' in verification.casefold():
        verification_tip = 'Legacy university-roster/source evidence. A roster listing does not confirm that the mailbox accepts email.'
    return {'reliability_source': source_tip, 'reliability_verification': verification_tip,
            'reliability': '\n'.join(text for text in (source_tip, verification_tip) if text)}


def source_evidence(row: dict) -> dict:
    try:
        source = json.loads(row.get("source_metadata") or "{}")
    except (ValueError, TypeError):
        source = {}
    return source if isinstance(source, dict) else {}


def verification_code(row, evidence=None):
    evidence = evidence if evidence is not None else {**metadata(row), **source_evidence(row)}
    canonical = evidence.get('sourcing_contact_policy') == 'individual-preferred-no-ownership-v1'
    return str((row.get('verification_status') if canonical and 'verification_status' in row else
        evidence.get('verification') or evidence.get('verification_status')) or '').strip().casefold()


def email_reliability(row: dict, evidence=None) -> tuple[str, str]:
    evidence = evidence if evidence is not None else {**metadata(row), **source_evidence(row)}
    origin = str(evidence.get("email_origin") or evidence.get("origin") or "").strip().casefold()
    provider = str(evidence.get("provider") or "").strip().casefold()
    kind = str(evidence.get("email_type") or "").casefold()
    source_url = str(evidence.get("contact_source_url") or evidence.get("email_source_url") or evidence.get("source_url") or "").casefold()
    generated = (origin in {"email_permutation", "free_pattern_inference", "inferred", "pattern_inference"}
                 or "permutat" in provider or kind in {"founder_inferred", "founder_permutated"}
                 or bool(evidence.get("inference_pattern")))
    supplied = (origin in {"provider_email_finder", "provider_domain_search", "hunter", "hunter_finder", "apollo", "apollo_people"}
                or provider in {"hunter", "hunter_finder", "apollo", "apollo_people"}
                or source_url.startswith(("hunter://", "apollo://")))
    published = (origin in {"page", "page_extract", "website", "published", "search", "search_snippet", "search_result_page", "sgdi"}
                 or source_url.startswith(("http://", "https://")))
    source = "Inferred" if generated else "Provider" if supplied else "Published" if published else "Source unrecorded"
    if origin == IJP_ROSTER_ORIGIN:
        source = IJP_ROSTER_LABEL
    elif origin == MANUAL_INPUT_ORIGIN:
        source = MANUAL_INPUT_LABEL
    status = verification_code(row, evidence)
    labels = {
        "valid": "Provider verified", "provider_verified": "Provider verified",
        "smtp_verified": "SMTP verified", "accept_all": "Domain valid",
        "mx_valid": "Domain valid", "mx_valid_unverified": "Domain valid",
        "invalid": "Invalid", "rejected": "Rejected", "disposable": "Disposable",
        "no_mail_service": "No mail service", "webmail": "Webmail",
        "verification_failed": "Verification failed", "recent_correspondence": "Recent correspondence",
        "": "Not checked", "unknown": "Inconclusive", "unverified": "Not checked", "not_checked": "Not checked",
    }
    return source, labels.get(status, status.replace("_", " ").capitalize())
