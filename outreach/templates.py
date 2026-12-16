"""Message templates and safe placeholder rendering."""

from __future__ import annotations

from collections import defaultdict

from .default_templates import DOCUMENT_INVITATIONS


MESSAGE_TEMPLATES = {
    "Founder eligibility check": {
        "audience":"Founder",
        "subject":"LKYGBPC 2027 — team eligibility enquiry for {organization}",
        "body":"Dear {first_name},\n\nWe are contacting startup teams about the Lee Kuan Yew Global Business Plan Competition in 2027. Could you let us know whether your team includes a current student or a recent graduate, and provide their institution and graduation month/year?\n\nThis is an eligibility enquiry, not confirmation that the team qualifies. The organiser will confirm the applicable 2027 eligibility dates before an invitation to enter. Please let us know if you prefer not to receive further messages.\n\nKind regards,\nLKYGBPC Team",
    },
    "Judge interest check": {
        "audience":"Judge",
        "subject":"LKYGBPC 2027 — judging interest enquiry",
        "body":"Dear {first_name},\n\nWe are exploring potential judges for the Lee Kuan Yew Global Business Plan Competition in 2027. Would you be interested in learning about the judging role? If so, please share your current role at {organization} and relevant areas of experience.\n\nThis is an initial interest enquiry, not a confirmed appointment. Please let us know if you prefer not to receive further messages.\n\nKind regards,\nLKYGBPC Team",
    },
    "Organisation referral": {
        "audience":"Any",
        "subject":"LKYGBPC 2027 — referral enquiry to {organization}",
        "body":"Dear {organization} team,\n\nWe are seeking introductions to relevant startup founders and potential judges for the Lee Kuan Yew Global Business Plan Competition in 2027. Could you forward this enquiry to the appropriate colleague, or advise how to request an introduction?\n\nThis message is addressed to your organisation, not to an assumed owner of this shared mailbox. Please let us know if you prefer not to receive further messages.\n\nKind regards,\nLKYGBPC Team",
    },
    "Founder invitation": {
        "audience": "Founder",
        **DOCUMENT_INVITATIONS["Founder"],
    },
    "Judge invitation": {
        "audience": "Judge",
        **DOCUMENT_INVITATIONS["Judge"],
    },
    "Returning judge invitation": {
        "audience": "Judge",
        **DOCUMENT_INVITATIONS["Returning judge"],
    },
    "Follow-up": {
        "audience": "Any",
        "subject": "Follow-up: LKYGBPC 2027 invitation",
        "body": (
            "Dear {first_name},\n\n"
            "I am following up on our LKYGBPC invitation. Please let us know if you "
            "are interested or if we can provide further information.\n\n"
            "Kind regards,\nLKYGBPC Team"
        ),
    },
}

for _audience, _target in (("Founder", "startup teams that may qualify for the competition"), ("Judge", "professionals with relevant experience who may be interested in judging")):
    MESSAGE_TEMPLATES[f"{_audience} organisation referral"] = {
        "audience":_audience,
        "subject":"LKYGBPC 2027 — referral enquiry to {organization}",
        "body":"Dear {organization} team,\n\nWe are seeking introductions to " + _target + " for the Lee Kuan Yew Global Business Plan Competition in 2027. Could you forward this enquiry to the appropriate colleague, or advise how to request an introduction?\n\nThis message is addressed to your organisation, not to an assumed owner of this shared mailbox. Please let us know if you prefer not to receive further messages.\n\nKind regards,\nLKYGBPC Team",
    }


class SafeValues(defaultdict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def first_name(name: str) -> str:
    parts = str(name or "").strip().split()
    return parts[0] if parts else "there"


def render_template(text: str, contact: dict) -> str:
    values = SafeValues(str)
    values.update({key: "" if value is None else str(value) for key, value in contact.items()})
    from sourcing.domain import name_parts
    from sourcing.outreach_sync import decode_metadata
    metadata = decode_metadata(contact.get("source_metadata"))
    first, _ = name_parts({**metadata, **contact})
    values["first_name"] = first or first_name(values.get("name", ""))
    return str(text).format_map(values)
