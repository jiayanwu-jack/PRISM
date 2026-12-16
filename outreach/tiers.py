"""Contact quality and campaign permission are separate, auditable decisions.

No web, mailbox, database or source writes occur in this module. Public-source
observation dates are never substituted for mailbox verification dates.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from urllib.parse import urlsplit

from .preparation import (
    EXPORT_COLUMNS, NEGATIVE, POSITIVE, clean_email,
    canonical_status, fresh, inferred, norm_name, norm_org,
    prepared_contact_is_eligible, safe_web_url, valid_email, yes, ROLE_LOCALS,
    UNSUITABLE_LOCALS,
)

EVENT_YEAR = 2027
TIER_POLICY = "outreach-tiers-v3"
TIER_POLICIES = {TIER_POLICY, "outreach-tiers-v2"}
BASE_TIERS = {
    "A": "Verified personal contact",
    "B": "Published personal contact",
    "C": "Organisation contact",
    "D": "Needs information",
    "E": "Blocked",
}
TIERS = {
    "A": BASE_TIERS["A"], "B": BASE_TIERS["B"], "C": BASE_TIERS["C"],
    "D-P": "Personal-address candidates — needs review",
    "D-O": "Organisation-only contact — needs review",
    "D-U": "Address type unclear — needs review",
    "F": "No email — contact research",
    "E": BASE_TIERS["E"],
}
TIER_FIELDS = [
    "outreach_tier", "tier_label", "tier_reason", "event_year",
    "team_eligibility", "eligibility_basis", "allowed_purposes",
    "manual_approval_required", "source_observed_at", "mail_domain_status",
    "mail_domain_checked_at", "affiliation_status", "judge_suitability",
    "research_contact_type", "research_contact_reason",
]
TIER_EXPORT_COLUMNS = EXPORT_COLUMNS + TIER_FIELDS
PURPOSES = {
    "competition_invitation": "Competition invitation",
    "eligibility_check": "Team eligibility check",
    "judge_invitation": "Judge invitation",
    "judge_interest": "Judge interest check",
    "organisation_referral": "Organisation referral request",
}
PUBLIC_ORIGINS = {"page", "page_extract", "website", "search_result_page", "published"}
SOFT_REASONS = {
    "mailbox_not_confirmed", "verification_date_missing",
    "verification_stale_or_invalid_date", "ownership_not_established",
    "person_email_evidence_missing", "review_required",
    "alternative_address_requires_reconciliation",
    "fresh_mailbox_check_and_ownership_evidence", "recent_successful_correspondence",
    "fresh_shared_inbox_check_use_organisation_template",
}
HARD_REASONS = {
    "suppressed_or_hard_bounced", "negative_verification_record",
    "unsuitable_mailbox_purpose", "ownership_or_domain_rejected",
    "review_rejected", "malformed_email_cell", "duplicate_delivery_address",
}


def metadata(row: dict) -> dict:
    result = dict(row)
    try:
        saved = json.loads(str(row.get("preparation_metadata") or "{}"))
        if isinstance(saved, dict):
            # Stored columns (especially live suppression/status) take precedence.
            result = {**row, **saved, **{k: v for k, v in row.items() if v is not None and v != ""}}
    except (ValueError, TypeError):
        pass
    return result


def ownership_check_required(row: dict) -> bool:
    """Honor Sourcing's explicit user-selected policy without inventing proof."""
    try:
        source = json.loads(str(row.get('source_metadata') or '{}'))
    except (ValueError, TypeError):
        source = {}
    return not (isinstance(source, dict)
        and source.get('sourcing_contact_policy') == 'individual-preferred-no-ownership-v1'
        and source.get('ownership_check_required') is False)


def tier_code(row: dict) -> str:
    row = metadata(row)
    if row.get("status") == "Do not contact" or row.get("suppression_status") == "blocked":
        return "E"
    code = row.get("outreach_tier")
    if row.get("quality_policy") in TIER_POLICIES and code in {*TIERS, "D"}:
        return research_tier(row)[0] if code in {"D", "D-P", "D-O", "D-U", "F"} else code
    if row.get("quality_policy") == "outreach-preparation-v1":
        return "A" if prepared_contact_is_eligible(row) else "E" if row.get("quality_bucket") == "excluded" and row.get("email") else research_tier(row)[0]
    # Raw or legacy preloads do not inherit sending permission from email syntax.
    return research_tier(row)[0]


def research_tier(row: dict) -> tuple[str, str]:
    """Classify research routes, never certify ownership or sending eligibility.

    Personal includes corporate/institutional person-specific address candidates.
    Unknown addresses do not become personal simply because they use Gmail or MX.
    An unverified personal alternative is a research lead, not a replacement email.
    """
    address = clean_email(row.get("email"))
    if not address:
        return "F", "No email supplied; obtain a nominated contact"
    if not valid_email(address):
        return "E", "Malformed current email"
    try:
        proofs = json.loads(str(row.get("attribution_history") or "[]"))
        alternatives = json.loads(str(row.get("alternative_emails") or "[]"))
    except (ValueError, TypeError):
        proofs, alternatives = [], []
    proofs = [p for p in proofs if isinstance(p, dict)] if isinstance(proofs, list) else []
    alternatives = alternatives if isinstance(alternatives, list) else []
    def kind(candidate: str, *, current: bool = False) -> str:
        linked = [p for p in proofs if clean_email(p.get("email")) == candidate]
        if any(canonical_status(p.get("verification_status")) in NEGATIVE or p.get("review_reason") in {"ownership_rejected", "domain_mismatch"} for p in linked):
            return "unusable"
        local = candidate.partition("@")[0]
        if local in UNSUITABLE_LOCALS:
            return "unusable"
        types = {p.get("email_type") for p in linked}
        if current:
            types.add(row.get("email_type"))
        if local in ROLE_LOCALS | {"founder", "founders"} or current and row.get("mailbox_type") == "role_shared" or types & {"org_generic", "company_generic", "generic"}:
            return "organisation"
        if current and (row.get("mailbox_type") in {"person_specific", "private_person_specific"} or inferred(row)) or types & {"personal", "founder_named", "personal_review", "proximity", "founder_inferred", "founder_permutated"}:
            return "personal"
        return "unknown"
    current_kind = kind(address, current=True)
    personal_alternative = any(valid_email(a) and clean_email(a) != address and kind(clean_email(a)) == "personal" for a in alternatives if isinstance(a, str))
    if current_kind == "personal":
        return "D-P", ("Person-specific address candidate; verification or suitability still requires review" if not ownership_check_required(row)
                       else "Person-specific address candidate; ownership and reliability still require review")
    if personal_alternative:
        return "D-P", "Personal alternative available; reconcile it with the current address before outreach"
    if current_kind == "organisation":
        return "D-O", "Only an organisation/shared route is identified; no personal-address candidate is established"
    return "D-U", "Current address exists but person-specific versus organisation attribution is unresolved"


def normalise_tier_row(row: dict) -> dict:
    """Upgrade v2 labels without replacing addresses, evidence, dates or status."""
    row = metadata(row)
    if row.get("quality_policy") not in TIER_POLICIES:
        return row
    code = tier_code(row)
    if code not in TIERS:
        return row
    row.update(quality_policy=TIER_POLICY, outreach_tier=code, tier_label=TIERS[code], quality_group=TIERS[code])
    if code.startswith("D-") or code == "F":
        _, reason = research_tier(row)
        row.update(research_contact_type={"D-P":"personal_candidate", "D-O":"organisation_only", "D-U":"unclassified", "F":"no_email"}[code], research_contact_reason=reason,
                   quality_bucket="research" if code == "F" else "review", allowed_purposes="", manual_approval_required="0")
    elif code == "E":
        row.update(allowed_purposes="", quality_bucket="excluded")
    return row


def tier_counts(records: list[dict]) -> dict[str, int]:
    counts = Counter(tier_code(row) for row in records)
    return {code: counts.get(code, 0) for code in TIERS}


def importable(row: dict, audience: str) -> bool:
    return bool(row.get("quality_policy") in TIER_POLICIES
                and row.get("outreach_tier") in {*TIERS, "D"}
                and row.get("contact_type") == audience
                and str(row.get("event_year")) == str(EVENT_YEAR)
                and row.get("name") and row.get("candidate_id"))


def send_permission(row: dict, purpose: str, *, manual_approved: bool = False,
                    as_of: date | None = None) -> tuple[bool, str]:
    """Recheck permission at draft creation and delivery, not only at import."""
    row = metadata(row)
    as_of = as_of or datetime.now(timezone.utc).date()
    if row.get("active") is False or row.get("status") == "Do not contact" or row.get("suppression_status") == "blocked":
        return False, "Inactive, opted out or suppressed"
    if any(yes(row.get(field)) for field in ("hard_bounce", "do_not_contact", "unsubscribed")):
        return False, "Opt-out or hard bounce"
    if not valid_email(row.get("email")):
        return False, "No valid email address"
    if canonical_status(row.get("verification_status")) in NEGATIVE:
        return False, "Negative mailbox verification"
    if row.get("quality_policy") not in TIER_POLICIES:
        return False, "Import a tiered, reviewed record before outreach"
    if str(row.get("event_year")) != str(EVENT_YEAR):
        return False, "Wrong competition year"
    code = tier_code(row)
    if code not in {"A", "B", "C"}:
        return False, "Contact evidence still needs information or is blocked"
    allowed = str(row.get("allowed_purposes") or "").split(";")
    if purpose not in allowed:
        return False, "Campaign purpose is not permitted for this contact"
    if purpose == "competition_invitation" and row.get("team_eligibility") not in {"organiser_confirmed", "self_declared"}:
        return False, "Team eligibility is not confirmed or declared for 2027"
    if code == "A":
        if (ownership_check_required(row) and row.get("ownership_status") != "confirmed") or row.get("mailbox_type") not in {"person_specific", "private_person_specific"}:
            return False, "Person/email ownership missing"
        if canonical_status(row.get("verification_status")) not in POSITIVE | {"recent_correspondence"} or not fresh(row.get("verified_at"), as_of, 30):
            return False, "Mailbox check must be renewed (30-day window)"
    else:
        if not fresh(row.get("source_observed_at"), as_of, 30):
            return False, "Published source must be rechecked (30-day window)"
        if row.get("mail_domain_status") != "mx_present_unverified_mailbox" or not fresh(row.get("mail_domain_checked_at"), as_of, 30):
            return False, "A current mail-domain check is needed"
        if code == "B" and ((ownership_check_required(row) and row.get("ownership_status") != "confirmed") or row.get("affiliation_status") != "supported"):
            return False, "Published personal contact or affiliation not supported"
        if code == "C" and (row.get("mailbox_type") != "role_shared" or purpose != "organisation_referral"):
            return False, "Shared inboxes only support organisation referral requests"
        if not manual_approved:
            return False, "Approve this controlled, small-volume batch first"
    return True, "Permitted"


def same_domain(left: str, right: str) -> bool:
    left, right = left.lower().removeprefix("www."), right.lower().removeprefix("www.")
    return bool(left and right and (left == right or left.endswith("." + right) or right.endswith("." + left)))


def authoritative_public_proof(proof: dict, row: dict) -> bool:
    url = safe_web_url(proof.get("email_source_url") or proof.get("source_url"))
    host = urlsplit(url).hostname or ""
    domain = clean_email(row.get("email")).partition("@")[2]
    org_host = urlsplit(safe_web_url(row.get("organization_url"))).hostname or ""
    body = str(proof.get("evidence") or proof.get("contact_evidence") or "").casefold()
    # Evidence must associate the full name with this exact address locally,
    # not merely have a staff name somewhere and a generic footer address.
    normalized = norm_name(body)
    name_at = normalized.find(norm_name(row.get("name")))
    email_at = normalized.find(norm_name(row.get("email")))
    nearby = name_at >= 0 and email_at >= 0 and abs(name_at - email_at) <= 300
    return bool(url and not inferred(proof)
                and (proof.get("email_origin") or proof.get("origin")) in PUBLIC_ORIGINS
                and (same_domain(host, domain) or same_domain(host, org_host))
                and clean_email(row.get("email")) in body
                and nearby
                and proof.get("email_type") in {"personal", "founder_named", "proximity"})


def classify_contacts(records: list[dict], founders: list[dict], judge_pool: list[dict],
                      *, as_of: date, reviews: list[dict] = (), dns: dict | None = None) -> list[dict]:
    """Reclassify the full pool; retain previously rejected person/email evidence."""
    dns = dns or {}
    # Propagate declarations within a stable team identity, not merely a common
    # startup name. The person receiving mail may be a different team member.
    def team_key(raw: dict):
        stable = str(raw.get("team_id") or raw.get("startup_id") or "").strip()
        if stable:
            return ("id", stable)
        domain = str(raw.get("official_domain") or "").strip().lower()
        return ("domain", norm_org(raw.get("startup_name")), domain) if domain else None
    declarations = defaultdict(list)
    for raw in founders:
        if str(raw.get("eligibility_event_year")) == str(EVENT_YEAR) and raw.get("team_eligibility") in {"self_declared", "organiser_confirmed", "ineligible"} and raw.get("eligibility_evidence"):
            key = team_key(raw)
            if key:
                declarations[key].append(raw)
    review_map = {(r["candidate_id"], clean_email(r["email"]), str(r["candidate_source_row"])): r for r in reviews}
    output = []
    for original in records:
        row = {**original, **{field: "" for field in TIER_FIELDS}}
        raw_list = founders if row["contact_type"] == "Founder" else judge_pool
        raw = raw_list[int(row["candidate_source_row"]) - 2]
        review = review_map.get((row["candidate_id"], row["email"], row["candidate_source_row"]), {})
        # All joined public-review inputs also require exact displayed identity.
        if review and (review["name"] != row["name"] or review["organization"] != row["organization"]):
            raise ValueError("Public review identity no longer matches the source")
        if review.get("recommended_organization_url"):
            row["organization_url"] = safe_web_url(review["recommended_organization_url"])
        reasons = {r.strip() for r in row["qualification_reason"].split(";")}
        mail = dns.get(row["email"].partition("@")[2], {})
        row.update(event_year=str(EVENT_YEAR), team_eligibility="unknown", eligibility_basis="No 2027 team declaration or organiser confirmation",
                   mail_domain_status=mail.get("status", "not_checked"), mail_domain_checked_at=mail.get("checked_at", ""),
                   affiliation_status="unknown", judge_suitability="unknown", source_observed_at="")
        # Only event-specific, structured declarations establish eligibility.
        # Legacy 'qualified' and old student labels are preserved, not certified.
        if row["contact_type"] == "Founder" and str(raw.get("eligibility_event_year")) == str(EVENT_YEAR):
            declared = str(raw.get("team_eligibility") or "")
            if declared in {"self_declared", "organiser_confirmed", "ineligible"} and raw.get("eligibility_evidence"):
                row.update(team_eligibility=declared, eligibility_basis=raw["eligibility_evidence"])
        if row["contact_type"] == "Founder":
            team = declarations.get(team_key(raw), [])
            states = {entry["team_eligibility"] for entry in team}
            if "ineligible" in states and states - {"ineligible"}:
                row.update(team_eligibility="unknown",eligibility_basis="Conflicting 2027 team declarations; reconcile before inviting")
            elif team:
                chosen = next((entry for entry in team if entry["team_eligibility"] == "organiser_confirmed"),team[0])
                row.update(team_eligibility=chosen["team_eligibility"],eligibility_basis=chosen["eligibility_evidence"])
        public_review = review.get("ownership_research") in {"supported", "owner_only"} or review.get("email_quality_cleared") == "1" or review.get("decision_category") == "Ownership supported; fresh verification required"
        if public_review:
            row.update(ownership_status="confirmed", ownership_evidence="dated_public_review",
                       affiliation_status="supported", source_observed_at=review.get("reviewed_at", ""),
                       email_source_url=(json.loads(review.get("public_sources") or "[]") or [row.get("email_source_url", "")])[0])
        histories = json.loads(row.get("attribution_history") or "[]")
        if row["contact_type"] == "Founder":
            # Canonical Task 1 uses origin/contact_evidence, not the judge
            # export's email_origin/evidence names. Preserve both correctly.
            histories.append({**raw, "name":row["name"], "organization":row["organization"],
                              "email_origin":raw.get("origin", ""), "evidence":raw.get("contact_evidence", "")})
        # Source capture metadata is populated only after fetching the exact
        # source and validating the saved person/email or organisation address.
        capture = raw.get("_source_capture", {})
        if capture.get("supported"):
            histories.append({**capture, "name":row["name"], "email":row["email"],
                              "email_type":"org_generic" if capture.get("role") else "personal",
                              "email_origin":"page"})
            row["attribution_history"] = json.dumps(histories, ensure_ascii=False)
        published = any(authoritative_public_proof(proof, row) for proof in histories)
        if published:
            row.update(ownership_status="confirmed", ownership_evidence="exact_published_person_email",
                       affiliation_status="supported")
            # Use genuine saved capture dates; preparation itself is not recapture.
            dates = [p.get("source_observed_at") or p.get("observed_at") or p.get("retrieved_at") for p in histories if authoritative_public_proof(p, row)]
            row["source_observed_at"] = max((d for d in dates if d), default=raw.get("source_observed_at", ""))
        raw_role = row["mailbox_type"] == "role_shared" or row["email"].partition("@")[0] in {"founders", "founder", "admin", "team"}
        if review.get("reviewed_mailbox_type") == "organisation_shared":
            raw_role = True
        role_public = False
        for proof in histories:
            source = safe_web_url(proof.get("email_source_url") or proof.get("source_url"))
            host = urlsplit(source).hostname or ""
            domain = row["email"].partition("@")[2]
            origin = proof.get("email_origin") or proof.get("origin")
            # Published role extraction from the actual organisation site. A directory
            # or name-pattern guess cannot qualify as an organisation contact.
            if raw_role and origin in PUBLIC_ORIGINS and same_domain(host, domain) and not inferred(proof):
                role_public = True
                row["email_source_url"] = source
                row["source_observed_at"] = proof.get("source_observed_at") or raw.get("source_observed_at", "") or row["source_observed_at"]
        if role_public:
            row.update(mailbox_type="role_shared", ownership_status="organisation_routing")
        hard = reasons & HARD_REASONS
        category = review.get("decision_category", "")
        if category.startswith("Reject ") or category in {"No current mail service", "Duplicate source record"}:
            hard.add(category)
        if mail.get("status") == "no_mail_service" and fresh(mail.get("checked_at"), as_of, 30):
            hard.add("No current mail service")
        if row.get("status") == "Do not contact" or row.get("suppression_status") == "blocked":
            hard.add("suppressed_or_hard_bounced")
        if hard:
            code, reason = "E", "; ".join(sorted(hard))
        elif not row["email"]:
            code, reason = "D", "Missing email; obtain a nominated contact"
        elif not valid_email(row["email"]):
            code, reason = "E", "Malformed email"
        else:
            remaining = reasons - SOFT_REASONS
            if public_review:
                remaining.discard("shared_address_identity_requires_review")
                remaining.discard("inferred_address_requires_approval")
            verified = canonical_status(row["verification_status"]) in POSITIVE | {"recent_correspondence"} and fresh(row.get("verified_at"), as_of, 30)
            if not remaining and row["ownership_status"] == "confirmed" and verified and not raw_role:
                code, reason = "A", "Confirmed person/address ownership and fresh positive mailbox check"
            elif not remaining and not raw_role and (published or public_review) and fresh(row["source_observed_at"], as_of, 30) and mail.get("status") == "mx_present_unverified_mailbox":
                code, reason = "B", "Exact published person/address and supported affiliation; mailbox not verified"
            elif role_public and not (remaining - {"shared_address_identity_requires_review", "inferred_address_requires_approval"}) and fresh(row["source_observed_at"], as_of, 30) and mail.get("status") == "mx_present_unverified_mailbox":
                code, reason = "C", "Published organisation inbox; one organisation-addressed referral only"
            else:
                code, reason = "D", "; ".join(sorted(remaining)) or "Recheck source, affiliation and mail domain before controlled outreach"
        # Source suitability is not inferred from email quality.
        if row["contact_type"] == "Judge":
            qualified = str(raw.get("judge_suitability") or "")
            row["judge_suitability"] = "supported" if qualified == "supported" and raw.get("suitability_evidence") else "unknown"
        purposes = []
        if code in {"A", "B"}:
            if row["contact_type"] == "Founder":
                purposes = ["competition_invitation"] if row["team_eligibility"] in {"self_declared", "organiser_confirmed"} else ["eligibility_check"] if row["team_eligibility"] == "unknown" else []
            else:
                purposes = ["judge_invitation"] if row["judge_suitability"] == "supported" else ["judge_interest"]
        elif code == "C":
            purposes = ["organisation_referral"]
        row.update(quality_policy=TIER_POLICY, outreach_tier=code, tier_label=BASE_TIERS[code], tier_reason=reason,
                   quality_group=BASE_TIERS[code], quality_bucket={"A":"ready", "B":"published", "C":"routing", "D":"review", "E":"excluded"}[code],
                   import_eligible="1", allowed_purposes=";".join(purposes), manual_approval_required="1" if code in {"B", "C"} else "0")
        output.append(row)
    # One delivery address per batch/pool. Reject duplicate associations without
    # losing the complete original candidate list. A known reviewed owner wins.
    by_email = defaultdict(list)
    for row in output:
        if row["email"]:
            by_email[row["email"]].append(row)
    for rows in by_email.values():
        usable = [r for r in rows if r["outreach_tier"] in {"A", "B", "C"}]
        personal = [r for r in usable if r["outreach_tier"] in {"A", "B"}]
        if len({(norm_name(r["name"]), norm_org(r["organization"])) for r in personal}) > 1:
            for r in personal:
                r.update(outreach_tier="D", tier_label=BASE_TIERS["D"], quality_group=BASE_TIERS["D"], quality_bucket="review", allowed_purposes="", tier_reason="Conflicting person/email ownership")
            usable = [r for r in usable if r["outreach_tier"] == "C"]
        for r in sorted(usable, key=lambda r:(r["outreach_tier"], int(r["candidate_source_row"]))) [1:]:
            r.update(outreach_tier="E", tier_label=TIERS["E"], quality_group=TIERS["E"], quality_bucket="excluded", allowed_purposes="", tier_reason="Duplicate delivery address; use the retained contact")
    routed_organisations = set()
    for row in output:
        if row["outreach_tier"] != "C":
            continue
        key = (row["contact_type"],norm_org(row["organization"]))
        if key in routed_organisations:
            row.update(outreach_tier="E",tier_label=TIERS["E"],quality_group=TIERS["E"],quality_bucket="excluded",allowed_purposes="",tier_reason="Duplicate organisation referral; use the retained route")
        routed_organisations.add(key)
    # Retain every source row without allowing repeated source IDs to overwrite
    # the stronger first record on import. The public-review join has already run.
    seen_ids = set()
    for row in output:
        if row["contact_id"] in seen_ids:
            row["contact_id"] = row["candidate_id"][:25] + "-" + row["candidate_source_row"].zfill(4)
            row["candidate_id"] = row["contact_id"]
        seen_ids.add(row["contact_id"])
    return [normalise_tier_row(row) for row in output]
