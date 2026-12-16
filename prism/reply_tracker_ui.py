"""Workspace reply queue and invitation details."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import partial
from html import escape
import json
import re
import uuid

import streamlit as st
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from outreach.config import (INVITED_FILTER_HELP, OUTREACH_STATUSES, OUTREACH_STATUS_DESCRIPTIONS, OUTREACH_STATUS_HELP,
                             outreach_filter_statuses, outreach_status_label)
from outreach.database import update_contact_status
from prism import helper_relay, outlook_folders, outlook_messages, outlook_tracking, outlook_tracking_ui, reply_interpretation, reply_tracker, responses
from prism import correspondence_import as importer, correspondence_import_ui as import_ui
from prism.access import cloud_mode, current
from prism.dialogs import close as close_dialog, closed, is_open as dialog_is_open, managed_dialog, opened
from prism.reply_intent import authored_reply, quoted_reply
from prism.table_controls import column_toolbar, search_input
from prism.testing import is_test_instance
from sourcing.domain import REMOVED_FROM_OUTREACH
from sourcing.table import render_table

SGT = timezone(timedelta(hours=8))
REQUEST = 'prism:reply_dialog'
ATTENTION_VIEW = 'reply_tracker:{workspace}:scorecard'
SYNC_PENDING = 'prism:reply_sync_pending'
SYNC_SUMMARY = 'prism:reply_sync_summary'
HELPER_REMINDED = 'prism:helper_update_reminded'
OUTLOOK_WAIT = timedelta(minutes=5)
FOLDER_LIST_WAIT = timedelta(minutes=1)
REPLY_COLUMNS = [('Candidate', 'name'), ('Outreach status', 'contact_status'),
                 ('Organisation', 'organization'), ('Subject', 'subject'),
                 ('Sent on', 'sent_at'), ('Received on', 'received_at')]
ATTENTION_COLUMNS = [('Candidate', 'name'), ('Reason', 'attention_reason'),
                     ('Outreach status', 'contact_status'), ('Action', 'match_actions'),
                     ('Subject', 'subject'), ('Sender / recipients', 'sender'),
                     ('Sent on', 'sent_at'), ('Received on', 'received_at'), ('Organisation', 'organization')]
STATUS_TOOLTIP = (*OUTREACH_STATUS_DESCRIPTIONS,
                  (REMOVED_FROM_OUTREACH, 'the candidate is no longer on the Outreach list. Their correspondence is kept.'))
ATTENTION_REASONS = {
    'follow_up': 'Follow-up needed',
    'delivery_failed': 'Delivery failed',
    'match': 'Matching needed',
    'decision_review': 'Reply decision needs review',
}
HISTORY_SUMMARIES = ('follow_up', responses.FOLLOW_UP_ADDRESSED_ACTION, responses.COPILOT_DECISION_ACTION)
QUOTED_THREAD = re.compile(
    r'^[ \t]*(?:[-_]{2,}[ \t]*(?:original|forwarded) message[^\n]*|'
    r'On\b[^\n]{1,500}\bwrote:[ \t]*$|'
    r'From:[^\n]*\n(?:[ \t]*\n)*[ \t]*(?:Sent|Date):[^\n]*\n(?:[ \t]*\n)*[ \t]*To:)', re.I | re.M)


def _date(value):
    return datetime.fromisoformat(value).astimezone(SGT) if value else None


def _when(value):
    when = _date(value)
    return when.strftime('%d %b %Y, %H:%M SGT') if when else ''


def _compact_correspondence(text):
    body = ''.join(f'<div>{escape(line.strip())}</div>' for line in text.splitlines() if line.strip())
    if body:
        st.html(f'<div style="line-height:1.2; white-space:pre-wrap; overflow-wrap:anywhere">{body}</div>')


def _event_attention(row):
    return bool(row.get('follow_up') or (row['reply_status'] == 'Delivery failed' and row.get('action') != 'follow_up'))


def _decision_review(row):
    if row['contact_status'] == row['outcome'] == 'Accepted':
        return False  # The reply agrees with the saved status, so only a decline needs a look.
    return bool(row.get('follow_up') and not row.get('follow_up_addressed')
                and row.get('action') in (responses.OUTLOOK_DECISION_ACTION, responses.OUTLOOK_QUOTE_ACTION)
                and row['outcome'] in responses.OUTLOOK_DECISIONS)


def _attention(row):
    if _decision_review(row):
        return True
    if row['contact_status'] == 'Accepted':
        return False
    if row.get('follow_up_addressed'):
        return row['reply_status'] == 'Delivery failed' and _event_attention(row)
    return row['contact_status'] == 'Needs follow-up' or _event_attention(row)


def _attention_reason(row):
    if _decision_review(row):
        return ATTENTION_REASONS['decision_review'], 'Review decision'
    if row['reply_status'] == 'Delivery failed' and row.get('action') != 'follow_up':
        return ATTENTION_REASONS['delivery_failed'], 'Review delivery failure'
    return ATTENTION_REASONS['follow_up'], 'Open follow-up'


def _review_queue(engine, workspace, audience):
    replies = outlook_tracking_ui.review_items(engine, audience)
    sent = outlook_tracking_ui.review_items(engine, audience, sent=True)
    imported = importer.review_rows(engine, audience)
    if not (replies or sent or imported):
        return replies, sent, imported

    contacts = reply_tracker.correspondence_contacts(engine, workspace, audience)
    accepted = {identifier for identifier, contact in contacts.items()
                if outreach_status_label(contact['status'], contact['suppression_status']) == 'Accepted'}
    if not accepted:
        return replies, sent, imported

    # Keep ambiguous emails visible whenever a candidate may still need review.
    replies = [(item, choices) for item, choices in replies
               if any(choice['contact_id'] not in accepted for choice in choices.values())]
    sent = [(item, choices) for item, choices in sent
            if any(choice['contact_id'] not in accepted for choice in choices.values())]
    accepted_emails = {contacts[identifier]['email'].strip().casefold() for identifier in accepted}
    other_emails = {contact['email'].strip().casefold() for identifier, contact in contacts.items()
                    if identifier not in accepted}
    accepted_only_emails = accepted_emails - other_emails
    imported = [item for item in imported if item['record']['email'] not in accepted_only_emails]
    return replies, sent, imported


def _attention_total(attention_rows, review_queues):
    return len(attention_rows) + sum(map(len, review_queues))


def attention_count(engine, workspace, audience):
    rows = [row for row in reply_tracker.list_rows(engine, workspace, audience) if _attention(row)]
    return _attention_total(rows, _review_queue(engine, workspace, audience))


def show_attention(workspace):
    key = 'reply_tracker:' + workspace
    st.session_state.update({ATTENTION_VIEW.format(workspace=workspace): 'attention',
                             key + ':query': '', key + ':outreach_status': None, key + ':reason': None,
                             key + ':since': None})


def _awaiting(row):
    return row['contact_status'] == 'Invited' and row['reply_status'] in {'Awaiting reply', 'Automatic reply'}


def _match_rows(review, search):
    rows = []
    for item, choices in review:
        mail = json.loads(item['payload'])
        sender, subject = mail['sender'], mail['subject']
        if search not in ' '.join((sender, subject, *(choice['name'] + ' ' + choice['organization']
                                                       for choice in choices.values()))).casefold():
            continue
        people = {(choice['name'], choice['organization']) for choice in choices.values()}
        name, organization = next(iter(people)) if len(people) == 1 else ('', '')
        reasons = []
        if len(choices) > 1:
            reasons.append('Several invitations match')
        if not any(choice['recipient_email'].casefold() == sender for choice in choices.values()):
            reasons.append('Sender differs from invitation address')
        if all(outlook_tracking._subject(choice['subject']) != outlook_tracking._subject(subject) for choice in choices.values()):
            reasons.append('Subject differs from the invitation')
        rows.append(dict(id='reply-match:' + item['id'], name=name, organization=organization,
            sender=sender, subject=subject, selection_label=sender, attention_reason=ATTENTION_REASONS['match'],
            match_actions='Match', _row_action_only=True,
            _tooltips={'attention_reason': ' · '.join(reasons) or 'Outlook could not verify the invitation'},
            received_at=mail['received_at'], _display={'received_at': _when(mail['received_at'])}))
    return rows


def _sent_review_details(item):
    mail = json.loads(item['payload'])
    follow_up = item['reason'] == outlook_tracking.OUTGOING_REVIEW_REASON
    addresses = mail['project_recipients'] if follow_up else mail['recipients']
    sent_at = mail['project_sent_at'] if follow_up else mail['sent_at']
    return mail, follow_up, addresses, sent_at


def _sent_match_rows(review, search):
    rows = []
    for item, choices in review:
        mail, _, addresses, sent_at = _sent_review_details(item)
        terms = [*addresses, mail['subject'], mail.get('sender') or '',
                 *(choice['name'] + ' ' + choice['organization'] for choice in choices.values())]
        if search not in ' '.join(terms).casefold():
            continue
        people = {(choice['name'], choice['organization']) for choice in choices.values()}
        name, organisation = next(iter(people)) if len(people) == 1 else (f'{len(people):,} possible candidates', '')
        address = addresses[0] if addresses else ''
        if len(addresses) > 1:
            address += f' +{len(addresses) - 1}'
        rows.append(dict(id='sent-match:' + item['id'], name=name, organization=organisation,
            sender=address, subject=mail['subject'], sent_at=sent_at,
            attention_reason=ATTENTION_REASONS['match'],
            match_actions='Match', _row_action_only=True,
            _display={'sent_at': _when(sent_at)}, _tooltips={'sender': ', '.join(addresses), 'attention_reason': item['reason']}))
    return rows


def _import_match_rows(queued, search):
    rows = []
    for item in queued:
        record = item['record']
        if search not in ' '.join((record['name'], record['email'], record['subject'])).casefold():
            continue
        date_field = 'received_at' if record['kind'] in {'candidate reply', 'automatic reply', 'delivery failed'} else 'sent_at'
        rows.append(dict(id='import-match:' + item['id'], name=record['name'], sender=record['email'],
            subject=record['subject'], attention_reason=ATTENTION_REASONS['match'], match_actions='Match',
            _row_action_only=True, _tooltips={'attention_reason': item['reason']},
            _display={date_field: _when(record['date'])}, **{date_field: record['date']}))
    return rows


def _sync_finished(owner, results):
    st.session_state.pop(SYNC_PENDING, None)
    st.session_state.pop(HELPER_REMINDED, None)  # A sync reports the helper's version, so check it again.
    st.session_state[SYNC_SUMMARY] = {'owner': owner, 'results': results, 'id': uuid.uuid4().hex}
    for workspace in ('founders', 'judges'):
        st.session_state['prism:tracking_dirty:' + workspace] = True
    st.rerun()


@st.fragment(run_every='3s')
def _wait_for_outlook(engine, owner, *, show_progress=True):
    principal = current()
    pending = st.session_state.get(SYNC_PENDING)
    if not principal or principal.email != owner or not pending or pending['owner'] != owner:
        st.rerun()

    now = responses._now()
    devices = outlook_tracking.devices
    scans = outlook_tracking.scan_reports
    with engine.connect() as conn:
        device = conn.execute(select(devices.c.id).where(devices.c.id == pending['device'],
            devices.c.owner == owner, devices.c.active.is_(True))).scalar()
        report = conn.execute(select(scans).where(scans.c.device_id == pending['device'],
            scans.c.request_id == pending['request'])).mappings().first() if device else None
        importing = bool(report and not report['complete'] and report['state'] != 'scanning')
    final_report = bool(report and report['complete'])
    if final_report:
        state = report['state']
        warning = report['detail'] if state != 'complete' else ''
    elif not device:
        state, warning = 'failed', 'The Windows helper was disconnected during the check.'
    elif now >= pending['deadline']:
        state = 'partial' if report else 'failed'
        warning = ('Outlook started reporting but PRISM did not receive the final batch in time.' if report else
                   'The Windows helper did not report this scan. Allow the browser prompt, check Outlook sign-in, and install the current helper from Reply tracking settings.')
    else:
        state = ''
    if state:
        baseline = report['baseline'] if report else ''
        if not final_report:
            outlook_tracking.record_scan_interruption(engine, owner, pending, state, warning, baseline)
        result = dict(source='Outlook Classic', warning=warning, complete=state == 'complete',
                      state=state, scope=pending['scope'], folder=pending['folder'], days=pending['days'],
                      started=pending['started'])
        if baseline:
            with engine.connect() as conn:
                counts, waiting_review = outlook_tracking.scan_changes(conn, owner, pending['device'], baseline)
            result.update(counts=counts, waiting_review=waiting_review)
        _sync_finished(owner, [result])
    if not show_progress:
        return
    elapsed = max(0, int((now - pending['started']).total_seconds()))
    progress = st.status(f'Syncing replies via Outlook Classic · {elapsed}s elapsed', expanded=True)
    if importing:
        progress.write('Importing sent invitations and matching replies.')
    else:
        progress.write({'folder': 'Waiting for Outlook Classic to check the selected folder and Sent Items.',
                        'sent': 'Waiting for Outlook Classic to check Sent Items.'}.get(
                            pending.get('scope'), 'Waiting for Outlook Classic to check the Inbox and Sent Items.'))
        progress.caption('Allow the browser to open the Windows helper and complete any Outlook sign-in prompt.')


def _helper_device(engine, owner):
    if is_test_instance():
        return None
    return next(iter(outlook_tracking_ui._windows_devices(engine, owner, cloud_mode())), None)


def _queue_header(engine, workspace, owner):
    key = 'reply_tracker:' + workspace
    busy = bool(st.session_state.get(SYNC_PENDING))
    helper = _helper_device(engine, owner)
    with st.container(key='reply_tracker_header', horizontal=True, horizontal_alignment='distribute',
                      vertical_alignment='center'):
        with st.container(width='content'):
            st.title('Track replies')
        with st.container(horizontal=True, vertical_alignment='center', width='content', gap='small'):
            add = st.button('Add correspondence', icon=':material/edit_note:', key=key + ':add_correspondence',
                            help='Record correspondence manually or import it from a CSV or Excel file.')
            sync = st.button('Sync replies', icon=':material/sync:',
                             key=key + (':sync_outlook' if helper else ':sync'), disabled=busy)
    if add:
        opened()
        st.session_state[REQUEST] = {'workspace': workspace, 'owner': owner, 'correspondence': True,
                                     'token': str(uuid.uuid4())}
        st.rerun()
    if sync and not busy:
        if helper:
            helper_relay.wake()
        opened()
        st.session_state[REQUEST] = {'workspace': workspace, 'owner': owner, 'token': str(uuid.uuid4()),
                                    'scan' if helper else 'setup': True}
        st.rerun()
    if helper and helper['last_seen']:
        st.caption('Last Outlook check · ' + _when(helper['last_seen']))


@st.fragment
def _queue(store, settings, engine, workspace, audience, owner):
    principal = current()
    if (not principal or principal.email != owner or st.session_state.get('screen') != 'Track replies'
            or st.session_state.get('workspace') != workspace):
        st.rerun()
    key = 'reply_tracker:' + workspace
    if is_test_instance():
        st.caption('Sample correspondence is fictitious.')
        if st.button('Load sample replies', icon=':material/science:', key=key + ':samples'):
            from prism.test_correspondence import load_samples
            try:
                count = load_samples(store, workspace)
            except (ValueError, SQLAlchemyError):
                st.error('Sample correspondence could not be loaded. Try again.')
            else:
                st.toast(f'{count} sample invitations loaded.' if count else 'Sample invitations have already been loaded.')

    rows = reply_tracker.list_rows(engine, workspace, audience)
    review_queues = _review_queue(engine, workspace, audience)
    review, sent_review, import_review = review_queues
    views = {
        'sent': ('All invited candidates', [row for row in rows if row['sent_at']]),
        'attention': ('Needs attention', [row for row in rows if _attention(row)]),
        'awaiting': ('Awaiting reply', [row for row in rows if _awaiting(row)]),
    }
    view_key = ATTENTION_VIEW.format(workspace=workspace)
    view = st.session_state.get(view_key, 'sent')
    for column, (name, (label, invitations)) in zip(st.columns(len(views)), views.items()):
        count = len(invitations)
        if name == 'sent':
            # A candidate can have older invitations under a different email address.
            count = len({('candidate', row['candidate_id']) if row['candidate_id'] else ('contact', row['contact_id'])
                         for row in invitations})
        elif name == 'attention':
            count = _attention_total(invitations, review_queues)
        column.button(f'{label}\n\n**{count:,}**', width='stretch', wrap=True, key=key + ':card:' + name,
            help='Counts each invited candidate once, across all outreach statuses.' if name == 'sent' else None,
            type='primary' if name == view else 'secondary',
            on_click=st.session_state.update, args=({view_key: name},))
    if view != 'attention' and (review or sent_review or import_review):
        st.caption(f'{len(review) + len(sent_review) + len(import_review):,} emails to match in Needs attention.')

    reason, since = None, None
    with st.container(horizontal=True, vertical_alignment='bottom', key='reply_tracker_filters'):
        query = search_input('Search correspondence', placeholder='Candidate, organisation or subject',
                             key=key + ':query')
        outreach_status = st.selectbox('Outreach status', [None, *OUTREACH_STATUSES, REMOVED_FROM_OUTREACH],
            format_func=lambda value: value or 'All outreach statuses', key=key + ':outreach_status',
            help=INVITED_FILTER_HELP + '\n\n' + '\n\n'.join(f'**{status}**: {text}' for status, text in STATUS_TOOLTIP))
        if view == 'attention':
            reason = st.selectbox('Reason', [None, *ATTENTION_REASONS.values()], persist_state='session',
                format_func=lambda value: value or 'All reasons', key=key + ':reason')
        else:
            since = st.date_input('Sent on or after', value=None, max_value=datetime.now(SGT).date(), key=key + ':since')
        with st.container(width='content'):
            columns, hidden = (ATTENTION_COLUMNS, ('subject', 'sender')) if view == 'attention' else (REPLY_COLUMNS, ('subject',))
            headings = column_toolbar(columns, key=key + ':' + view, hidden=hidden)

    visible = []
    search = query.strip().casefold()
    matched_statuses = outreach_filter_statuses(outreach_status)
    # The default view includes correspondence recorded before any invitation.
    # The All invited candidates scorecard counts distinct candidates with a recorded send.
    for row in rows if view == 'sent' else views[view][1]:
        if outreach_status is not None and row['contact_status'] not in matched_statuses:
            continue
        if reason is not None and _attention_reason(row)[0] != reason:
            continue
        if since and (not row['sent_at'] or _date(row['sent_at']).date() < since):
            continue
        if search not in ' '.join(str(row[field]) for field in ('name', 'organization', 'subject')).casefold():
            continue
        visible.append(row)

    visible_by_id = {row['id']: row for row in visible}
    selection_key = key + ':selected'
    selected_ids = [identifier for identifier in st.session_state.get(selection_key, []) if identifier in visible_by_id]
    st.session_state[selection_key] = selected_ids
    matches = []
    # Review rows have no assigned outreach status until they are matched.
    if view == 'attention' and outreach_status is None:
        matches = [*_sent_match_rows(sent_review, search), *_match_rows(review, search),
                   *_import_match_rows(import_review, search)]
        if reason is not None:
            matches = [row for row in matches if row['attention_reason'] == reason]
    match_ids = {row['id'] for row in matches}

    def deselect(identifier):
        st.session_state[selection_key] = [selected_id for selected_id in st.session_state.get(selection_key, [])
                                           if selected_id != identifier]

    def open_row(identifier):
        if identifier in match_ids:
            opened()
            st.session_state[REQUEST] = {'match': identifier,
                'workspace': workspace, 'owner': owner, 'token': str(uuid.uuid4())}
            st.rerun()
            return
        deselect(identifier)
        _open(visible_by_id[identifier], workspace)

    if visible or matches:
        if any(not row['sent_at'] for row in visible):
            st.caption('A blank Sent on date means there is no recorded invitation for that correspondence.')
        date_note = 'Quoted Sent time from the Outlook follow-up. The original received time is unavailable.'
        grid_rows = [{'id': row['id'], **{field: row.get(field) or '' for _, field in REPLY_COLUMNS},
                      '_display': {'sent_at': _when(row.get('sent_at')),
                                   'received_at': _when(row.get('received_at')) +
                                       (' (quoted)' if row.get('received_at_quoted') else '')},
                      '_tooltips': {'contact_status': STATUS_TOOLTIP,
                                    'received_at': date_note if row.get('received_at_quoted') else ''}}
                     for row in visible]
        if view == 'attention':
            for record, row in zip(grid_rows, visible):
                record['attention_reason'], record['match_actions'] = _attention_reason(row)
        render_table([*matches, *grid_rows], headings,
                     key=key + ':table', selected=selected_ids, label='Track replies',
                     on_selection=lambda ids: st.session_state.update({selection_key: ids}), on_row_open=open_row)
    else:
        if view == 'attention':
            st.info('No correspondence matches this view.')
        else:
            empty = 'No correspondence matches this view.' if view == 'sent' and any(not row['sent_at'] for row in rows) else 'No invitations match this view.'
            st.info(empty if rows else 'Sent invitations and manually added correspondence will appear here.')
    selected = [visible_by_id[identifier] for identifier in selected_ids]
    row = selected[0] if len(selected) == 1 else None
    unavailable = any(not item['status_contact_id'] or item['blocked'] for item in selected)
    with st.bottom.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
        st.caption(f'{len(selected):,} selected · {len(visible) + len(matches):,} correspondence records')
        with st.container(horizontal=True, width='content', gap='xsmall'):
            if st.button('Review reply' if view == 'attention' and cloud_mode() else 'Open correspondence',
                         disabled=row is None, key=key + ':open'):
                open_row(row['id'])
            targets = outlook_messages.targets(engine, row['id']) if row else {}
            target = next(iter(targets.values())) if len(targets) == 1 else None
            outlook_tracking_ui.open_message_button(engine, target, key=key + ':open_outlook',
                on_open=partial(deselect, row['id']) if target else None,
                unavailable='Choose a specific email in Correspondence history.' if len(targets) > 1 else
                    'Select one correspondence record linked to an Outlook email.')
            if view == 'attention' and st.button(
                    'Interpret replies using AI', icon=':material/auto_awesome:',
                    disabled=not any(reply_interpretation.eligible(item) for item in selected), key=key + ':interpret',
                    help='Send saved reply text to your configured model and save supported outreach statuses for open invitations.'):
                _interpret_selected(engine, settings, workspace, owner, selected)
            if st.button('Update selected outreach status', type='primary', icon=':material/edit:',
                         disabled=not selected or unavailable, key=key + ':update_status',
                         help='Select current, unblocked candidates to update their outreach status.'):
                opened()
                st.session_state[REQUEST] = {'workspace': workspace, 'owner': owner, 'token': str(uuid.uuid4()),
                    'selection': {item['status_contact_id']: item for item in selected}}
                st.rerun()
            if st.button('Delete correspondence', icon=':material/delete:', disabled=not selected,
                         key=f'reply_delete_{workspace}', help='Delete the saved correspondence for the selected rows from PRISM.'):
                opened()
                st.session_state[REQUEST] = {'workspace': workspace, 'owner': owner, 'token': uuid.uuid4().hex,
                                             'delete_selection': {item['id']: item for item in selected}}
                st.rerun()

def _interpret_selected(engine, settings, workspace, owner, selected):
    from sourcing.providers import Providers, UsageLimitReached

    counts = Counter()
    warning = ''
    with st.spinner('Interpreting selected replies…', show_time=True):
        try:
            providers = Providers(settings, workspace)
            for row in selected:
                counts[reply_interpretation.interpret_reply(engine, providers, row)] += 1
        except UsageLimitReached:
            warning = 'The model request limit was reached.'
        except (ValueError, KeyError, IndexError, TypeError, RuntimeError):
            warning = 'The configured model could not finish. Check its credential and model in Settings.'
        except SQLAlchemyError:
            warning = 'PRISM could not save one of the decisions. Try again.'
    counts['Skipped'] += len(selected) - counts.total()
    if any(counts[status] for status in reply_interpretation.SUGGESTED_STATUSES):
        st.session_state['prism:tracking_dirty:' + workspace] = True
    opened()
    st.session_state[REQUEST] = {'workspace': workspace, 'owner': owner, 'interpretation': counts, 'warning': warning}
    st.rerun()


def _open(row, workspace):
    from prism.access import actor
    opened()
    st.session_state[REQUEST] = {'row': row, 'workspace': workspace, 'token': str(uuid.uuid4()), 'owner': actor()}
    st.rerun()


def _dismiss():
    if st.session_state.pop(REQUEST, None) is not None:
        closed()


@managed_dialog('AI interpretation report', on_dismiss=_dismiss)
def _interpretation_report(request):
    counts = request['interpretation']
    if request['warning']:
        st.warning(request['warning'])
    for labels in (('Accepted', 'Declined', 'Needs follow-up'), ('Still unclear', 'Skipped')):
        for column, label in zip(st.columns(len(labels)), labels):
            column.metric(label, counts['Needs review' if label == 'Still unclear' else label])
    if cloud_mode() and counts['Skipped']:
        st.caption('For replies without saved text, open Review reply to load the email from Outlook or paste the reply.')
    if st.button('Close', key='reply:interpretation_close'):
        close_dialog()


def _match_history(engine, invitation, key):
    invitation_id = invitation['id']
    history = [event for event in responses.history(engine, invitation_id)
               if event['action'] not in (*HISTORY_SUMMARIES, 'decision')]
    if not history:
        st.caption('No correspondence recorded for this invitation.')
        return
    texts = outlook_messages.message_texts(engine, invitation_id)
    targets = outlook_messages.targets(engine, invitation_id)
    for event in sorted(history, key=_history_order, reverse=True):
        with st.container(border=True, gap='xxsmall'):
            st.caption(' · '.join(filter(None, (event['reply_status'], _when(_history_date(event))))))
            body, _ = _email_parts(texts.get(event['id'], {}).get('message_text') or event['notes'] or '')
            if body:
                _compact_correspondence(body)
            if target := targets.get(event['id']):
                outlook_tracking_ui.open_message_button(engine, target, key=key + ':history:' + event['id'])


def _match_message(item, kind, owner):
    if kind == 'import-match':
        record = item['record']
        return dict(type=record['kind'].capitalize(), address_label='Candidate email', addresses=[record['email']],
                    subject=record['subject'], date=record['date'], date_label='Date', name=record['name'],
                    status=record['status'], body=record['notes'], location=record['location'])

    if kind == 'sent-match':
        mail, follow_up, addresses, sent_at = _sent_review_details(item)
        message = dict(type='Sent follow-up' if follow_up else 'Sent invitation', address_label='To',
                       addresses=addresses, date=sent_at, date_label='Sent', sender=mail.get('sender', ''))
    else:
        mail = json.loads(item['payload'])
        follow_up = False
        message_type = 'Delivery failed' if mail.get('delivery_failure') else 'Automatic reply' if mail.get('automatic') else 'Candidate reply'
        message = dict(type=message_type, address_label='From', addresses=[mail['sender']],
                       date=mail['received_at'], date_label='Received')

    owns_mailbox = item['mailbox_owner'] == owner
    target = outlook_messages.synced_target(mail, item['device_id']) if owns_mailbox and item['mailbox_active'] else None
    body = (mail.get('message_text') or '') if owns_mailbox and not cloud_mode() else ''
    message.update(subject=mail['subject'], target=target, body=body, truncated=bool(mail.get('text_truncated')))
    if follow_up and body and mail.get('sender'):
        for address in message['addresses']:
            quote = quoted_reply(body, address, mail['sender'])
            if quote and (reply_text := authored_reply(quote[2])):
                message.update(quoted_address=address, quoted_reply=reply_text)
                break
    return message


def _match_address_line(label, addresses, flagged=()):
    values = ', '.join(f'<mark class="match-address-warning">{escape(address)}</mark>' if address in flagged
                       else escape(address) for address in addresses)
    st.html(f'<div class="match-address-line">{escape(label)}{values}</div>')


def _render_match_email(engine, message, key, invitation_addresses):
    st.subheader('Email to review')
    st.caption(' · '.join(filter(None, (message['type'], message.get('status')))))
    if message.get('name'):
        st.text(message['name'])
    quoted_address = message.get('quoted_address')
    missing_match = not any(address.strip().casefold() in invitation_addresses for address in message['addresses'])
    flagged = {address for address in message['addresses'] if address.strip().endswith('.')
               or (missing_match and (not quoted_address or address == quoted_address))}
    if quoted_address and quoted_address.strip().casefold() not in invitation_addresses:
        flagged.add(quoted_address)
    _match_address_line(message['address_label'] + ': ', message['addresses'], flagged)
    if message.get('sender'):
        st.text('From: ' + message['sender'])
    st.text(f"Subject: {message['subject']}\n{message['date_label']}: {_when(message['date']) or 'Date unavailable'}")

    if message['body']:
        if quoted_address:
            _match_address_line('Quoted reply from ', [quoted_address], flagged)
            excerpt = message['quoted_reply']
        else:
            st.caption('Imported excerpt' if 'location' in message else 'Message excerpt')
            excerpt = _email_parts(message['body'])[0]
        if len(excerpt) > 320:
            excerpt = excerpt[:320].rsplit(maxsplit=1)[0] + '…'
        _compact_correspondence(excerpt)
    else:
        st.caption('No message excerpt is available.')

    with st.container(horizontal=True, gap='small'):
        if 'location' in message:
            if message['location']:
                st.link_button('Open in Outlook', message['location'])
        else:
            outlook_tracking_ui.open_message_button(engine, message['target'], key=key + ':original',
                unavailable='Use the connected mailbox or the paired Windows PC to open the original email.')
        if message['body']:
            with st.popover('View full message'):
                with st.container(height=260, border=False):
                    _compact_correspondence(message['body'])
                if message.get('truncated'):
                    st.caption('Preview limited to 24,000 characters. Open in Outlook for the full email.')


def _match_review_reason(item, kind, message, choices):
    if kind == 'sent-match' and item['reason'] == outlook_tracking.OUTGOING_REVIEW_REASON:
        reason = 'The Outlook thread matches an original invitation. The follow-up went to a different address.'
        if message.get('quoted_address'):
            reason += ' A quoted reply came from ' + message['quoted_address'] + '.'
        return reason
    if kind == 'reply-match' and choices:
        if not any(choice['recipient_email'].casefold() == message['addresses'][0].casefold() for choice in choices.values()):
            return 'The reply came from a different address than the eligible invitations.'
    return item['reason']


@managed_dialog('Match correspondence', width='large', on_dismiss=_dismiss)
def _review_match(engine, workspace, audience, request):
    principal = current()
    if not principal or principal.email != request['owner']:
        _dismiss()
        st.rerun()
    kind, identifier = request['match'].split(':', 1)
    key = 'reply:match:' + request['token']
    if kind == 'import-match':
        item = next((item for item in importer.review_rows(engine, audience) if item['id'] == identifier), None)
        choices = importer.review_choices(engine, workspace, audience, item['record']) if item else {}
    else:
        item, choices = next((entry for entry in outlook_tracking_ui.review_items(engine, audience, sent=kind == 'sent-match')
                               if entry[0]['id'] == identifier), (None, {}))
    if item is None:
        st.info('This email is no longer awaiting review.')
        if st.button('Close', key=key + ':close'):
            close_dialog()
        return

    message = _match_message(item, kind, principal.email)
    st.info(_match_review_reason(item, kind, message, choices))
    if message['type'] == 'Sent follow-up':
        if re.match(r'^(?:fw|fwd)\s*:', message['subject'], re.I):
            st.caption('This email was forwarded. Check whether it invites the new recipient separately.')
        if any(address.endswith('.') for address in message['addresses']):
            st.caption('A recipient address ends with a period. Check it before linking.')

    def invitation_label(invitation_id):
        invitation = choices[invitation_id]
        return ' · '.join((invitation['name'], invitation['recipient_email'], invitation['subject'],
                           _when(invitation['sent_at']) or 'Prepared ' + _when(invitation['created_at'])))

    email_panel, invitation_panel = st.columns(2, border=True)
    with invitation_panel:
        st.subheader('Invitation to link')
        selected = None
        if len(choices) > 1:
            selected = st.selectbox('Choose an invitation', list(choices), index=None, key=key + ':invitation',
                                    placeholder='Compare eligible invitations', format_func=invitation_label)
        elif choices:
            selected = next(iter(choices))
            st.caption('Suggested match')
        else:
            st.write('No eligible invitation for this email.')
        invitation = choices.get(selected)
        if invitation:
            st.text(' · '.join(filter(None, (invitation['name'], invitation['organization']))))
            original = invitation['recipient_email']
            exact_address = original.strip().casefold() in {address.strip().casefold() for address in message['addresses']}
            _match_address_line('Original email: ', [original], [original] if not exact_address or original.strip().endswith('.') else ())
            st.text('Subject: ' + invitation['subject'])
            st.text('Sent: ' + _when(invitation['sent_at']) if invitation['sent_at']
                    else 'Prepared: ' + _when(invitation['created_at']))
            st.caption('Email address matches the invitation.' if exact_address
                       else 'Email address differs from the invitation.')
            if outlook_tracking._subject(invitation['subject']) != outlook_tracking._subject(message['subject']):
                st.caption('Subject differs from the invitation.')
            if message['type'] == 'Sent follow-up' and len(message['addresses']) > 1:
                st.caption('The follow-up has multiple recipients. Check the intended candidate before linking.')
            history = st.expander('View history', key=key + ':history:' + selected, on_change='rerun')
            if history.open:
                with history, st.container(height=260, border=False):
                    _match_history(engine, invitation, key)
    with email_panel:
        comparison = (invitation,) if invitation else choices.values()
        _render_match_email(engine, message, key, {choice['recipient_email'].strip().casefold() for choice in comparison})

    if invitation:
        st.caption(f"PRISM will record the {message['type'].lower()} under this invitation.")
    imported = kind == 'import-match'
    with st.container(horizontal=True, vertical_alignment='center', key='match_correspondence_actions'):
        confirm = st.button('Link to ' + invitation['name'] if invitation else 'Link correspondence',
                            type='primary', disabled=invitation is None, key=key + ':confirm')
        if st.button('Review later', key=key + ':close'):
            close_dialog()
            return
        with st.popover('Dismiss from queue'):
            st.write('Remove this item from Needs attention? It will not be linked to an invitation.')
            ignore = st.button('Confirm dismissal', key=key + ':ignore')
    if not (confirm or ignore):
        return
    try:
        if imported:
            importer.resolve_review(engine, workspace, audience, identifier, selected if confirm else None)
        elif kind == 'sent-match':
            outlook_tracking.review_sent(engine, identifier, selected if confirm else None)
        elif confirm:
            outlook_tracking.apply_reply(engine, identifier, invitation_id=selected, manual=True)
        else:
            outlook_tracking.ignore_reply(engine, identifier)
    except ValueError as exc:
        st.error(str(exc))
    except SQLAlchemyError:
        st.error('PRISM could not save this review. Try again.')
    else:
        if confirm:
            st.session_state['prism:tracking_dirty:' + workspace] = True
        _finish('Correspondence matched.' if confirm else 'Import row dismissed.' if imported else 'Email ignored.')


@managed_dialog('Reply sync summary', on_dismiss=_dismiss)
def _sync_summary(request):
    review_total = 0
    for result in request['results']:
        st.subheader(result['source'])
        if 'state' in result:
            states = {'complete': 'Scan completed', 'partial': 'Scan incomplete',
                      'failed': 'Scan failed', 'cancelled': 'Scan cancelled'}
            st.write(states[result['state']])
            scope = {'inbox': 'Inbox and Sent Items', 'sent': 'Sent Items',
                     'folder': (result['folder'] or 'Selected folder') + ' and Sent Items'}[result['scope']]
            until = result['started'].astimezone(SGT)
            since = until - timedelta(days=result['days'])
            st.caption(f'{scope} · {since:%d %b %Y} to {until:%d %b %Y} SGT')
        counts = result.get('counts')
        if result['warning']:
            st.warning(result['warning'])
        if counts is None:
            continue
        if not any(counts.values()) and not result['warning']:
            st.write('No new links, replies or review items were recorded.')
        left, right = st.columns(2)
        left.metric('Invitations matched', counts.get('invitations', 0))
        right.metric('Replies recorded', counts.get('replies', 0))
        if follow_ups := counts.get('follow_ups', 0):
            st.write(f'Sent follow-ups recorded · {follow_ups:,}')
        if counts.get('accepted') or counts.get('declined'):
            st.write(f"Reply decisions · {counts.get('accepted', 0):,} accepted · {counts.get('declined', 0):,} declined")
        st.write(f"New matches to review · {counts.get('sent_review', 0):,} sent invitations and "
                 f"{counts.get('reply_review', 0):,} replies")
        if decisions := counts.get('decision_review', 0):
            st.write(f'Reply decisions to review · {decisions:,}')
        review_total += result['waiting_review']
    with st.container(horizontal=True):
        if review_total and st.button('Go to Needs attention', type='primary', key='reply:sync_review'):
            show_attention(request['workspace'])
            _dismiss()
            st.rerun()
        if st.button('Close', key='reply:sync_close'):
            close_dialog()


def _request_helper_update(engine, workspace, owner):
    """Open the update reminder once per session and after each sync, never over another window."""
    from outreach.desktop_helper import helper_update_message

    if REQUEST in st.session_state or SYNC_PENDING in st.session_state or dialog_is_open():
        return
    device = _helper_device(engine, owner)
    if not device or not (message := helper_update_message(device)):
        return
    reminder = (device['id'], message)
    if st.session_state.get(HELPER_REMINDED) != reminder:
        st.session_state[HELPER_REMINDED] = reminder
        opened()
        st.session_state[REQUEST] = {'workspace': workspace, 'owner': owner, 'helper_update': device['id'], 'message': message}


@managed_dialog('Update your Windows helper', width='small', on_dismiss=_dismiss)
def _helper_update(engine, request):
    from outreach.desktop_helper import helper_update_message, installed_helper_version
    from outreach.helper_download import render_helper_download

    st.write(request['message'])
    st.caption('Exit the PRISM reply tracker from the Windows tray, then run the downloaded file.')
    render_helper_download(key='reply_tracker:helper_update:download')
    with st.container(horizontal=True, horizontal_alignment='right'):
        installed = st.button('I’ve installed it', type='primary', key='reply_tracker:helper_update:installed')
        later = st.button('Later', key='reply_tracker:helper_update:later',
                          help='You can also download it from Settings → Reply tracking.')
    if installed:
        if found := installed_helper_version():
            if helper_update_message({'version': found}):
                st.error(f'This PC still has version {found}. Run the downloaded file, then try again.')
                return
        else:
            # This PRISM cannot see the PC. The helper reports its version again at the next sync.
            outlook_tracking.forget_helper_version(engine, request['helper_update'])
    if installed or later:
        close_dialog()


@managed_dialog('Connect a mailbox', width='small', on_dismiss=_dismiss)
def _setup_mailbox():
    if is_test_instance():
        st.write('PRISM Test uses sample correspondence. Select **Load sample replies** to try reply tracking.')
    else:
        st.write('Set up Outlook Classic in **Settings → Reply tracking** to sync replies.')
    if st.button('Open Reply tracking settings', type='tertiary', icon=':material/arrow_forward:', icon_position='right'):
        from prism.shell import navigate
        st.session_state['prism:settings_section'] = 'Reply tracking'
        navigate('Settings')
        st.rerun()


def _folder_options(engine, device, request, saved, scan_request, days):
    lookup = request['folder_request']
    folders = outlook_folders.catalog(engine, device, lookup)
    if folders:
        labels = Counter(item['label'] for item in folders)
        options = outlook_folders.scan_options(engine, device, folders, request=scan_request, days=days)
        for index, option in enumerate(options, start=1):
            option['saved'] = (option['choice'] == saved.get('choice') or
                               option['label'] == saved.get('label') and labels[option['label']] == 1)
            if labels[option['label']] > 1:
                option['label'] += f' ({index})'
        return sorted(options, key=lambda item: item['label'].casefold())
    if folders == []:
        st.info('No Outlook folders were found. You can still scan Sent Items.')
        return []
    elif responses._now() < request['folder_started'] + FOLDER_LIST_WAIT:
        st.info('Loading Outlook folders…')
        outlook_tracking_ui.outlook_scan_controls(key='reply:folder_poll:' + lookup, poll=True)
    else:
        st.warning('The folder list did not arrive. Open Outlook Classic and check that Windows helper 2.6.12 or later is installed.')
    if st.button('Back', key='reply:folder_back:' + lookup):
        request.pop('folder_started', None)
        request.pop('folder_request', None)
        st.rerun()


@managed_dialog('Choose what to scan', width='small', on_dismiss=_dismiss)
def _scan_options(engine, request):
    owner, token, workspace = request['owner'], request['token'], request['workspace']
    principal = current()
    if not principal or principal.email != owner or st.session_state.get(SYNC_PENDING):
        _dismiss()
        st.rerun()
    helper = _helper_device(engine, owner)
    if not helper:
        st.info('Connect a mailbox in Settings → Reply tracking before scanning.')
        if st.button('Close', key='reply:scan_close:' + token):
            close_dialog()
        return
    device = helper['id']
    if request.get('helper_id') != device:
        request['helper_id'] = device
        request.pop('folder_started', None)
        request.pop('folder_request', None)
        request.pop('list_request', None)
    saved = outlook_folders.saved_selection(engine, device, workspace) or {}
    label = saved.get('label', '')
    days = st.selectbox('Scan period', [30, 90, 180], format_func=lambda value: f'Last {value} days',
                        key='reply:scan_days:' + token)
    scan_request = request.setdefault('scan_request', uuid.uuid4().hex)
    folders = None
    if request.get('folder_started'):
        folders = _folder_options(engine, device, request, saved, scan_request, days)
        if folders is None:
            return
    choice = saved.get('choice')
    lookup = request.setdefault('list_request', uuid.uuid4().hex)
    links = {scope: outlook_folders.action_uri(engine, device, 'check', scope=scope,
                request=scan_request, days=days) for scope in ('inbox', 'sent')}
    links['folder'] = (outlook_folders.action_uri(engine, device, 'check', scope='folder',
        choice=choice, request=scan_request, days=days) if choice and folders is None else '')
    links['list'] = outlook_folders.action_uri(engine, device, 'list', request=lookup)
    action = outlook_tracking_ui.outlook_scan_controls(key='reply:scan_choices:' + lookup, links=links,
        folder_name=outlook_folders.display_path(label), folders=folders) or {}
    st.caption('With no folder selected, the second option scans Sent Items only.')
    if label and not choice and folders is None:
        st.caption('Reselect the saved folder once to confirm its Outlook location.')
    scope, result = action.get('scope'), action.get('result')
    if result == 'requested' and scope == 'folders':
        request['folder_started'] = responses._now()
        request['folder_request'] = request.pop('list_request')
        st.rerun()
    if result == 'other-device':
        st.info('Start the scan on the Windows PC paired with Outlook Classic.')
    elif result == 'blocked':
        st.warning('The browser could not open the Windows helper. Allow it to open the helper, then try again.')
    started = result == 'requested' and scope in ('inbox', 'folder', 'sent')
    if not started:
        return

    now = responses._now()
    wait = OUTLOOK_WAIT if days == 30 else timedelta(minutes=10)
    pending = {'owner': owner, 'device': device, 'scope': scope, 'started': now,
               'deadline': now + wait, 'request': scan_request, 'days': days, 'folder': ''}
    outlook_tracking.record_scan_start(engine, owner, workspace, pending)

    selected_folder = outlook_folders.display_path(label)
    if folders is not None and scope == 'folder' and action.get('choice'):
        selected_folder = next((folder['path'] for folder in folders if folder['choice'] == action['choice']), selected_folder)
        outlook_folders.remember_selection(engine, device, workspace, request['folder_request'], action['choice'])

    if scope == 'folder':
        pending['folder'] = selected_folder
    st.session_state[SYNC_PENDING] = pending
    _dismiss()
    st.rerun()


def _finish(message):
    _dismiss()
    st.toast(message)
    st.rerun()


@managed_dialog('Delete correspondence', on_dismiss=_dismiss)
def _delete_correspondence(engine, workspace, audience, request):
    principal = current()
    if not principal or principal.email != request['owner']:
        _dismiss()
        st.rerun()
    selected = request['delete_selection']
    count = len(selected)
    label = 'thread' if count == 1 else 'threads'
    st.write(f'Permanently delete {count:,} correspondence {label} from PRISM?')
    st.caption('Future Outlook syncs won’t restore deleted correspondence.')
    with st.container(height=240 if count > 6 else 'content'):
        for row in selected.values():
            st.text(' · '.join(filter(None, (row['name'], row['subject']))))
    with st.container(horizontal=True, horizontal_alignment='right'):
        if st.button('Cancel', key='reply:delete_cancel'):
            close_dialog()
            return
        confirmed = st.button('Delete selected', icon=':material/delete:', type='primary', key='reply_delete_confirm')
    if confirmed:
        try:
            count = reply_tracker.delete_correspondence(engine, workspace, audience, selected)
        except ValueError as exc:
            st.error(str(exc))
        except SQLAlchemyError:
            st.error('The correspondence could not be deleted. Try again.')
        else:
            st.session_state[f'reply_tracker:{workspace}:selected'] = []
            st.session_state[f'prism:tracking_dirty:{workspace}'] = True
            _finish(f'Deleted {count:,} correspondence {label}.')


@managed_dialog('Add correspondence', width='large', on_dismiss=_dismiss)
def _add_correspondence(engine, workspace, audience, request):
    principal = current()
    if not principal or principal.email != request['owner']:
        _dismiss()
        st.rerun()

    method = st.segmented_control('Entry method', ['Add manually', 'Import file'], default='Add manually',
                                  required=True, key='reply:correspondence:method:' + request['token'])
    if method == 'Add manually':
        _manual_correspondence(engine, workspace, audience, request)
    elif st.session_state.get(SYNC_PENDING):
        st.info('Wait for reply sync to finish before importing correspondence.')
    else:
        _import_correspondence(engine, workspace, audience, request)


def _import_correspondence(engine, workspace, audience, request):
    def complete(counts):
        st.session_state['prism:tracking_dirty:' + workspace] = True
        if counts['Needs attention']:
            st.session_state[f'reply_tracker:{workspace}:scorecard'] = 'attention'
        _finish(f"{counts['Ready']:,} imported · {counts['Needs attention']:,} to review · "
                f"{counts['Statuses updated']:,} outreach statuses updated · {counts['Duplicate']:,} duplicates skipped")

    import_ui.render(engine, workspace, audience, request, complete)


@managed_dialog('Update outreach status', on_dismiss=_dismiss)
def _update_status(engine, audience, request):
    principal = current()
    if not principal or principal.email != request['owner']:
        _dismiss()
        st.rerun()
    selection = request['selection']
    count = len(selection)
    st.write(f'Update {count:,} selected candidate' + ('.' if count == 1 else 's.'))
    st.text('\n'.join(row['name'] for row in selection.values()))
    with st.form('reply:bulk-status:' + request['token']):
        status = st.selectbox('New outreach status', OUTREACH_STATUSES, index=None,
                              placeholder='Select outreach status', help=OUTREACH_STATUS_HELP)
        if st.form_submit_button('Apply status', type='primary'):
            if status is None:
                st.error('Select an outreach status before saving.')
                return
            try:
                update_contact_status(engine, list(selection), status, audience,
                    expected_versions={key: row['contact_version'] for key, row in selection.items()},
                    invitation_emails={key: row['status_contact_email'] for key, row in selection.items()})
            except ValueError as exc:
                st.error(str(exc))
            except SQLAlchemyError:
                st.error('The outreach status could not be saved. Please try again.')
            else:
                st.session_state['prism:tracking_dirty:' + request['workspace']] = True
                _finish(f'Updated outreach status for {count:,} candidate' + ('.' if count == 1 else 's.'))


def _complete_reply_review(engine, request, latest, message):
    row, token = request['row'], request['token']
    try:
        responses.record(engine, row['id'], reply_status=latest['reply_status'], outcome=latest['outcome'],
            notes=latest['notes'], follow_up=False, received_at=_date(latest['received_at']),
            request_id=str(uuid.uuid5(uuid.UUID(token), 'follow_up:' + latest['id'])),
            expected_revision=row['revision'], action='follow_up')
    except ValueError as exc:
        st.error(str(exc))
    except SQLAlchemyError:
        st.error('The follow-up could not be saved. Please try again.')
    else:
        _refresh_details(engine, request, message)


def _manual_correspondence(engine, workspace, audience, request):
    if 'contacts' not in request:
        request['contacts'] = reply_tracker.correspondence_contacts(engine, workspace, audience)
        request['sent'] = [row for row in reply_tracker.list_rows(engine, workspace, audience)
                           if row['sent_at'] and row['current_contact']]
    people = request['contacts']
    if not people:
        st.info('Add a candidate to Outreach contacts before recording correspondence.')
        return
    token = request['token']
    contact_id = st.selectbox('Outreach candidate', list(people), index=None, placeholder='Search name or email',
        format_func=lambda value: ' · '.join(filter(None, (people[value]['name'],
            people[value]['organization'], people[value]['email']))), key='reply:manual:contact:' + token)
    if contact_id is None:
        return
    contact = people[contact_id]
    sent = {row['id']: row for row in request['sent'] if row['contact_id'] == contact_id}
    form_key = f'reply:manual:{token}:{contact_id}'
    invitation = st.selectbox('Related invitation', [None, *sent],
        format_func=lambda value: sent[value]['subject'] + ' · ' + _when(sent[value]['sent_at'])
        if value else 'No recorded invitation', key=form_key + ':invitation') if sent else None
    _correspondence_form(engine, workspace, audience, contact, sent.get(invitation), token, form_key)


def _correspondence_form(engine, workspace, audience, contact, invitation, token, form_key):
    current_status = outreach_status_label(contact['status'], contact.get('suppression_status'))
    with st.form(form_key):
        subject = '' if invitation else st.text_input('Subject', max_chars=998)
        left, right = st.columns(2)
        now = datetime.now(SGT)
        received_date = left.date_input('Received on', value=now.date(), max_value=now.date())
        received_time = right.time_input('Time (Singapore)', value=now.time().replace(second=0, microsecond=0), step=60)
        notes = st.text_area('Correspondence or notes', max_chars=4000, height=180)
        follow_up = st.checkbox('Follow-up needed')
        status = st.selectbox('Outreach status after saving', [None, *OUTREACH_STATUSES],
            disabled=current_status == 'Outreach blocked',
            format_func=lambda value: value or ('Keep ' + current_status if current_status else 'Keep current status'),
            help=OUTREACH_STATUS_HELP)
        if st.form_submit_button('Save correspondence', type='primary'):
            if received_date is None or received_time is None:
                st.error('Enter the date and time of the correspondence.')
                return
            try:
                reply_tracker.record_correspondence(engine, audience, contact, invitation=invitation,
                    subject=subject, notes=notes, reply_status='Replied',
                    outcome={'Accepted': 'Accepted', 'Declined': 'Declined', 'Needs follow-up': 'Follow-up needed'}.get(status, ''),
                    follow_up=follow_up, received_at=datetime.combine(received_date, received_time, tzinfo=SGT),
                    outreach_status=status, request_id=token)
            except ValueError as exc:
                st.error(str(exc))
            except SQLAlchemyError:
                st.error('The correspondence could not be saved. Please try again.')
            else:
                st.session_state['prism:tracking_dirty:' + workspace] = True
                _finish('Correspondence saved.' if status is None else 'Correspondence saved and outreach status updated.')


def _refresh_details(engine, request, message):
    row = request['row']
    workspace = request['workspace']
    refreshed = next((item for item in reply_tracker.list_rows(engine, workspace, row['contact_type'])
                      if item['id'] == row['id']), None)
    st.session_state['prism:tracking_dirty:' + workspace] = True
    if refreshed is None:
        _finish(message)
    request['row'] = refreshed
    st.toast(message)
    st.rerun()


@managed_dialog('Correspondence details', width='large', on_dismiss=_dismiss)
def _details(engine, request):
    principal = current()
    if not principal or principal.email != request['owner']:
        _dismiss()
        st.rerun()
    row, token = request['row'], request['token']
    st.subheader(escape(row['name']))
    status_line = 'Outreach status · ' + (row['contact_status'] or 'No status recorded')
    st.text(' · '.join(filter(None, (row.get('organization'), status_line))))
    st.text(' · '.join(filter(None, (row['subject'], row['recipient_email'],
                                    'Sent ' + _when(row['sent_at']) if row['sent_at'] else ''))))
    if _decision_review(row):
        st.warning(f"Outlook reply decision · {row['outcome']}. Review the reply and the saved outreach status.")
    history = responses.history(engine, row['id']) if row['revision'] is not None else []
    if not row['current_contact']:
        st.info('This invitation was sent to an earlier address. The outreach status is from the candidate’s current Outreach contact.'
                if row['status_contact_id'] else
                'The invitation is available as history. Its original address is no longer on the current Outreach list.')
    if row['blocked']:
        st.caption('Review the outreach restriction in Outreach contacts.')
    elif row['current_contact'] and is_test_instance():
        from prism.test_correspondence import is_sample_invitation
        if is_sample_invitation(row, request['workspace']):
            _simulation_controls(engine, request)

    _render_history(engine, request, history)
    with st.container(horizontal=True, vertical_alignment='bottom', key='correspondence_details_actions'):
        saved, status = row['contact_status'], None
        if row['status_contact_id'] and not row['blocked']:
            status = st.selectbox('Outreach status', OUTREACH_STATUSES,
                index=OUTREACH_STATUSES.index(saved) if saved in OUTREACH_STATUSES else None,
                placeholder='Select status', help=OUTREACH_STATUS_HELP, width=200, key='reply:status:' + token)
            if st.button('Save status', type='primary', key='reply:save_status:' + token,
                         disabled=status is None or status == saved):
                try:
                    update_contact_status(engine, [row['status_contact_id']], status, row['contact_type'],
                        expected_versions={row['status_contact_id']: row['contact_version']},
                        invitation_email=row['status_contact_email'])
                except ValueError as exc:
                    st.error(str(exc))
                except SQLAlchemyError:
                    st.error('The status could not be saved. Try again.')
                else:
                    st.session_state['prism:tracking_dirty:' + request['workspace']] = True
                    _finish('Outreach status updated.')
            needs_follow_up = row['current_contact'] and _attention(row) and _attention_reason(row)[0] == ATTENTION_REASONS['follow_up']
            if needs_follow_up and st.button('Follow-up addressed', key='reply:address_follow_up:' + token):
                try:
                    reply_tracker.address_follow_up(engine, row, token, status=status)
                except ValueError as exc:
                    st.error(str(exc))
                except SQLAlchemyError:
                    st.error('The follow-up could not be saved. Please try again.')
                else:
                    st.session_state['prism:tracking_dirty:' + request['workspace']] = True
                    _finish('Follow-up marked as addressed and outreach status updated.'
                            if status is not None and status != saved else 'Follow-up marked as addressed.')
        latest = next((event for event in history if event['action'] not in responses.NON_REPLY_ACTIONS), None)
        if (latest and _decision_review(row) and row['current_contact'] and
                st.button('Mark reply decision reviewed', key='reply:review_decision:' + token,
                          help='Also saves the outreach status if you changed it.')):
            try:
                reply_tracker.review_decision(engine, row, latest, token, status=status)
            except ValueError as exc:
                st.error(str(exc))
            except SQLAlchemyError:
                st.error('The review could not be saved. Please try again.')
            else:
                st.session_state['prism:tracking_dirty:' + request['workspace']] = True
                _finish('Reply decision reviewed and outreach status updated.'
                        if status is not None and status != saved else 'Reply decision reviewed.')


def _history_date(event):
    return event['recorded_at'] if event['action'] in ('follow_up', responses.FOLLOW_UP_ADDRESSED_ACTION) else event['received_at']


def _history_order(event):
    date = _date(_history_date(event))
    recorded = _date(event['recorded_at'])
    return date is not None, date or recorded, recorded, event['id']


def _email_parts(body):
    text = body.replace('\r\n', '\n').replace('\r', '\n').strip()
    boundary = QUOTED_THREAD.search(text)
    if boundary and boundary.start():
        main = re.sub(r'\n[ \t]*[-_]{3,}[ \t]*$', '', text[:boundary.start()].rstrip()).strip()
        if main:
            return main, text[boundary.start():].strip()
    return text, ''


def _history_label(event, invitation):
    if event == invitation:
        return 'Invitation sent'
    labels = {responses.SENT_ACTION: 'Sent follow-up', responses.INVITATION_NOTE_ACTION: 'Invitation note',
              responses.OUTLOOK_QUOTE_ACTION: 'Candidate reply (quoted)', responses.COPILOT_DECISION_ACTION: 'Copilot classification',
              'follow_up': 'Follow-up completed', responses.FOLLOW_UP_ADDRESSED_ACTION: 'Follow-up addressed'}
    return labels.get(event['action'], 'Candidate reply' if event['reply_status'] == 'Replied' else event['reply_status'])


def _render_history(engine, request, history):
    row = request['row']
    visible = sorted((event for event in history if event['action'] != 'decision'), key=_history_order, reverse=True)
    targets = outlook_messages.targets(engine, row['id']) if visible else {}
    texts = outlook_messages.message_texts(engine, row['id']) if visible else {}
    messages = [event for event in visible if event['action'] not in HISTORY_SUMMARIES]
    sent = [event for event in messages if event['action'] == responses.SENT_ACTION]
    invitation = next((event for event in sent if texts.get(event['id'], {}).get('original_invitation')),
                      sent[-1] if row['sent_at'] and sent else None)
    candidate_reply = next((event for event in messages if event['reply_status'] == 'Replied'
                            and event['action'] in responses.EMAIL_ACTIONS), None)
    latest_response = next((event for event in history if event['action'] not in responses.NON_REPLY_ACTIONS), None)
    failed = latest_response and latest_response['reply_status'] == 'Delivery failed'
    review_failure = failed and _event_attention(latest_response)
    awaiting = bool(row['sent_at'] and row['reply_status'] in ('Awaiting reply', 'Automatic reply'))
    if failed:
        title = 'Delivery failure'
        featured = next((event for event in messages if event['reply_status'] == 'Delivery failed'), latest_response)
    elif candidate_reply and _attention(row):
        title, featured = 'Reply to review', candidate_reply
    elif awaiting:
        title, featured = 'Awaiting reply', invitation
    else:
        featured = (messages or visible or [None])[0]
        title = 'Latest reply' if candidate_reply and featured == candidate_reply else 'Latest correspondence'

    with st.container(border=True, gap='small'):
        st.subheader(title)
        if featured:
            label = _history_label(featured, invitation)
            st.caption(' · '.join((label, _when(_history_date(featured)) or 'Date unavailable')))
            _render_correspondence_message(engine, request, featured, texts.get(featured['id'], {}),
                targets.get(featured['id']))
            if review_failure and row['current_contact']:
                if st.button('Mark delivery failure reviewed', key='reply:complete:' + request['token']):
                    _complete_reply_review(engine, request, latest_response, 'Delivery failure reviewed.')
        elif awaiting:
            st.caption('Invitation sent · ' + _when(row['sent_at']))
            st.text(row['subject'])
            st.caption('No message text was saved.')
        else:
            st.caption('No correspondence recorded.')

    earlier = [event for event in visible if event != featured]
    if earlier:
        after_featured = featured is None or _history_order(earlier[0]) > _history_order(featured)
        st.subheader('Other correspondence' if after_featured else 'Earlier correspondence')
    for event in earlier:
        label = _history_label(event, invitation)
        panel = st.expander(' · '.join((label, _when(_history_date(event)) or 'Date unavailable')),
                            key=f"reply:message:{request['token']}:{event['id']}", on_change='rerun')
        if panel.open:
            with panel:
                _render_correspondence_message(engine, request, event, texts.get(event['id'], {}), targets.get(event['id']))


def _render_correspondence_message(engine, request, event, mail, target):
    row = request['row']
    sources = {'outlook_helper': 'Outlook helper', 'microsoft_graph': 'Microsoft 365', 'copilot_import': 'Copilot import',
               'personal_link': 'Personal response link', 'simulation': 'Simulated correspondence'}
    source = sources.get(event['source'], 'Manual entry')
    provenance = source if event['source'] in ('personal_link', 'simulation') else source + ' · ' + event['actor']
    st.caption(' · '.join(filter(None, (('From ' + mail['sender']) if mail.get('sender') else '', provenance))))
    notes = event['notes']
    email_text = mail.get('message_text', '')
    key = f"reply:review:{request['token']}:{event['id']}"
    is_reply = event['reply_status'] == 'Replied' and event['action'] in responses.EMAIL_ACTIONS
    if is_reply and not email_text and target and target.kind == 'classic' and cloud_mode() and helper_relay.enabled_url():
        email_text = _preview_reply(engine, request, event, key)
    if cloud_mode() and event['source'] == 'outlook_helper' and not email_text:
        st.caption('Sync with the current Outlook helper to make the email text available in this workspace.')
    body, quoted = _email_parts(email_text or notes)
    if body:
        if event['source'] == 'copilot_import' and not email_text:
            st.caption('Imported summary')
        _compact_correspondence(body)
        if mail.get('text_truncated') or len(email_text) >= 23998:
            st.caption('The saved text is limited to the first 24,000 characters. Open Outlook for the full email.')
    elif event['action'] in responses.EMAIL_ACTIONS:
        st.caption('No message text was saved.')
    with st.container(horizontal=True, vertical_alignment='center', gap='small'):
        if target:
            outlook_tracking_ui.open_message_button(engine, target, key='reply:open_outlook:' + event['id'])
        if quoted:
            with st.popover('Quoted thread'):
                _compact_correspondence(quoted)
        if email_text and notes and notes.strip() != email_text.strip():
            with st.popover('Recorded notes'):
                _compact_correspondence(notes)
        if evidence := mail.get('decision_evidence'):
            with st.popover('Decision evidence'):
                _compact_correspondence(evidence)
        if event['source'] == 'manual' and event['action'] in responses.MANUAL_CORRESPONDENCE_ACTIONS:
            if row['current_contact']:
                _edit_correspondence(engine, request, event)
            if event['action'] in responses.EMAIL_ACTIONS:
                _link_original_email(engine, row['id'], event['id'], linked=bool(target))


def _preview_reply(engine, request, event, key):
    previews = request.setdefault('previews', {})
    state = previews.setdefault(event['id'], {})
    if 'body' in state:
        st.caption('Original reply text retrieved from Outlook Classic.')
        return state['body']
    if 'request' not in state:
        if not st.button('Show reply text', key=key + ':prepare',
                         help='Request the text of this email from your paired Windows Outlook helper.'):
            return ''
        try:
            identifier, uri = helper_relay.request_reply_text(engine, request['row']['id'], event['id'])
        except SQLAlchemyError:
            identifier = uri = ''
        if not identifier:
            st.warning('This reply could not be requested. Open it directly in Outlook.')
            return ''
        state.update(request=identifier, uri=uri)
    if st.button('Check for loaded reply', key=key + ':check'):
        try:
            pending, body = helper_relay.take_reply_text(engine, state['request'])
        except SQLAlchemyError:
            st.error('PRISM could not load the reply preview. Try again or open the email in Outlook.')
            return ''
        if body:
            state.clear()
            state['body'] = body
            st.caption('Original reply text retrieved from Outlook Classic.')
            return body
        if not pending or body == '':
            state.clear()
            st.warning('The request expired or Outlook returned no reply text. Open Outlook or request a fresh preview.')
            return ''
        st.caption('Waiting for Outlook Classic. Allow the browser to open the helper, then check again.')
    st.caption('Load just this reply using PRISM Outlook Helper 2.6.15 or later, then check for the text here.')
    outlook_tracking_ui.helper_message_button(state['uri'], key=key + ':load', preview=True)
    return ''


def _edit_correspondence(engine, request, event):
    row = request['row']
    previous = _date(event['received_at'])
    with st.popover('Edit correspondence'):
        with st.form('reply:edit:' + event['id'] + ':' + request['token']):
            notes = st.text_area('Correspondence or notes', value=event['notes'], max_chars=4000, height=180)
            left, right = st.columns(2)
            date = left.date_input('Correspondence date', value=previous.date() if previous else None,
                                   max_value=datetime.now(SGT).date())
            time = right.time_input('Time (Singapore)', value=previous.time() if previous else None, step=60)
            follow_up = False
            if event['action'] == 'reply':
                follow_up = st.checkbox('Follow-up needed', value=event['follow_up'])
            if not st.form_submit_button('Save correspondence changes', type='primary'):
                return
            if (date is None) != (time is None):
                st.error('Enter both the date and the time.')
                return
            try:
                received_at = datetime.combine(date, time, tzinfo=SGT) if date is not None else None
                responses.edit_manual_correspondence(engine, row['id'], event['id'], notes=notes,
                    received_at=received_at, follow_up=follow_up, expected_revision=row['revision'])
            except ValueError as exc:
                st.error(str(exc))
            except SQLAlchemyError:
                st.error('The correspondence changes could not be saved. Try again.')
            else:
                st.session_state['prism:tracking_dirty:' + request['workspace']] = True
                _finish('Correspondence updated.')


def _link_original_email(engine, invitation_id, event_id, *, linked):
    with st.popover('Change original email link' if linked else 'Link original email'):
        with st.form('reply:link_outlook:' + event_id):
            value = st.text_input('Outlook message link or Internet Message-ID', max_chars=4096,
                help='Paste the direct link from Outlook on the web. For Outlook Classic, connect the Windows helper and paste the Internet Message-ID from the original email’s properties.')
            if st.form_submit_button('Save Outlook link'):
                try:
                    outlook_messages.save_manual(engine, invitation_id, event_id, value)
                except ValueError as exc:
                    st.error(str(exc))
                except SQLAlchemyError:
                    st.error('The Outlook link could not be saved. Try again.')
                else:
                    st.toast('Original email linked.')
                    st.rerun()


def _simulation_controls(engine, request):
    from prism.test_correspondence import SIMULATIONS, simulate_reply
    row = request['row']
    with st.form('reply:simulate:' + request['token']):
        scenario = st.selectbox('Incoming reply to simulate', SIMULATIONS)
        if st.form_submit_button('Simulate incoming reply'):
            try:
                message = simulate_reply(engine, request['workspace'], row['id'], scenario, row['revision'])
            except ValueError as exc:
                st.error(str(exc))
            except SQLAlchemyError:
                st.error('The fictitious reply could not be saved. Please try again.')
            else:
                _finish(message)


def watch_reply_sync(engine, owner, *, offscreen):
    pending = st.session_state.get(SYNC_PENDING)
    if offscreen and pending and pending['owner'] == owner:
        _wait_for_outlook(engine, owner, show_progress=False)
    summary = st.session_state.get(SYNC_SUMMARY)
    if (summary and summary['owner'] == owner and summary.get('id')
            and any(result.get('complete') for result in summary['results'])):
        from prism.research_voice import announce_reply_sync
        announce_reply_sync(summary['id'])


def render(store, settings, engine, workspace, audience, actor):
    _queue_header(engine, workspace, actor)
    if SYNC_PENDING in st.session_state:
        _wait_for_outlook(engine, actor)
    _queue(store, settings, engine, workspace, audience, actor)
    summary = st.session_state.get(SYNC_SUMMARY)
    if summary and summary['owner'] == actor and not dialog_is_open():
        opened()
        st.session_state[REQUEST] = {**st.session_state.pop(SYNC_SUMMARY), 'workspace': workspace, 'sync': True}
    _request_helper_update(engine, workspace, actor)
    request = st.session_state.get(REQUEST)
    if request and request['workspace'] == workspace and request['owner'] == actor:
        if request.get('sync'):
            _sync_summary(request)
        elif request.get('helper_update'):
            _helper_update(engine, request)
        elif request.get('scan'):
            _scan_options(engine, request)
        elif request.get('setup'):
            _setup_mailbox()
        elif request.get('correspondence'):
            _add_correspondence(engine, workspace, audience, request)
        elif request.get('match'):
            _review_match(engine, workspace, audience, request)
        elif 'interpretation' in request:
            _interpretation_report(request)
        elif request.get('delete_selection'):
            _delete_correspondence(engine, workspace, audience, request)
        elif request.get('selection'):
            _update_status(engine, audience, request)
        else:
            _details(engine, request)
