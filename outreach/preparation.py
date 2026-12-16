"""Offline, conservative preparation of sourcing data for outreach.

No network calls or source/database writes. Evidence is joined to the current
judge pool only. Previous judges are never read by this module.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .links import safe_web_url

POLICY_VERSION = "outreach-preparation-v1"
POSITIVE = {"provider_verified", "smtp_verified"}
NEGATIVE = {"invalid", "rejected", "no_mail_service", "disposable"}
ATTRIBUTION_WARNINGS = {"ownership_rejected", "domain_mismatch"}
ROLE_LOCALS = {
    "accounts", "admin", "billing", "business", "careers", "communications",
    "contact", "contactus", "customer", "customerservice", "enquiries", "enquiry",
    "general", "hello", "help", "hr", "info", "inquiries", "inquiry", "legal",
    "mail", "marketing", "media", "office", "orders", "partnership", "partnerships",
    "press", "privacy", "pr", "sales", "security", "service", "support", "team",
    "events", "reception", "tto", "licensing", "innovation", "investorrelations",
}
UNSUITABLE_LOCALS = {"noreply", "no-reply", "no_reply", "donotreply", "privacy", "security", "billing", "support", "jobs", "careers", "hr", "press", "media"}
FREE_DOMAINS = {"gmail.com", "hotmail.com", "outlook.com", "live.com", "yahoo.com", "icloud.com", "proton.me", "protonmail.com", "qq.com", "163.com"}
BASE_COLUMNS = ["contact_id", "candidate_id", "contact_type", "name", "organization", "country", "email", "status", "response_status", "linkedin_url", "source_url", "organization_url"]
QUALITY_COLUMNS = ["quality_policy", "quality_group", "quality_bucket", "import_eligible", "qualification_reason", "email_origin", "mailbox_type", "verification_status", "verification_method", "verified_at", "verification_fresh", "ownership_status", "ownership_evidence", "email_source_url", "review_status", "suppression_status", "prepared_as_of", "freshness_days", "candidate_source_id", "candidate_source_row", "source_file", "original_email", "alternative_emails", "related_candidate_ids", "related_candidate_names", "verification_history", "attribution_history"]
EXPORT_COLUMNS = BASE_COLUMNS + QUALITY_COLUMNS
DECISION_COLUMNS = ["candidate_id", "email", "decision", "ownership_confirmed", "inferred_approved", "reviewed_by", "reviewed_at", "reason"]


def clean_email(value: object) -> str:
    """Do not strip valid +, -, or _ local-part characters or split multi-email cells."""
    return str(value or "").strip().casefold()


def valid_email(value: object) -> bool:
    address = clean_email(value)
    if len(address) > 320 or not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,}", address):
        return False
    local, domain = address.rsplit("@", 1)
    return len(local) <= 64 and not local.startswith(".") and not local.endswith(".") and ".." not in address and all(label and not label.startswith("-") and not label.endswith("-") for label in domain.split("."))


def norm_name(value: object) -> str:
    text = str(value or "").strip()
    text = re.sub(r"^\s*(?:mr|mrs|ms|miss|mdm|madam)\.?\s+|^\s*(?:นางสาว|นาง|นาย)\s*", "", text, flags=re.I)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"^(dr|prof|professor|a/prof|assoc prof|mr|mrs|ms|mdm)\.?\s+", "", text.strip(), flags=re.I)
    return re.sub(r"\s+", " ", "".join(c for c in text.casefold() if c.isalnum() or c.isspace())).strip()


def norm_org(value: object) -> str:
    # Matches Task 2's saved contact key. Never use name-only fuzzy joins.
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", str(value or "").lower())).strip()


def identity(row: dict) -> tuple[str, str]:
    return norm_name(row.get("name")), norm_org(row.get("organization"))


def canonical_status(value: object) -> str:
    value = str(value or "").strip().casefold()
    return "provider_verified" if value == "valid" else value


def checked_date(value: object) -> date | None:
    try:
        stamp = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(timezone.utc).date()
    except ValueError:
        return None


def fresh(value: object, as_of: date, days: int) -> bool:
    stamp = checked_date(value)
    return stamp is not None and 0 <= (as_of - stamp).days <= days


def yes(value: object) -> bool:
    return str(value or "").strip().casefold() in {"1", "true", "yes", "y"}


def read_csv(path: Path, *, required: bool = False) -> list[dict]:
    if not path.exists():
        if required:
            raise FileNotFoundError(path)
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return [{key: str(value or "").strip() for key, value in row.items() if key} for row in csv.DictReader(handle)]


def load_local_history(path: Path, as_of: date, days: int) -> tuple[list[dict], set[str]]:
    """Read local tracking only; never read mailbox tokens or connect to Cloud SQL."""
    if not path.exists():
        return [], set()
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as connection:
        connection.row_factory = sqlite3.Row
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "contacts" not in tables:
            return [], set()
        rows = [dict(row) for row in connection.execute("SELECT contact_id, contact_type, name, organization, email, status, response_status, active FROM contacts")]
        blocked = {clean_email(row["email"]) for row in rows if row["status"] == "Do not contact"}
        if "messages" in tables:
            for row in connection.execute("SELECT recipient_email, error_message FROM messages WHERE status='Failed'"):
                if re.search(r"550[ -]5\.1\.1|user unknown|mailbox (?:does not exist|not found)|invalid recipient", row[1] or "", re.I):
                    blocked.add(clean_email(row[0]))
        if "replies" in tables:
            replies = defaultdict(list)
            for row in connection.execute("SELECT contact_id, from_email, received_at FROM replies"):
                if fresh(row[2], as_of, days):
                    replies[(row[0], clean_email(row[1]))].append(str(row[2]))
            for row in rows:
                row["recent_reply_at"] = max(replies.get((row["contact_id"], clean_email(row["email"])), []), default="")
        return rows, blocked


def inferred(row: dict) -> bool:
    origin = row.get("email_origin") or row.get("origin", "")
    return origin in {"email_permutation", "free_pattern_inference", "provider_email_finder", "hunter_finder"} or "permutat" in row.get("provider", "") or row.get("email_type") in {"founder_inferred", "founder_permutated", "personal_review"}


def evidence_owns(row: dict, candidate: dict) -> bool:
    """Only explicit ownership or exact-name evidence, not a name-shaped mailbox."""
    if row.get("ownership_confidence", "").casefold() in {"high", "profile-section"}:
        return True
    body = norm_name(row.get("evidence", ""))
    name = norm_name(candidate.get("name"))
    return bool(name and len(name.split()) >= 2 and f" {name} " in f" {body} " and clean_email(candidate.get("email")) in row.get("evidence", "").casefold() and safe_web_url(row.get("source_url") or row.get("email_source_url")) and row.get("email_type") in {"personal", "founder_named"} and not inferred(row))


def select_verification(rows: list[dict], as_of: date, days: int) -> tuple[dict, list[str]]:
    checks = [row for row in rows if canonical_status(row.get("verification_status"))]
    negative = [row for row in checks if canonical_status(row.get("verification_status")) in NEGATIVE]
    if negative:
        return negative[-1], ["negative_verification_record"]
    positive = [row for row in checks if canonical_status(row.get("verification_status")) in POSITIVE]
    recent = [row for row in positive if fresh(row.get("verified_at"), as_of, days)]
    if recent:
        return max(recent, key=lambda row: str(row.get("verified_at", ""))), []
    if positive:
        selected = max(positive, key=lambda row: str(row.get("verified_at", "")))
        return selected, ["verification_date_missing" if not selected.get("verified_at") else "verification_stale_or_invalid_date"]
    selected = max(checks, key=lambda row: str(row.get("verified_at", "")), default={})
    return selected, ["mailbox_not_confirmed"]


def prepare_contacts(founders: list[dict], judge_pool: list[dict], found: list[dict], evidence: list[dict], verification: list[dict], *, as_of: date, freshness_days: int = 30, history: list[dict] | None = None, blocked_emails: set[str] | None = None, decisions: list[dict] | None = None, organization_urls: dict | None = None) -> tuple[list[dict], list[dict], dict]:
    if not 1 <= freshness_days <= 365:
        raise ValueError("freshness_days must be between 1 and 365")
    blocked_emails = blocked_emails or set()
    history = history or []
    organization_urls = organization_urls or {}
    pairs, checks, alternatives = defaultdict(list), defaultdict(list), defaultdict(set)
    for row in found + evidence:
        address = clean_email(row.get("email"))
        if address:
            pairs[(*identity(row), address)].append(row)
            alternatives[identity(row)].add(address)
    # Attribution warnings describe ownership, not global mailbox deliverability.
    for row in found + evidence + verification:
        address = clean_email(row.get("email"))
        if address and canonical_status(row.get("verification_status")) not in ATTRIBUTION_WARNINGS:
            checks[address].append(row)
    founder_checks = defaultdict(list)
    for row in founders:
        founder_checks[clean_email(row.get("email"))].append(row)
    decision_map = {}
    for row in decisions or []:
        key = (row.get("candidate_id", ""), clean_email(row.get("email")))
        if key in decision_map:
            raise ValueError("Duplicate candidate/email review decisions")
        decision_map[key] = row
    prepared = []
    for audience, source in (("Founder", founders), ("Judge", judge_pool)):
        for number, raw in enumerate(source, 2):
            name = raw.get("founder_name", "") if audience == "Founder" else raw.get("name", "")
            org = raw.get("startup_name", "") if audience == "Founder" else raw.get("organization", "")
            candidate = {"name":name, "organization":org, "email":clean_email(raw.get("email"))}
            address = candidate["email"]
            digest = hashlib.sha256(json.dumps([audience, *identity(candidate)], ensure_ascii=False).encode()).hexdigest()[:18]
            candidate_id = f"{'F' if audience == 'Founder' else 'J'}-PREP-{digest}"
            linked = [raw] if audience == "Founder" else pairs.get((*identity(candidate), address), [])
            matched_history = [row for row in history if row.get("contact_type")==audience and identity(row)==identity(candidate) and clean_email(row.get("email"))==address]
            tracking_conflict = len({(row.get("status"),row.get("response_status")) for row in matched_history})>1
            matched_history.sort(key=lambda row:(not row.get("active",True),row.get("contact_id","")))
            old = matched_history[0] if matched_history and not tracking_conflict else {}
            decision = decision_map.get((candidate_id,address), {})
            review_approved = decision.get("decision")=="approve" and decision.get("reviewed_by") and checked_date(decision.get("reviewed_at")) is not None and checked_date(decision["reviewed_at"]) <= as_of and decision.get("reason")
            owns = any(evidence_owns(row, candidate) for row in linked) or bool(review_approved and yes(decision.get("ownership_confirmed")))
            recent_reply = bool(old.get("recent_reply_at")) and fresh(old["recent_reply_at"], as_of, freshness_days)
            owns = owns or recent_reply
            mailbox_types = {row.get("email_type", "") for row in linked}
            role = bool(mailbox_types & {"generic","company_generic","org_generic"}) or address.partition("@")[0] in ROLE_LOCALS
            is_inferred = any(inferred(row) for row in linked)
            check_rows = founder_checks[address] if audience == "Founder" else checks.get(address, [])
            checked, reasons = select_verification(check_rows, as_of, freshness_days)
            reasons = list(reasons)
            bucket = "review"
            if recent_reply and "negative_verification_record" not in reasons:
                reasons = []
            if not address:
                reasons = ["missing_email"]
                bucket = "excluded"
            elif not valid_email(address):
                reasons = ["malformed_email_cell"]
                bucket = "excluded"
            elif not name or not org:
                reasons.append("missing_candidate_identity")
            if address in blocked_emails or any(yes(raw.get(field)) for field in ("unsubscribed","do_not_contact","suppressed","hard_bounce")) or raw.get("status")=="Do not contact":
                reasons.append("suppressed_or_hard_bounced")
                bucket = "excluded"
            if "negative_verification_record" in reasons:
                bucket = "excluded"
            if address.partition("@")[0] in UNSUITABLE_LOCALS:
                reasons.append("unsuitable_mailbox_purpose")
                bucket = "excluded"
            warnings = [row for row in linked if canonical_status(row.get("verification_status")) in ATTRIBUTION_WARNINGS]
            if warnings:
                reasons.append("ownership_or_domain_rejected")
                bucket = "excluded"
            if decision.get("decision")=="reject" or raw.get("review_status")=="reject":
                reasons.append("review_rejected")
                bucket = "excluded"
            review_flag = any(yes(row.get("review_required")) or row.get("review_status") in {"needs_review","needs_verification"} for row in linked)
            if review_flag and not review_approved:
                reasons.append("review_required")
            if is_inferred and not (review_approved and yes(decision.get("inferred_approved")) and owns):
                reasons.append("inferred_address_requires_approval")
            if not role and not owns:
                reasons.append("ownership_not_established")
            if not linked and audience=="Judge":
                reasons.append("person_email_evidence_missing")
            alternative_rows = [row for key,records in pairs.items() if key[:2]==identity(candidate) and key[2]!=address for row in records]
            unresolved_alternatives = [row for row in alternative_rows if canonical_status(row.get("verification_status")) not in NEGATIVE | ATTRIBUTION_WARNINGS and row.get("email_type") not in {"org_generic","company_generic","generic"}]
            if audience=="Judge" and unresolved_alternatives and not review_approved:
                reasons.append("alternative_address_requires_reconciliation")
            if tracking_conflict:
                reasons.append("ambiguous_existing_tracking_identity")
            if old.get("status") in {"Invited","Accepted","Confirmed","Declined","Rejected","Needs follow-up"}:
                reasons.append("existing_outreach_requires_followup_not_new_invitation")
            if old and not old.get("active", True):
                reasons.append("inactive_existing_contact")
            if role and not reasons:
                bucket = "routing"
            elif not reasons:
                bucket = "ready"
            if not address:
                reasons = ["missing_email"]
            elif not valid_email(address):
                reasons = ["malformed_email_cell"]
            origin = next((row.get("email_origin") or row.get("origin") for row in linked if row.get("email_origin") or row.get("origin")), "unknown")
            group = "Confirmed contact" if recent_reply else "Verified contact" if bucket=="ready" else "Organisation routing" if bucket=="routing" else "Excluded" if bucket=="excluded" else "Needs preparation"
            prepared.append({
                **{column:"" for column in EXPORT_COLUMNS}, **candidate,
                "contact_id":old.get("contact_id") or candidate_id, "candidate_id":candidate_id, "contact_type":audience,
                "country":raw.get("country", ""), "status":old.get("status") or "Not contacted", "response_status":old.get("response_status") or "No reply",
                "linkedin_url":safe_web_url(raw.get("linkedin_url")), "source_url":safe_web_url(raw.get("source_url")),
                "organization_url":safe_web_url(raw.get("website") or raw.get("organization_url"), allow_bare_domain=True) or organization_urls.get(norm_org(org), ""),
                "quality_policy":POLICY_VERSION, "quality_group":group, "quality_bucket":bucket, "import_eligible":"1" if bucket=="ready" else "0",
                "qualification_reason":"; ".join(dict.fromkeys(reasons)) or ("recent_successful_correspondence" if recent_reply else "fresh_mailbox_check_and_ownership_evidence" if bucket=="ready" else "fresh_shared_inbox_check_use_organisation_template"),
                "email_origin":origin, "mailbox_type":"role_shared" if role else "private_person_specific" if address.partition("@")[2] in FREE_DOMAINS else "person_specific" if mailbox_types & {"personal","founder_named"} or owns else "unknown",
                "verification_status":"recent_correspondence" if recent_reply and not reasons else canonical_status(checked.get("verification_status")), "verified_at":old.get("recent_reply_at", "") if recent_reply and not reasons else checked.get("verified_at", ""),
                "verification_method":"reply_tracking" if recent_reply and not reasons else checked.get("method") or checked.get("verification_origin") or checked.get("verification_provider", ""), "verification_fresh":"1" if recent_reply or fresh(checked.get("verified_at"),as_of,freshness_days) and canonical_status(checked.get("verification_status")) in POSITIVE else "0",
                "ownership_status":"confirmed" if owns else "organisation_routing" if role else "unknown", "ownership_evidence":"review_decision" if review_approved and yes(decision.get("ownership_confirmed")) else "recent_reply" if recent_reply else "explicit_saved_profile_evidence" if owns else "",
                "email_source_url":next((safe_web_url(row.get("email_source_url") or row.get("source_url")) for row in linked if safe_web_url(row.get("email_source_url") or row.get("source_url"))), ""),
                "review_status":"approved" if review_approved else "required" if bucket=="review" else "not_required", "suppression_status":"blocked" if address in blocked_emails else "checked_local_history",
                "prepared_as_of":as_of.isoformat(), "freshness_days":str(freshness_days), "candidate_source_id":raw.get("founder_id", ""), "candidate_source_row":str(number),
                "source_file":"Task 1 founders.csv" if audience=="Founder" else "Task 2 candidates_input.csv", "original_email":raw.get("email", ""),
                "alternative_emails":json.dumps(sorted(alternatives.get(identity(candidate),set())-{address})) if audience=="Judge" else "[]",
                "verification_history":json.dumps([{key:row.get(key, "") for key in ["verification_status","verified_at","verification_origin","method"]} for row in check_rows if row.get("verification_status")], ensure_ascii=False),
                "attribution_history":json.dumps([{key:row.get(key, "") for key in ["email","email_type","email_origin","source_url","evidence","ownership_confidence","review_required","review_reason","verification_status"]} for row in linked + alternative_rows], ensure_ascii=False),
            })
    # Shared inboxes remain traceable; ambiguous personal addresses never become ready.
    groups = defaultdict(list)
    for row in prepared:
        if row["email"]:
            groups[row["email"]].append(row)
    duplicate_records = []
    for address, rows in groups.items():
        ids = sorted({row["candidate_id"] for row in rows})
        names = sorted({row["name"] for row in rows})
        audiences = {row["contact_type"] for row in rows if row["quality_bucket"]!="excluded"}
        active_ids = {row["candidate_id"] for row in rows if row["quality_bucket"]!="excluded"}
        for row in rows:
            row["related_candidate_ids"] = json.dumps(ids)
            row["related_candidate_names"] = json.dumps(names, ensure_ascii=False)
            if len(audiences)>1 or len(active_ids)>1 and row["mailbox_type"]!="role_shared":
                if row["quality_bucket"]!="excluded":
                    row.update(quality_bucket="review", quality_group="Needs preparation", import_eligible="0")
                row["qualification_reason"] += "; shared_address_identity_requires_review"
        eligible = [row for row in rows if row["quality_bucket"] in {"ready","routing"}]
        for audience in audiences:
            same = [row for row in eligible if row["contact_type"]==audience]
            same.sort(key=lambda row:(row["candidate_id"],int(row["candidate_source_row"])))
            for duplicate in same[1:]:
                duplicate.update(quality_bucket="excluded", quality_group="Excluded", import_eligible="0")
                duplicate["qualification_reason"] += "; duplicate_delivery_address"
        if len(rows)>1:
            duplicate_records.append({"email":address,"candidate_ids":json.dumps(ids),"names":json.dumps(names,ensure_ascii=False),"source_rows":str(len(rows))})
    summary = {"policy":POLICY_VERSION,"as_of":as_of.isoformat(),"freshness_days":freshness_days,"previous_judges_included":False,"source_rows":{"Founder":len(founders),"Judge":len(judge_pool)},"buckets":{audience:dict(Counter(row["quality_bucket"] for row in prepared if row["contact_type"]==audience)) for audience in ("Founder","Judge")},"reason_counts":dict(Counter(reason.strip() for row in prepared for reason in row["qualification_reason"].split(";") if reason.strip())),"shared_address_groups":len(duplicate_records)}
    return prepared, duplicate_records, summary


def prepared_contact_is_eligible(row: dict, as_of: date | None = None) -> bool:
    """Recheck prepared imports on today's date, not the old export date."""
    if row.get("quality_policy") != POLICY_VERSION:
        return False
    as_of = as_of or datetime.now(timezone.utc).date()
    try:
        days = int(row.get("freshness_days", "30"))
    except (ValueError,TypeError):
        return False
    return bool(1 <= days <= 365 and row.get("quality_bucket")=="ready" and str(row.get("import_eligible"))=="1" and row.get("ownership_status")=="confirmed" and canonical_status(row.get("verification_status")) in POSITIVE | {"recent_correspondence"} and fresh(row.get("verified_at"),as_of,days) and valid_email(row.get("email")) and row.get("suppression_status")!="blocked" and row.get("mailbox_type") in {"person_specific","private_person_specific"})
