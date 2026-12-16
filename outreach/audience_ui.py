"""Reusable, audience-locked Streamlit sections for founders and judges."""

from __future__ import annotations

import secrets
import hashlib
from datetime import datetime, timezone
from html import escape

import pandas as pd
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError
from prism.dialogs import managed_dialog, close as close_dialog, closed as dialog_closed, opened as dialog_opened
from prism.access import actor as current_actor
from prism.table_controls import search_input

from .config import (INVITED_FILTER_HELP, OUTREACH_STATUSES, OUTREACH_STATUS_HELP, outreach_filter_statuses,
                     outreach_status_label, stored_outreach_status)
from .contact_table import GRID_FIELDS, is_past_judge, judge_category_filter_label, render_contact_table
from .database import EMAIL_PATTERN, create_campaign, get_contacts, filter_contact_frame, get_contacts_by_ids, record_message, update_contact_status
from .mailto import mailto_url
from .outlook_batch import render_outlook_actions
from .mailbox_policy import organization_email
from .database import blocked_delivery_addresses
from .templates import render_template
from .state import DEFAULT_SENDER_EMAIL, DEFAULT_DELIVERY_METHOD, DELIVERY_METHODS
from .template_library import list_message_templates
from sourcing.outreach_sync import QUEUES

QUEUE_NAME = QUEUES['founders']
TASK2_QUEUE_NAME = QUEUES['judges']

AUTO_JUDGE_TEMPLATE = 'auto:judge_history'
JUDGE_INVITATION_TEMPLATES = {False: 'Judge invitation', True: 'Returning judge invitation'}
EMPTY_TEMPLATE = {'subject': '', 'body': ''}

def _prefix(contact_type: str) -> str:
    return contact_type.casefold()


def status_edit_versions(frame, selected_ids, previous):
    """Keep the versions first displayed for this selection across form reruns."""
    from prism.collaboration import stamp
    current = {str(row['contact_id']): stamp(row.get('updated_at')) for row in frame.to_dict('records')}
    return {cid: previous.get(cid, current.get(cid)) for cid in selected_ids}


def _plural(contact_type: str) -> str:
    return "founders" if contact_type == "Founder" else "judges"


def selected_status_notice(engine, contact_type: str, contact_ids: list[str]) -> str:
    """Describe selected contacts that already have an invitation outcome."""

    selected = get_contacts_by_ids(engine, contact_ids, contact_type)
    parts = []
    for status in ("Invited", "Accepted", "Declined", "Closed by team"):
        count = int(selected["status"].eq(stored_outreach_status(status)).sum()) if not selected.empty else 0
        if count:
            parts.append(f"{status} ({count:,})")
    if not parts:
        return ""
    if len(parts) == 1:
        detail = parts[0]
    elif len(parts) == 2:
        detail = " and ".join(parts)
    else:
        detail = ", ".join(parts[:-1]) + f", and {parts[-1]}"
    return f"Selected contacts include {detail}."


def _show_section(contact_type: str, section: str) -> None:
    st.session_state[f"{_prefix(contact_type)}_workspace_tab"] = section
    st.session_state.screen = {'Contacts': 'Outreach contacts', 'Summary': 'Overview'}.get(section, section)
    if section == 'Templates':
        st.session_state.screen = 'Send emails'
        workspace = 'founders' if contact_type == 'Founder' else 'judges'
        st.session_state['prism:email_view:' + workspace] = 'Templates'


def _prepare_invitation(contact_type: str, selected_ids: list[str]) -> None:
    prefix = _prefix(contact_type)
    st.session_state[f"{prefix}_selected_contact_ids"] = list(selected_ids)
    st.session_state[f"{prefix}_send_recipient_ids"] = list(selected_ids)
    st.session_state[f"{prefix}_send_step"] = "Recipients"
    st.session_state[f"{prefix}_message_overrides"] = {}
    st.session_state.pop(f"{prefix}_template_reset_request", None)
    st.session_state.pop(f"{prefix}_outlook_campaign", None)
    if contact_type == 'Judge':
        st.session_state.pop(f'{prefix}_campaign_draft', None)
        st.session_state.pop(f'{prefix}_template', None)
    st.session_state[f"{prefix}_workspace_tab"] = "Send emails"
    st.session_state[f"prism:email_view:{_plural(contact_type)}"] = "Prepare emails"
    st.session_state.screen = "Send emails"


def _request_prepare_invitation(engine, contact_type: str, selected_ids: list[str]) -> None:
    """Ask before preparing another invitation for a previously decided contact."""

    prefix = _prefix(contact_type)
    notice = selected_status_notice(engine, contact_type, selected_ids)
    if notice:
        dialog_opened()
        st.session_state[f"{prefix}_prepare_status_notice"] = {
            "selected_ids": list(selected_ids), "notice": notice,
        }
    else:
        _prepare_invitation(contact_type, selected_ids)


def _dismiss_prepare_status_notice() -> None:
    removed = []
    for prefix in ("founder", "judge"):
        removed.append(st.session_state.pop(f"{prefix}_prepare_status_notice", None))
    if any(value is not None for value in removed):
        dialog_closed()


@managed_dialog("Selected contacts already have an invitation status", on_dismiss=_dismiss_prepare_status_notice)
def _confirm_prepare_status_notice(contact_type: str) -> None:
    prefix = _prefix(contact_type)
    request = st.session_state.get(f"{prefix}_prepare_status_notice")
    if not request:
        return
    st.warning(request["notice"], icon=":material/info:")
    st.caption("Proceed only if you intend to prepare an invitation for these contacts.")
    with st.container(horizontal=True, horizontal_alignment="distribute"):
        if st.button("Cancel", key=f"{prefix}_prepare_status_cancel"):
            close_dialog()
            return
        if st.button("Proceed", type="primary", key=f"{prefix}_prepare_status_proceed"):
            selected_ids = list(request["selected_ids"])
            _dismiss_prepare_status_notice()
            _prepare_invitation(contact_type, selected_ids)
            st.rerun()


def render_contacts_tab(engine, contact_type: str, *, on_remove=None, on_edit=None, added_at_by_candidate=None,
                        export_slot=None) -> None:
    prefix = _prefix(contact_type)
    plural = _plural(contact_type)
    queue_name = QUEUE_NAME if contact_type == "Founder" else TASK2_QUEUE_NAME
    total = get_contacts(engine, contact_type, source_queue=queue_name, fields=GRID_FIELDS)
    filter_defaults = {f"{prefix}_contacts_search": "", f"{prefix}_contacts_status": "All",
                       f"{prefix}_contacts_country": "All countries/regions"}
    columns = st.columns([2.2, 1.2, 1.2, 1.5, 1.2] if contact_type == 'Judge' else [2.2, 1.2, 1.2],
                         vertical_alignment='bottom', gap='small')
    search_column, status_column, country_column = columns[:3]
    with search_column:
        search_text = search_input(
            "Search contacts", placeholder="Name, organisation, country/region, or email",
            key=f"{prefix}_contacts_search",
            persist_state="session",
        )
    with status_column:
        status = st.selectbox("Outreach status", ["All", "Not invited", *OUTREACH_STATUSES], key=f"{prefix}_contacts_status",
                              help=INVITED_FILTER_HELP + '\n\n' + OUTREACH_STATUS_HELP, persist_state="session")
    with country_column:
        country = st.selectbox(
            "Country/region", ["All countries/regions", *sorted(total["country"].dropna().unique())],
            key=f"{prefix}_contacts_country",
            persist_state="session",
        )
    if contact_type == "Judge":
        filter_defaults.update({f"{prefix}_contacts_category": "All categories", f"{prefix}_contacts_history": "All judges"})
        categories = {row['contact_id']: judge_category_filter_label(row) for row in total.to_dict('records')}
        with columns[3]:
            category = st.selectbox(
                "Judge category", ["All categories", *sorted(set(categories.values()) - {""})],
                key=f"{prefix}_contacts_category", persist_state="session",
            )
        with columns[4]:
            judge_history = st.selectbox(
                'Judge history', ['All judges', 'New judges', 'Past judges'],
                key=f'{prefix}_contacts_history', persist_state='session',
                help='Past judges have a recorded IJP roster match or previous judge source. New judges have no such record.',
            )
    frame = filter_contact_frame(total, search_text=search_text)
    if status != "All":
        matched_statuses = outreach_filter_statuses("" if status == "Not invited" else status)
        statuses = [outreach_status_label(row.status, row.suppression_status) for row in frame.itertuples()]
        frame = frame.loc[[label in matched_statuses for label in statuses]].reset_index(drop=True)
    if country != "All countries/regions":
        frame = frame[frame["country"].eq(country)].reset_index(drop=True)
    if contact_type == "Judge":
        if category != "All categories":
            frame = frame[frame['contact_id'].map(categories).eq(category)].reset_index(drop=True)
        if judge_history != 'All judges':
            past = judge_history == 'Past judges'
            matches = {row['contact_id'] for row in frame.to_dict('records') if is_past_judge(row) == past}
            frame = frame[frame['contact_id'].isin(matches)].reset_index(drop=True)
    selected_ids = render_contact_table(frame, key=f"{prefix}_contact_table", contact_type=contact_type,
                                        filter_defaults=filter_defaults, added_at_by_candidate=added_at_by_candidate,
                                        export_slot=export_slot)
    st.session_state[f'{prefix}_selected_contact_ids'] = list(selected_ids)
    version_key = prefix + ':status_versions'
    st.session_state[version_key] = status_edit_versions(frame, selected_ids, st.session_state.get(version_key, {}))
    with st.bottom.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        st.caption(f"{len(frame):,} of {len(total):,} {plural} · {len(selected_ids):,} {plural} selected")
        if on_edit is not None:
            st.button('Edit', icon=':material/edit:', disabled=not selected_ids,
                key=f'{prefix}_edit_profiles:{st.session_state.get("search_action_revision", 0)}', on_click=on_edit, args=(selected_ids,),
                help='Edit the selected candidate’s profile, contact details, eligibility evidence and review notes. Changes also update Candidates pool.')
        if on_remove is not None:
            st.button('Remove from outreach', icon=':material/playlist_remove:',
                disabled=not selected_ids, key=f'{prefix}_remove_from_outreach:{st.session_state.get("search_action_revision", 0)}',
                on_click=on_remove, args=(selected_ids,),
                help='Review and confirm removing the selected contacts from this list. Pool records and correspondence history are retained.')
        st.button(
            "Prepare invitation", icon=":material/arrow_forward:", type="primary",
            key=f"{prefix}_prepare_invitation", on_click=_request_prepare_invitation,
            args=(engine, contact_type, selected_ids), disabled=not selected_ids,
            help='Review recipients and prepare an invitation for the selected contacts.',
        )
        with st.popover(
            "Update status", icon=":material/edit:",
            key=f"{prefix}_update_status_popover", disabled=not selected_ids,
            help='Change the invitation status of the selected contacts.',
        ):
            new_status = st.selectbox(
                "New outreach status", OUTREACH_STATUSES, key=f"{prefix}_status_update",
                index=None, placeholder="Select outreach status", help=OUTREACH_STATUS_HELP,
                disabled=not selected_ids, persist_state="session",
            )
            apply_status = st.button(
                "Apply status", icon=":material/check:", key=f"{prefix}_apply_status",
                disabled=not selected_ids or new_status is None,
                help='Save the chosen status for the selected contacts.',
            )
            if apply_status and selected_ids and new_status is not None:
                try:
                    update_contact_status(engine, selected_ids, new_status, contact_type,
                        expected_versions=st.session_state[version_key])
                except ValueError as exc:
                    st.error(str(exc))
                except SQLAlchemyError:
                    st.error('The outreach status could not be saved. Please try again.')
                else:
                    st.session_state.pop(version_key, None)
                    st.session_state['prism:tracking_dirty:' + _plural(contact_type)] = True
                    st.toast(f"Updated {len(selected_ids):,} {plural}.")
                    st.rerun()
    if selected_ids:
        recipients, exclusions = recipient_selection(engine, contact_type, selected_ids)
        if not exclusions.empty:
            st.caption(
                f"{len(recipients):,} recipient(s) will be prepared from this selection. "
                f"{len(exclusions):,} contact(s) will be explained on the recipient list."
            )
    st.caption("**Email reliability legend**")
    st.caption(
        "**Email source (badge under the address):** :green-badge[Provider] — supplied by an email data service; "
        ":blue-badge[Published] — found on a public webpage; "
        ":orange-badge[Inferred] — generated from a name and domain pattern; "
        "**Source unrecorded** — no source recorded."
    )
    st.caption(
        "**Email verification (column):** :green-badge[Provider verified] — verified by the provider; "
        ":green-badge[SMTP verified] — checked with the mail server; "
        ":orange-badge[Domain valid] — domain checks passed, individual mailbox unconfirmed; "
        "**Not checked** — no verification recorded."
    )
    if st.session_state.get(f"{prefix}_prepare_status_notice"):
        _confirm_prepare_status_notice(contact_type)


def recipient_selection(engine, contact_type: str, contact_ids: list[str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Revalidate a selection and explain every contact omitted from delivery.

    Each address can receive one invitation in a batch. The first selected
    contact keeps that address, preserving the user's selection order.
    """

    requested_ids = list(dict.fromkeys(str(contact_id).strip() for contact_id in contact_ids if str(contact_id).strip()))
    frame = get_contacts_by_ids(engine, requested_ids, contact_type)
    by_id = {str(row["contact_id"]): row for row in frame.to_dict("records")}
    blocked = blocked_delivery_addresses(engine)
    recipients: list[dict] = []
    exclusions: list[dict[str, str]] = []
    first_contact_by_email: dict[str, dict] = {}
    for contact_id in requested_ids:
        row = by_id.get(contact_id)
        if row is None:
            exclusions.append({"contact_id": contact_id, "name": "", "organization": "", "email": "", "reason": "Unavailable in this workspace"})
            continue
        email = str(row.get("email") or "").strip().casefold()
        reason = ""
        if not row.get("active"):
            reason = "Inactive contact"
        elif row.get("source_queue") != (QUEUE_NAME if contact_type == 'Founder' else TASK2_QUEUE_NAME):
            reason = "No longer on the outreach list"
        elif row.get("status") == "Do not contact" or row.get('suppression_status') == 'blocked':
            reason = "Outreach blocked"
        elif not EMAIL_PATTERN.fullmatch(email):
            reason = "No valid email address"
        elif email in blocked:
            reason = "Email address is blocked"
        elif email in first_contact_by_email:
            reason = f"Same email as {first_contact_by_email[email]['name']}"
        if reason:
            exclusions.append({
                "contact_id": contact_id,
                "name": str(row.get("name") or ""),
                "organization": str(row.get("organization") or ""),
                "email": email,
                "reason": reason,
            })
            continue
        first_contact_by_email[email] = row
        recipients.append(row)
    return (
        pd.DataFrame(recipients, columns=frame.columns),
        pd.DataFrame(exclusions, columns=["contact_id", "name", "organization", "email", "reason"]),
    )


def campaign_recipients(engine, contact_type: str, contact_ids: list[str]) -> pd.DataFrame:
    """Return the sendable recipients from a selected contact list."""

    recipients, _ = recipient_selection(engine, contact_type, contact_ids)
    return recipients


def _recipient_snapshot(recipients: pd.DataFrame) -> tuple:
    from prism.collaboration import stamp
    return tuple((row['contact_id'], row['email'], row.get('name', ''), row.get('organization', ''),
                  hashlib.sha256(str(row.get('source_metadata') or '').encode()).hexdigest(),
                  row.get('status', ''), stamp(row.get('last_contacted_at')), stamp(row.get('updated_at')))
                 for row in recipients.to_dict('records'))


def _refresh_recorded_sends(engine, prefix, snapshot):
    from sqlalchemy import select
    from .database import messages

    review_key = f'{prefix}_review_recipients'
    reviewed = st.session_state.get(review_key)
    campaign = st.session_state.get(f'{prefix}_outlook_campaign')
    if not campaign or not reviewed or campaign['signature'][3] != reviewed or len(reviewed) != len(snapshot):
        return
    if any(old[:5] != new[:5] for old, new in zip(reviewed, snapshot)):
        return
    invitations = campaign.get('invitation_ids', {})
    if not invitations:
        return
    with engine.connect() as conn:
        recorded = set(conn.scalars(select(messages.c.invitation_id).where(
            messages.c.invitation_id.in_(list(invitations.values())), messages.c.status == 'Sent')))
    sent = {contact_id for contact_id, invitation_id in invitations.items() if invitation_id in recorded}
    if not sent or any(old != new and new[0] not in sent for old, new in zip(reviewed, snapshot)):
        return
    campaign['sent_ids'] = list(dict.fromkeys([*campaign['sent_ids'], *(row[0] for row in snapshot if row[0] in sent)]))
    st.session_state[review_key] = snapshot
    signature = campaign['signature']
    campaign['signature'] = (*signature[:3], snapshot, *signature[4:])


def _change_send_step(contact_type: str, step: str, snapshot: tuple | None = None) -> None:
    prefix = _prefix(contact_type)
    st.session_state[f"{prefix}_send_step"] = step
    if snapshot is not None:
        st.session_state[f"{prefix}_review_recipients"] = snapshot


def _template_fields(name, templates):
    template = templates.get(name, EMPTY_TEMPLATE)
    fields = {'template': name, 'label': template.get('label', ''),
              'subject': template['subject'], 'body': template['body']}
    if name == AUTO_JUDGE_TEMPLATE:
        fields['judge_templates'] = {key: templates[key] for key in JUDGE_INVITATION_TEMPLATES.values() if key in templates}
    return fields


def _template_for_contact(draft, contact):
    if draft.get('template') == AUTO_JUDGE_TEMPLATE:
        key = JUDGE_INVITATION_TEMPLATES[is_past_judge(contact)]
        return draft.get('judge_templates', {}).get(key, EMPTY_TEMPLATE)
    return draft


def _choose_template(contact_type: str, templates: dict) -> None:
    prefix = _prefix(contact_type)
    name = st.session_state[f"{prefix}_template"]
    if name not in templates and name != AUTO_JUDGE_TEMPLATE:
        return
    draft = dict(st.session_state[f"{prefix}_campaign_draft"])
    draft.pop('judge_templates', None)
    draft.update(_template_fields(name, templates))
    st.session_state[f"{prefix}_campaign_draft"] = draft
    st.session_state[f"{prefix}_message_overrides"] = {}


def _saved_invitation_template(contact_type, draft, templates):
    selected = draft.get('template')
    if selected not in templates and not (contact_type == 'Judge' and selected == AUTO_JUDGE_TEMPLATE):
        selected = (AUTO_JUDGE_TEMPLATE if contact_type == 'Judge' else
                    'Founder invitation' if 'Founder invitation' in templates else next(iter(templates), None))
    refreshed = {key: value for key, value in draft.items() if key != 'judge_templates'}
    refreshed.setdefault('name', f'{contact_type} outreach — {datetime.now():%d %b %Y}')
    return {**refreshed, **_template_fields(selected, templates)}


def _render_template_picker(contact_type: str, templates: dict) -> None:
    prefix = _prefix(contact_type)
    labels = {key: template['label'] for key, template in templates.items()}
    if contact_type == 'Judge':
        labels = {AUTO_JUDGE_TEMPLATE: 'Automatic by judge history', **labels}
    draft = st.session_state[f"{prefix}_campaign_draft"]
    if st.session_state.get(f"{prefix}_template") not in labels:
        st.session_state[f"{prefix}_template"] = draft.get("template") if draft.get("template") in labels else None
    st.selectbox(
        "Select template", list(labels), format_func=labels.get,
        key=f"{prefix}_template", persist_state="session", index=None, width=380,
        placeholder="Choose a template" if templates else "No templates available",
        on_change=_choose_template, args=(contact_type, templates), disabled=not templates,
    )


def _dismiss_template_reset() -> None:
    removed = []
    for prefix in ("founder", "judge"):
        removed.append(st.session_state.pop(f"{prefix}_template_reset_request", None))
    if any(value is not None for value in removed):
        dialog_closed()


def _message_for_contact(draft: dict, contact: dict, overrides: dict) -> tuple[str, str]:
    """Return the exact subject and body to send to one recipient."""
    custom = overrides.get(str(contact["contact_id"]))
    if custom is not None:
        return custom["subject"], custom["body"]
    template = _template_for_contact(draft, contact)
    return render_template(template["subject"], contact), render_template(template["body"], contact)


def _override_fingerprint(overrides: dict, recipients: pd.DataFrame) -> tuple:
    selected = set(recipients["contact_id"].astype(str))
    return tuple(
        (contact_id, fields["subject"], fields["body"])
        for contact_id, fields in sorted(overrides.items()) if contact_id in selected
    )


def _record_outlook_confirmation(
    engine, contact_type: str, recipients: pd.DataFrame, draft: dict,
    campaign: dict, rows: list[dict], target_ids: list[str], mode: str, reference: str,
    sender: str, *, require_opened: bool = True, opened_mode: str | None = None,
) -> bool:
    """Revalidate the full recipient scope before persisting manual send records."""
    if mode == 'outlook_classic':
        sender = ''  # Outlook chooses From locally; PRISM must not guess the account.
    elif not EMAIL_PATTERN.fullmatch(sender.strip()):
        st.error("Enter a valid email address for the account that sent these emails.")
        return False
    current = campaign_recipients(engine, contact_type, recipients["contact_id"].tolist())
    if _recipient_snapshot(current) != _recipient_snapshot(recipients):
        st.error("The recipient list changed. Review recipients again before recording sends.")
        return False
    by_id = {row["id"]: row for row in rows}
    sent_ids = set(campaign["sent_ids"])
    opened_ids = set(campaign.get("opened_by_mode", {}).get(opened_mode or mode, []))
    targets = list(dict.fromkeys(target_ids))
    if not targets or any(
        cid not in by_id or cid in sent_ids or (require_opened and cid not in opened_ids)
        for cid in targets
    ):
        st.error(
            "Only opened, selected emails that have not already been marked sent can be recorded."
            if require_opened else
            "Only selected emails that have not already been marked sent can be recorded."
        )
        return False
    try:
        if campaign["campaign_ids"].get(mode) is None:
            recipient_templates = (_template_for_contact(draft, contact) for contact in recipients.to_dict('records'))
            templates = {(template['subject'], template['body']) for template in recipient_templates}
            subject_template, body_template = next(iter(templates)) if len(templates) == 1 else ('', '')
            campaign["campaign_ids"][mode] = create_campaign(
                engine, campaign_ref=reference, name=draft["name"], audience_type=contact_type,
                subject_template=subject_template, body_template=body_template, mode=mode,
                prepared_at=campaign.get("prepared_at"),
            )
        for contact_id in targets:
            row = by_id[contact_id]
            record_message(
                engine, campaign_id=campaign["campaign_ids"][mode], contact_id=contact_id,
                recipient_email=row["email"], sender_email=sender.strip(),
                subject=row["subject"], status="Sent",
                actor=current_actor(),
                **({'invitation_id': row['invitation_id']} if row.get('invitation_id') else {}),
                expected_updated_at=next((contact.get('updated_at') for contact in recipients.to_dict('records')
                                          if str(contact['contact_id']) == contact_id), None),
            )
            st.session_state['prism:tracking_dirty:' + _plural(contact_type)] = True
            # Preserve each successful record even if a later write fails.
            campaign["sent_ids"].append(contact_id)
        # Our own confirmed sends advance the reviewed versions without resetting
        # the batch. Changes to other recipients still require another review.
        confirmed = set(targets)
        fresh = get_contacts_by_ids(engine, targets, contact_type)
        by_contact = {str(row['contact_id']): row for row in fresh.to_dict('records')}
        updated = pd.DataFrame([by_contact.get(str(row['contact_id']), row) if str(row['contact_id']) in confirmed else row
                                for row in recipients.to_dict('records')])
        snapshot = _recipient_snapshot(updated)
        st.session_state[f'{_prefix(contact_type)}_review_recipients'] = snapshot
        if 'signature' in campaign:
            signature = campaign['signature']
            campaign['signature'] = (*signature[:3], snapshot, *signature[4:])
        if mode != 'outlook_classic':
            st.session_state["outlook_sender_email"] = sender.strip()
        return True
    except Exception as exc:
        st.error(f"Could not record all requested sends: {exc}")
        return False


def _dismiss_outlook_dialog() -> None:
    if st.session_state.pop("outlook_dialog_request", None) is not None:
        dialog_closed()


@managed_dialog("Email draft", width="large", on_dismiss=_dismiss_outlook_dialog)
def _show_outlook_draft(row: dict) -> None:
    st.markdown(f"**To:** {escape(row['name'])} — {escape(row['email'])}")
    st.markdown(f"**Subject:** {escape(row['subject'])}")
    from .formatted_message import render_formatted_message
    render_formatted_message(row['body'], key='outlook_copy_draft_' + row['id'])
    st.caption('Outlook Classic preserves the formatting and links. For a plain-text Outlook draft, use Copy formatted message to paste the formatted version into Outlook.')
    from prism.testing import is_test_instance
    st.caption('Test preview only. Sending is simulated.' if is_test_instance() else
               'Open the draft from the candidate table and review it before sending in Outlook.')
    if st.button("Close preview", key="outlook_close_preview", width="content"):
        close_dialog()


def _render_outlook_review(engine, contact_type, recipients, draft, overrides, *, desktop=False):
    """Open Outlook drafts and record explicit confirmations on the same screen."""
    from prism import responses
    from prism.shell import navigate
    from prism.testing import is_test_instance

    prefix = _prefix(contact_type)
    simulated = is_test_instance()
    classic = not desktop
    mode = 'outlook' if desktop else 'outlook_classic'
    response_config = responses.settings(engine)
    signature = (
        draft['name'], draft['subject'], draft['body'],
        _recipient_snapshot(recipients), _override_fingerprint(overrides, recipients),
        tuple((key, response_config[key]) for key in ('enabled', 'base_url', 'local_testing')),
        tuple((key, template['subject'], template['body']) for key, template in draft.get('judge_templates', {}).items()),
    )
    campaign_key = f'{prefix}_outlook_campaign'
    campaign = st.session_state.get(campaign_key) or {}
    if campaign.get('signature') != signature:
        # A recipient's edits can change after other sends in this batch were recorded.
        # Keep those sends and only prepare fresh invitations for the remaining people.
        recorded = {cid: row for cid, row in campaign.get('rows', {}).items()
                    if cid in campaign.get('sent_ids', [])}
        campaign = {
            'signature': signature,
            'reference': f"{'FND' if contact_type == 'Founder' else 'JDG'}-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}",
            'sent_ids': list(recorded), 'prepared_at': datetime.now(timezone.utc),
            'campaign_ids': {}, 'opened_by_mode': {}, 'rows': recorded,
        }
        st.session_state[campaign_key] = campaign
    campaign.setdefault('campaign_ids', {'outlook': campaign.get('campaign_id')})
    opened_by_mode = campaign.setdefault('opened_by_mode', {})
    previous_rows = campaign.setdefault('rows', {})
    reference = campaign['reference'] + ('-DESKTOP' if desktop else '-CLASSIC')
    sent_ids = set(campaign['sent_ids'])
    sender = '' if classic else st.session_state.get('outlook_sender_email') or DEFAULT_SENDER_EMAIL
    opened_mode = 'outlook_native_v2' if classic else mode + '_' + hashlib.sha256(sender.encode()).hexdigest()[:12]
    rows = []
    for contact in recipients.to_dict('records'):
        cid = str(contact['contact_id'])
        sent = cid in sent_ids
        if sent and cid in previous_rows:
            prepared = previous_rows[cid]
            subject, body, invitation_id = (prepared[field] for field in ('subject', 'body', 'invitation_id'))
        else:
            subject, body = _message_for_contact(draft, contact, overrides)
            invitation = responses.prepare(engine, contact, subject, body, campaign['reference'])
            invitation_id = invitation['id']
            if response_config['enabled']:
                try:
                    link = responses.response_url(response_config['base_url'], invitation,
                        local_testing=response_config['local_testing'])
                except ValueError as exc:
                    st.error(str(exc))
                    return
                body = responses.append_link(body, link)
        campaign.setdefault('invitation_ids', {})[cid] = invitation_id
        email = str(contact['email'])
        row = {'id': cid, 'name': str(contact['name']), 'email': email, 'subject': subject, 'body': body,
               'invitation_id': invitation_id, 'classic': classic, 'sent': sent,
               'url': 'prism-test-draft' if simulated else mailto_url(email, subject, body) if desktop else ''}
        rows.append(row)
        previous_rows[cid] = row

    widget_key = f'{prefix}_outlook_actions_{reference}_{opened_mode}'
    valid_ids = {row['id'] for row in rows}
    opened = list(opened_by_mode.get(opened_mode, []))
    for key in (widget_key, widget_key + '_bulk'):
        state = st.session_state.get(key, {})
        returned = state.get('opened_ids') if isinstance(state, dict) else None
        if isinstance(returned, list):
            opened.extend(cid for cid in returned if isinstance(cid, str) and cid in valid_ids and cid not in opened)
    action_options = dict(opened_ids=opened, formatted=classic, desktop_helper=classic and not simulated, desktop=desktop)
    with st.container(border=True):
        st.subheader('Outlook drafts')
        if response_config['enabled'] and response_config['local_testing']:
            st.warning('Local test links are included. Recipients on other computers cannot use them.')
        if simulated:
            st.info('PRISM TEST simulates Outlook and send recording.')
        else:
            st.caption('Send each invitation in Outlook before marking it as sent in PRISM.')
        if desktop:
            with st.container(horizontal=True):
                st.caption(f'Sender recorded for these emails: {sender}')
                if st.button('Change sender', key=f'{prefix}_outlook_change_sender', type='tertiary'):
                    st.session_state['outlook_edit_sender'] = True
            if st.session_state.get('outlook_edit_sender'):
                with st.form('outlook_change_sender_form'):
                    address = st.text_input('Sender email address', value=sender, key='outlook_sender_edit_input').strip()
                    if st.form_submit_button('Use sender', type='primary'):
                        if not EMAIL_PATTERN.fullmatch(address):
                            st.error('Enter a valid sender email address.')
                        else:
                            st.session_state['outlook_sender_email'] = address
                            st.session_state.pop('outlook_edit_sender', None)
                            st.rerun()
        individual = render_outlook_actions(rows, key=widget_key, surface='rows', **action_options)
        if classic and not simulated:
            with st.expander('Set up Outlook helper'):
                st.write('Install or update the Windows helper to open formatted drafts in Outlook Classic. Allow the browser to open it when prompted.')
                from .desktop_helper import HELPER_PATH
                if HELPER_PATH.is_file():
                    from .helper_download import render_helper_download
                    render_helper_download(key=prefix + '_helper_download')
                else:
                    st.info('The Windows helper installer is unavailable. Choose Outlook desktop app to prepare drafts.')

    with st.bottom.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center', gap='small'):
        st.button('Back to invitations', icon=':material/arrow_back:', key=f'{prefix}_edit_message',
                  on_click=_change_send_step, args=(contact_type, 'Recipients'))
        with st.container(width='content'):
            bulk = render_outlook_actions(rows, key=widget_key + '_bulk', surface='bulk', **action_options)
        st.button('Track replies', icon=':material/forum:', key=f'{prefix}_track_replies',
                  on_click=navigate, args=('Track replies',))

    for controls in (individual, bulk):
        returned = controls.opened_ids
        if isinstance(returned, list):
            opened = list(dict.fromkeys([*opened, *(cid for cid in returned if isinstance(cid, str) and cid in valid_ids)]))
    opened_by_mode[opened_mode] = opened
    action = next((controls.action for controls in (individual, bulk) if isinstance(controls.action, dict)), None)
    if action:
        kind, ids = action.get('kind'), action.get('ids')
        if not isinstance(ids, list) or not ids or any(not isinstance(cid, str) or cid not in valid_ids for cid in ids):
            st.error('This action does not match the reviewed candidates.')
        elif kind == 'view' and len(ids) == 1:
            dialog_opened()
            st.session_state['outlook_dialog_request'] = {
                'kind': 'view', 'id': ids[0], 'prefix': prefix, 'signature': signature, 'mode': mode,
            }
        elif kind in {'mark', 'mark_all'}:
            evidence = action.get('opened_ids')
            if isinstance(evidence, list):
                opened_by_mode[opened_mode] = list(dict.fromkeys([*opened,
                    *(cid for cid in evidence if isinstance(cid, str) and cid in valid_ids)]))
            pending = {row['id'] for row in rows if not row['sent']}
            permitted = set(opened_by_mode[opened_mode]) & pending
            valid = (kind == 'mark' and len(ids) == 1 or kind == 'mark_all' and set(ids) == pending)
            if not valid or not set(ids).issubset(permitted):
                st.error('Open the relevant drafts in Outlook before marking them as sent.')
            elif _record_outlook_confirmation(engine, contact_type, recipients, draft, campaign, rows, ids,
                                             mode, reference, sender, opened_mode=opened_mode):
                st.rerun()

    if request := st.session_state.get('outlook_dialog_request'):
        if (request.get('kind') == 'view' and request.get('prefix') == prefix and request.get('signature') == signature
                and request.get('mode') == mode and request.get('id') in valid_ids):
            _show_outlook_draft(next(row for row in rows if row['id'] == request['id']))
        else:
            _dismiss_outlook_dialog()


@managed_dialog("Email draft", width="large", on_dismiss=_dismiss_outlook_dialog)
def _edit_invitation_draft(contact_type, contact, draft, overrides):
    from .formatted_message import has_rich_formatting
    from .template_editor import message_editor

    prefix = _prefix(contact_type)
    contact_id = str(contact["contact_id"])
    default_message = _message_for_contact(draft, contact, {})
    subject, body = _message_for_contact(draft, contact, overrides)
    subject_key = f'{prefix}_preview_subject_{contact_id}'
    body_key = f'{prefix}_preview_body_{contact_id}'
    source_key = f'{prefix}_preview_source_{contact_id}'
    revision_key = f'{prefix}_preview_editor_revision_{contact_id}'
    if source_key not in st.session_state:
        st.session_state[subject_key] = subject
        st.session_state[body_key] = body
        st.session_state[source_key] = (*default_message, subject, body)
        st.session_state[revision_key] = st.session_state.get(revision_key, 0) + 1

    st.text(f"{contact['name']} · {contact['email']}")
    if contact_id in overrides:
        st.badge('Customized for this recipient', color='blue')
    if organization_email(contact):
        st.caption('Organisation inbox')
    edited_subject = st.text_input('Subject', key=subject_key, on_change='ignore')
    if has_rich_formatting(body):
        revision = st.session_state[revision_key]
        edited_body = message_editor(st.session_state[body_key], key=f'{prefix}_preview_link_editor:{contact_id}:{revision}')
    else:
        edited_body = st.text_area('Message', key=body_key, height=280, on_change='ignore')

    with st.container(key='invitation_draft_actions', horizontal=True, horizontal_alignment='right', gap='small'):
        if st.button('Close', key=f'{prefix}_close_draft'):
            close_dialog()
            return
        with st.popover('Use template', icon=':material/restart_alt:'):
            st.write('Replace this recipient’s edits with the saved template?')
            restore = st.button('Restore template', key=f'{prefix}_restore_draft')
        save = st.button('Save edit', type='primary', icon=':material/save:', key=f'{prefix}_save_preview_{contact_id}')
    if restore or save:
        if not restore and not (edited_subject.strip() and edited_body.strip()):
            st.error('Enter both a subject and a message before saving this email.')
            return
        if restore or (edited_subject, edited_body) == default_message:
            overrides.pop(contact_id, None)
        else:
            overrides[contact_id] = {'subject': edited_subject, 'body': edited_body}
        _dismiss_outlook_dialog()
        st.rerun()


def _render_invitation_recipients(engine, contact_type, draft, templates, overrides):
    from sourcing.table import render_table

    prefix = _prefix(contact_type)
    selected = list(st.session_state.get(f'{prefix}_selected_contact_ids', []))
    recipients, exclusions = recipient_selection(engine, contact_type, selected)
    contacts = {str(contact['contact_id']): contact for contact in recipients.to_dict('records')}
    st.session_state[f'{prefix}_send_recipient_ids'] = list(contacts)
    if not exclusions.empty:
        with st.expander(f'{len(exclusions):,} selected contacts excluded', icon=':material/info:'):
            st.dataframe(exclusions[['name', 'organization', 'email', 'reason']], hide_index=True,
                column_config={'name': 'Name', 'organization': 'Organisation', 'email': 'Email', 'reason': 'Reason'})

    missing_template = False
    if contacts:
        _render_template_picker(contact_type, templates)
        rows = []
        for contact_id, contact in contacts.items():
            template = _template_for_contact(draft, contact)
            subject, body = _message_for_contact(draft, contact, overrides)
            missing_template |= not subject.strip() or not body.strip()
            rows.append({'id': contact_id, 'name': contact['name'], 'organization': contact['organization'],
                         'email': contact['email'], 'country': contact['country'], 'template': template.get('label', ''),
                         'draft_subject': subject, 'match_actions': 'Open draft',
                         'customized': 'Edited' if contact_id in overrides else ''})
        if missing_template:
            st.warning('Choose a template or complete each email draft before continuing.')

        def open_draft(contact_id):
            if contact_id in contacts:
                st.session_state.pop(f'{prefix}_preview_source_{contact_id}', None)
                dialog_opened()
                st.session_state['outlook_dialog_request'] = {'kind': 'edit', 'id': contact_id, 'prefix': prefix}

        render_table(rows, [('Name', 'name'), ('Organisation', 'organization'), ('Email', 'email'),
            ('Country/region', 'country'), ('Template', 'template'), ('Subject', 'draft_subject'),
            ('Draft edits', 'customized'), ('Draft', 'match_actions')],
            key=f'{prefix}_invitation_recipients', selectable=False, label='Invitation recipients', on_row_open=open_draft)
        if request := st.session_state.get('outlook_dialog_request'):
            if request.get('kind') == 'edit' and request.get('prefix') == prefix and request.get('id') in contacts:
                _edit_invitation_draft(contact_type, contacts[request['id']], draft, overrides)
            else:
                _dismiss_outlook_dialog()
    else:
        st.info('Select recipients from Outreach contacts to prepare invitations.' if not selected
                else 'No selected recipients are ready for outreach.')
    with st.bottom.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
        st.button('Change recipients' if selected else 'Choose contacts', icon=':material/group:',
                  key=f'{prefix}_choose_contacts', on_click=_show_section, args=(contact_type, 'Contacts'))
        st.button('Review Outlook drafts', icon=':material/arrow_forward:', type='primary',
                  key=f'{prefix}_review_campaign', disabled=not contacts or missing_template,
                  on_click=_change_send_step, args=(contact_type, 'Review & send', _recipient_snapshot(recipients)))


def render_send_tab(engine, contact_type: str) -> None:
    prefix = _prefix(contact_type)
    step_key = f'{prefix}_send_step'
    step = st.session_state.get(step_key, 'Recipients')
    if step in {'Message', 'Record sends'}:
        step = 'Review & send' if step == 'Record sends' else 'Recipients'
        st.session_state[step_key] = step
    draft_key = f'{prefix}_campaign_draft'
    overrides = st.session_state.setdefault(f'{prefix}_message_overrides', {})
    if step == 'Recipients' or draft_key not in st.session_state:
        templates = list_message_templates(engine, contact_type)
        draft = _saved_invitation_template(contact_type, st.session_state.get(draft_key, {}), templates)
        st.session_state[draft_key] = draft
        _render_invitation_recipients(engine, contact_type, draft, templates, overrides)
        return

    draft = st.session_state[draft_key]
    recipients = campaign_recipients(engine, contact_type, st.session_state.get(f'{prefix}_send_recipient_ids', []))
    snapshot = _recipient_snapshot(recipients)
    _refresh_recorded_sends(engine, prefix, snapshot)
    if recipients.empty or snapshot != st.session_state.get(f'{prefix}_review_recipients'):
        st.warning('The recipient list changed after review. Check the recipients before preparing drafts.')
        with st.bottom.container(horizontal=True, vertical_alignment='center'):
            st.button('Review recipients again', key=f'{prefix}_revalidate',
                      on_click=_change_send_step, args=(contact_type, 'Recipients'))
        return
    delivery_key = f'{prefix}_delivery_method'
    st.session_state.setdefault(delivery_key, DEFAULT_DELIVERY_METHOD)
    if st.session_state[delivery_key] not in DELIVERY_METHODS:
        st.session_state[delivery_key] = DEFAULT_DELIVERY_METHOD
    delivery_method = st.segmented_control(
        'Prepare drafts in', DELIVERY_METHODS, key=delivery_key, persist_state='session', required=True,
        help='Outlook Classic opens formatted emails using the Windows helper. Outlook desktop app opens plain-text messages through your default mail app.',
    )
    _render_outlook_review(engine, contact_type, recipients, draft, overrides,
                           desktop=delivery_method == 'Outlook desktop app')
