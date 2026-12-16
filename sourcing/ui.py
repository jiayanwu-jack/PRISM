from __future__ import annotations

import json
import os
import uuid
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError
from streamlit.errors import StreamlitAPIException
from prism.dialogs import (managed_dialog, closed as dialog_closed, opened as dialog_opened,
                           close as close_dialog, clear_requests as clear_dialog_requests, is_open as dialog_is_open,
                           rendering_epoch, while_open)
from prism.downloads import prepare_table_export
from prism.settings_form import Draft
from prism.table_controls import date_added_order

from .config import WORKSPACES, TEST_MODE, RUN_SETTING_KEYS
from .contact_actions import ordered_actions, eligible, individual_mailbox
from .profile_enrichment import PROFILE_ACTIONS, actions_for
from .enrichment_report import discovery_counts
from .enrichment_quality import grouped_findings, email_checks
from .enrichment_review import comparison_rows, review_change
from .candidate_columns import pool_columns
from .domain import candidate_status, changed_contact, full_name, name_parts, now, stable_id, valid_email, web_url
from .store import candidates, jobs, outreach, pending, sources
from .source_reviews import active_reviews
from .providers import Providers
from .table import render_table, table_rows, readonly_table, email_reliability
from .filters import filter_bar
from .judge_types import JUDGE_TYPES, judge_type_label, source_judge_types
from .judge_discovery import CHANNELS
from .startup_discovery import STARTUP_SOURCES
from .candidate_import import missing_profile
from .import_ui import candidate_import_dialog, dismiss_candidate_import
from .founder_discovery import discovery_label, missing_founder
from .provenance import source_view, source_info, import_origin
from .organisation_links import link_organisations
from .readiness import quality as contact_quality, timestamp
from . import email_fields, judge_history
from .eligibility_editor import (RECORDS_TAB, discard_drafts as discard_eligibility_drafts, eligibility_updates, evidence_editor,
                                 profile_fields, show_result)
from .eligibility_profile import has_evidence
from .eligibility import assess, whole_experience_years
from .budgets import (ONLINE_RESEARCH_LIMITS, PROVIDER_GROUPS, SHARED_REQUEST_LIMITS, USAGE_TIERS,
                      effective_limits, provider_limits, request_allowances, usage_tier_settings)
from .research_depth import RESEARCH_DEPTH_FIELDS, RESEARCH_DEPTHS, research_depth_preview
from .usage_alerts import event_id, limit_events, setting_label, settings_section, SHARED_LABELS
from prism.testing import input_maximum, is_test_instance

PAGES = {'Overview': 'dashboard', 'Sources': 'library_books', 'Candidates pool': 'group',
         'Outreach contacts': 'outgoing_mail', 'Activity': 'history'}
SETTINGS = {'Search provider': 'search', 'Crawlers': 'travel_explore', 'Language models': 'auto_awesome',
            'Contact enrichment': 'contact_page', 'Usage & limits': 'speed'}

# Official platform websites, including free and locally installed services.
PROVIDER_WEBSITES = {
    'Brave': 'https://brave.com/',
    'Tavily': 'https://www.tavily.com/',
    'DuckDuckGo': 'https://duckduckgo.com/',
    'Hunter': 'https://hunter.io/',
    'Apollo': 'https://www.apollo.io/',
    'OpenAlex': 'https://openalex.org/',
    'Firecrawl': 'https://www.firecrawl.dev/',
    'Crawl4AI': 'https://crawl4ai.com/',
}
LANGUAGE_MODEL_KEY_PAGES = {
    'Google': 'https://aistudio.google.com/apikey',
    'OpenAI': 'https://platform.openai.com/api-keys',
    'DeepSeek': 'https://platform.deepseek.com/api_keys',
    'Anthropic': 'https://platform.claude.com/settings/keys',
}
SERVICE_PURPOSES = {
    'Search provider': 'Find candidate profiles, organisation websites and public evidence for eligibility, judge categories and contact research. OpenAlex helps discover academic judges through research records.',
    'Crawlers': 'Read source pages and candidate or organisation websites so PRISM can extract profiles, contact details and supporting evidence.',
    'Language models': 'Extract and organise information from source text, including candidate profiles, founder eligibility evidence, judge categories and relevant experience for review.',
    'Contact enrichment': 'Find candidates’ email addresses, check email reliability and fill missing contact details using public sources, Hunter and Apollo.',
    'Usage & limits': 'Control shared service request allowances and research limits for both workspaces.',
}

from .sectors import NAMES as SECTOR_NAMES, sector_names

PEOPLE_FACETS = [('Country/region', 'country'), ('Sector', sector_names), ('Organisation', 'organization')]
CONTACT_FACETS = [('Email source', lambda row: email_reliability(row)[0]),
                  ('Email verification', lambda row: email_reliability(row)[1])]
EVIDENCE_FACET = (RECORDS_TAB, lambda row: 'Has records' if row.get('has_evidence') else 'No records')
QUALIFICATION_FACET = ('Eligibility', lambda row: row.get('eligibility_label') or 'Needs review')
COMPLETED_JOB_STATES = {'completed', 'partial', 'failed', 'cancelled'}


def set_destination(page, workspace=None):
    if page != st.session_state.get('screen') or (workspace and workspace != st.session_state.get('workspace')):
        dismiss_results()
        dismiss_deleted()
        dismiss_search_setup()
        dismiss_edit()
        dismiss_candidate_import()
        dismiss_usage_notification()
        clear_dialog_requests()
    if workspace:
        st.session_state.workspace = workspace
    st.session_state.screen = page
    if page in PAGES:
        st.session_state[f'page:{st.session_state.workspace}'] = page


def navigate(page, workspace=None):
    set_destination(page, workspace)
    st.rerun()


def enter_workspace(workspace):
    # Button callbacks run before routing and styling. Keep the sidebar picker
    # aligned, and let the click's normal rerun render the destination directly.
    st.session_state.workspace_picker = workspace
    set_destination(st.session_state.get('page:' + workspace, 'Overview'), workspace)


def selection_key(actor, workspace, kind):
    return f'selection:{actor}:{workspace}:{kind}'


def selected_ids(store, workspace, actor, kind, visible_ids):
    # Table choices are UI state for this session. Never restore the legacy
    # database selection preferences into a new browser session.
    visible = set(visible_ids)
    return [id for id in st.session_state.get(selection_key(actor, workspace, kind), []) if id in visible]


def selected_table_key(key):
    return f"{key}:{st.session_state.get('table_generation', 0)}"


def selected_table(store, workspace, actor, kind, records, columns, key, selection_scope=None,
                   selection_fragments=(), *, organisation_links_resolved=False, export_slot=None):
    ids = [r['id'] for r in records]
    pref = selection_key(actor, workspace, selection_scope or kind)
    selected = selected_ids(store, workspace, actor, selection_scope or kind, ids)
    seed_sources = kind == 'sources'
    if records and not seed_sources and workspace == 'judges' and 'organization' in columns.values() and not organisation_links_resolved:
        known = store.list(candidates, workspace) + store.list(outreach, workspace) + store.list(sources, workspace)
        records = link_organisations(records, known)
    visible_key = selected_table_key(key)
    if kind in {'sources', 'candidates'}:
        records = sorted(records, key=lambda row: date_added_order(row, row.get('added_at')))
    rows = table_rows(records, columns, seed_sources=seed_sources)
    headings = list(columns.items())
    if export_slot is not None:
        audience = 'judges' if workspace == 'judges' else 'startups'
        with export_slot:
            prepare_table_export(rows, headings, sheet_name='Candidates pool',
                                 file_name=f'prism-{audience}-candidates-pool.xlsx', key=key + ':export')
    if not rows:
        st.info('No records to display.')
        return []
    return render_table(rows, headings, key=visible_key, selected=selected,
                        on_selection=lambda ids: st.session_state.update({pref: list(ids)}), label=kind.replace(':', ' ').capitalize(),
                        selection_fragments=selection_fragments)


def refresh_tables():
    st.session_state.table_generation = st.session_state.get('table_generation', 0) + 1


def flash(message):
    st.session_state.flash = message


def local_time(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(ZoneInfo('Asia/Singapore')).strftime('%d %b %Y, %H:%M SGT')


def search_duration(run):
    """Elapsed user wait, including queue time; terminal runs never keep ticking."""
    end = (run.get('finished_at') or run.get('updated_at')) if run.get('status') in COMPLETED_JOB_STATES else now()
    try:
        start = datetime.fromisoformat(run['created_at'].replace('Z', '+00:00'))
        end = datetime.fromisoformat(end.replace('Z', '+00:00'))
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        seconds = max(0, int((end - start).total_seconds()))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f'{hours:02d}:{minutes:02d}:{seconds:02d}'


def initialise_job_notifications(store, actor):
    # A fresh browser session has no seen-job IDs. Establish its baseline on
    # Home, before any new search can finish, rather than replaying history on
    # the first workspace visit. Already-active runs can still notify later.
    if st.session_state.get('job_notifications_actor') != actor:
        completed = [run for workspace in WORKSPACES for run in store.list(jobs, workspace, actor=actor)
                     if run['status'] in COMPLETED_JOB_STATES]
        st.session_state.seen_jobs = [run['id'] for run in completed]
        st.session_state.job_notifications_actor = actor
        st.session_state.seen_usage_notifications = [run['id'] + ':' + event_id(event)
            for run in completed for event in limit_events(run)]


def page_header(title, caption=None, *, column_widths=(3, 2)):
    """Reserve a consistent top-right action slot before rendering the body."""
    with st.container(key='page_header'):
        left, right = st.columns(column_widths, vertical_alignment='center', gap='small')
        with left:
            st.title(title)
            if caption:
                st.caption(caption)
        return right.container(horizontal=True, horizontal_alignment='right', vertical_alignment='center', gap='xsmall')


def pending_button(store, workspace):
    count = store.count(pending, workspace, kind='candidate')
    st.button(f'Pending approval ({count:,})', icon=':material/inbox:', disabled=count == 0,
              key=f'pending_approval:{workspace}', on_click=request_dialog,
              args=('open_pending_approval', workspace), help='Review research results before adding or updating records in the Candidates pool.')


def dismiss_results():
    removed = [st.session_state.pop(key, None) for key in ('open_results', 'open_pending_approval')]
    st.session_state.pop('discard_confirmation', None)
    st.session_state.pop('result_notice', None)
    if any(value is not None for value in removed):
        dialog_closed()


def dismiss_results_window():
    dismiss_results()


def dismiss_usage_notification():
    if st.session_state.pop('open_usage_notification', None):
        dialog_closed()


def open_usage_settings(event, workspace):
    # Route on a full rerun so only one modal can be mounted. Results stay saved.
    set_destination('Settings', workspace)
    dismiss_results()
    dismiss_usage_notification()
    st.session_state.settings_page = settings_section(event)
    st.session_state['prism:settings_section'] = 'Research tools'
    st.session_state.usage_limit_focus = event
    st.rerun()


def usage_limit_notice(event, workspace, *, key, show_settings=True):
    feature = event.get('feature') or 'Research'
    provider = event.get('provider')
    st.warning(f'{feature} reached a usage limit' + (f' while using {provider}.' if provider else '.'),
               icon=':material/speed:')
    if subject := event.get('subject'):
        st.caption('While processing: ' + subject)
    if event.get('scope') == 'account':
        if provider == 'DuckDuckGo':
            st.write('DuckDuckGo reported a rate limit. Wait before retrying or select another search provider. '
                     'Raising the app allowance does not remove the website’s rate limit.')
        else:
            reason = (f'returned HTTP {event["status_code"]}, indicating a rate or account limit' if event.get('status_code')
                      else 'reported a credit or account limit')
            st.write(f'{provider} {reason}. '
                     'Check the service account, wait for its reset, or select another provider. Raising an app limit does not remove a service-side limit.')
    else:
        st.write('Setting: ' + setting_label(event))
        if event.get('limit') is not None:
            used = f'{event["used"]:,} used / ' if event.get('used') is not None else ''
            st.caption(f'{used}{event["limit"]:,} requests allowed · shared by both workspaces')
        st.caption('Completed results are kept. You can adjust the limit in Settings, then start or retry the search.')
    if alternatives := event.get('free_fallbacks'):
        if note := event.get('free_fallback_note'):
            st.info(note)
        elif used := event.get('fallback_used'):
            st.info(f'{feature} continued with {used}, a free alternative. You do not need to increase the paid allowance to keep using this alternative.')
        elif event.get('fallback_attempted'):
            st.info('This function may still proceed with a free alternative: ' + ', '.join(alternatives) +
                    '. The free fallback did not complete this attempt; you can select a free option in settings and retry.')
        else:
            st.info('This function may still proceed with a free alternative: ' + ', '.join(alternatives) +
                    '. Select a free option or enable free fallback in Settings.')
    if show_settings and st.button('Open ' + setting_label(event), key=key, icon=':material/settings:'):
        open_usage_settings(event, workspace)


def usage_notification_dialog(request):
    @managed_dialog('Usage limit reached', width='medium', on_dismiss=dismiss_usage_notification)
    def show():
        for event in request['events']:
            usage_limit_notice(event, request['workspace'], key='usage_setting:' + event_id(event))
        if st.button('Close', key='usage_notification_close'):
            close_dialog()
    show()


def dismiss_deleted():
    closed = st.session_state.pop('open_deleted', None)
    st.session_state.pop('permanent_delete_confirmation', None)
    st.session_state.pop('deleted_notice', None)
    if closed is not None:
        dialog_closed()


def deleted_button(store, workspace, kind):
    table = sources if kind == 'sources' else candidates
    count = store.count(table, workspace, deleted_only=True)
    st.button(f'Deleted {kind} ({count:,})', icon=':material/delete_history:', key=search_action_key(f'deleted:{workspace}:{kind}'),
              on_click=request_dialog, args=('open_deleted', (workspace, kind)),
              help=f'View deleted {kind}, restore selected entries or permanently remove them.')


def remove_button(store, workspace, actor, kind, selected):
    table = sources if kind == 'sources' else candidates
    help_text = ('Move selected sources to Deleted sources. Existing candidates are retained.' if kind == 'sources'
                 else 'Move selected candidates to Deleted candidates and remove them from Outreach. Correspondence history is retained.')
    if st.button('Delete', icon=':material/delete:', disabled=not selected, key=f'remove_{kind}_{workspace}', help=help_text):
        count = store.archive(table, workspace, selected, actor)
        st.session_state[selection_key(actor, workspace, kind)] = []
        store.log(workspace, kind.capitalize() + ' deleted', f'{count} moved to Deleted {kind}', actor)
        flash(f'Moved {count:,} {kind[:-1] if count == 1 else kind} to Deleted {kind}.')
        refresh_tables()
        st.rerun()


def deleted_dialog(store, workspace, kind, actor):
    @managed_dialog('Deleted ' + kind, width='large', on_dismiss=dismiss_deleted)
    def show():
        table = sources if kind == 'sources' else candidates
        rows = list(reversed(store.deleted(table, workspace)))
        st.caption(f'{len(rows):,} deleted {kind} · {WORKSPACES[workspace]}')
        if notice := st.session_state.pop('deleted_notice', None):
            st.success(notice)
        columns = {'Source' if kind == 'sources' else 'Name': 'name', 'Organisation': 'organization', 'Country/region': 'country'}
        columns.update({'Type': 'source_type'} if kind == 'sources' else {'Sector': 'sector', 'Email': 'email'})
        columns.update({'Deleted on': 'deleted_at', 'Deleted by': 'deleted_by'})
        visible, columns = filter_bar(rows, scope=f'{workspace}:deleted:{kind}', label=f'deleted {kind}',
                                      search_fields=tuple(columns.values()), columns=columns,
                                      facets=[('Country/region', 'country'), ('Organisation', 'organization'), ('Deleted by', 'deleted_by')])
        confirmation_area = st.empty()
        selected = selected_table(store, workspace, actor, 'deleted:' + kind, visible, columns,
                                  f'deleted_table:{workspace}:{kind}')
        confirmation = st.session_state.get('permanent_delete_confirmation')
        if confirmation and (confirmation['scope'] != (workspace, kind)
                             or {id for id, _ in confirmation['entries']} != set(selected)):
            st.session_state.pop('permanent_delete_confirmation', None)
            confirmation = None
        with st.container(key='deleted_actions', horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
            st.caption(f'{len(selected):,} selected · {len(visible):,} of {len(rows):,} deleted {kind}')
            if st.button('Close', key='deleted_close'):
                close_dialog()
                return
            if st.button('Restore selected', icon=':material/restore_from_trash:', type='primary',
                         disabled=not selected or bool(confirmation), key='deleted_restore'):
                count = store.restore(table, workspace, selected)
                st.session_state[selection_key(actor, workspace, 'deleted:' + kind)] = []
                store.log(workspace, kind.capitalize() + ' restored', f'{count} restored to the active list', actor)
                flash(f'Restored {count:,} {kind[:-1] if count == 1 else kind}.')
                refresh_tables()
                dismiss_deleted()
                st.rerun()
            if st.button('Delete permanently', icon=':material/delete_forever:',
                         disabled=not selected or bool(confirmation), key='remove_deleted_permanently'):
                st.session_state.permanent_delete_confirmation = {
                    'scope': (workspace, kind),
                    'entries': [(row['id'], row['_revision']) for row in visible if row['id'] in selected]}
                rerun_window()
        if confirmation:
            entries = confirmation['entries']
            noun = kind[:-1] if len(entries) == 1 else kind
            with confirmation_area.container(border=True):
                st.warning(f'Permanently delete {len(entries):,} selected {noun}? This cannot be undone.')
                with st.container(horizontal=True, horizontal_alignment='right', gap='xsmall'):
                    st.button('Cancel', key='deleted_permanent_cancel', on_click=while_open(st.session_state.pop),
                              args=('permanent_delete_confirmation', None))
                    if st.button('Confirm deletion', icon=':material/delete_forever:', key='remove_deleted_confirm'):
                        count = store.delete_permanently(table, workspace, entries)
                        st.session_state[selection_key(actor, workspace, 'deleted:' + kind)] = []
                        store.log(workspace, kind.capitalize() + ' permanently deleted', f'{count} entries', actor)
                        st.session_state.pop('permanent_delete_confirmation', None)
                        noun = kind[:-1] if count == 1 else kind
                        notice = f'Permanently deleted {count:,} {noun}.'
                        if count < len(entries):
                            notice += ' Entries changed since confirmation were kept.'
                        st.session_state.deleted_notice = notice
                        refresh_tables()  # The page behind is redrawn when the window closes.
                        rerun_window()
    show()


def enrichment_results_content(run, store=None, workspace=None, actor=None):
    results = run.get('enrichment_results') or []
    st.write(run.get('message') or 'Profile enrichment finished.')
    captured = sum('findings' in result for result in results)
    counts = discovery_counts(results)
    nouns = {'email': ('email address', 'email addresses', 'found'), 'sector': ('sector detail', 'sector details', 'found'),
        'eligibility': ('eligibility detail', 'eligibility details', 'found'),
        'experience': ('experience detail', 'experience details', 'found'),
        'category': ('judge category', 'judge categories', 'found'),
        'profile': ('other profile detail', 'other profile details', 'found'),
        'founder': ('founder identity', 'founder identities', 'found'),
        'inferred_email': ('email address', 'email addresses', 'inferred'),
        'verification': ('email verification check', 'email verification checks', 'completed')}
    sentences = []
    for kind, count in counts.items():
        if count:
            singular, plural, verb = nouns[kind]
            sentences.append(f'{count:,} {singular if count == 1 else plural} {"was" if count == 1 else "were"} {verb}.')
    if sentences:
        st.markdown('**Information discovered**')
        st.markdown('  \n'.join(sentences))
        st.caption('Repeated discoveries of the same value for a candidate count once.')
    elif captured == len(results):
        st.info('No new information was discovered.')
    if captured < len(results):
        st.info('Some older results do not contain captured values. '
            + ('Totals cover only results with captured values.' if captured else 'Discovery totals are unavailable for this run.')
            + ' Run enrichment again to capture those details.')
    checks = email_checks(results)
    if checks:
        total = len(checks)
        st.caption(f'{total:,} email verification {"check was" if total == 1 else "checks were"} completed. '
            'Check history is shown with the evidence; retries are not new profile discoveries.')
    if store is not None and workspace:
        st.markdown('**Candidate updates**')
        st.caption('Compatible new information is saved automatically. Red values show enrichment findings below the current Candidates pool values. '
            'Conflicting values require Update or Reject. Updating an email includes its source and matching verification.')
        notice_key = 'enrichment_review_notice:' + run['id']
        if notice := st.session_state.pop(notice_key, None):
            (st.success if notice[0] else st.error)(notice[1])
        rows, columns, revisions, changes = comparison_rows(store, workspace, run)
        if any(change['kind'] == 'reference' for change in changes):
            st.caption('Some older findings need review in Edit or a fresh enrichment run before they can be applied here.')
        lookup = {change['id']: change for change in changes}
        def decide(action):
            try:
                change = lookup[action['id']]
                review_change(store, workspace, run['id'], action['id'], action['decision'], actor,
                    revisions[change['candidate_id']])
                st.session_state[notice_key] = (True, 'Candidate updated.' if action['decision'] == 'update' else 'New value rejected; the candidate was kept unchanged.')
                refresh_tables()
            except ValueError as exc:
                st.session_state[notice_key] = (False, str(exc))
        if rows:
            render_table(rows, list(columns.items()), key='enrichment_comparison:' + run['id'], selectable=False,
                label='Candidate enrichment comparison', on_proposal=decide)
        else:
            st.info('No current candidates are available for this comparison.')
    findings = []
    decisions = run.get('review_decisions') or {}
    historical_decisions = {(change['candidate_id'], change['label'], change['value']):
        decisions.get(change['id'], {}) for change in (changes if store is not None and workspace else [])}
    for item in grouped_findings(results):
        if item['kind'] == 'verification':
            continue
        decision = next((decisions[id].get('decision') for id in item['proposal_ids'] if id in decisions),
            historical_decisions.get((item['candidate_id'], item['label'], item['value']), {}).get('decision'))
        proofs = item['corroborating_sources']
        findings.append({'name': item['name'], 'information': item['label'], 'value': item['value'],
            'status': {'update': 'Updated', 'reject': 'Rejected'}.get(decision, item['status']),
            'url': item.get('source_url', ''), 'corroborating_sources': proofs,
            'evidence': '\n'.join(dict.fromkeys(p['evidence'] for p in proofs if p.get('evidence'))),
            'notes': ' · '.join(dict.fromkeys(note for r in results if r['id'] == item['candidate_id']
                for note in [*r.get('conflicts', []), *r.get('errors', [])]))})
    website_checks = [{**result['website_check'], 'name': result.get('name') or result.get('organization', '')}
                      for result in results if result.get('website_check')]
    if findings or checks or website_checks:
        with st.expander('Results found / evidence', expanded=False):
            if findings:
                readonly_table(findings, {'Candidate': 'name',
                    'Information': 'information', 'Result found': 'value', 'Review status': 'status',
                    'Source': 'url', 'Evidence': 'evidence', 'Review notes': 'notes'},
                    key='enrichment_findings:' + run['id'], label='Information discovered by profile enrichment')
            if website_checks:
                from .search_history import WEBSITE_LABELS
                st.markdown('**Official website checks**')
                readonly_table([{**row, 'status': WEBSITE_LABELS.get(row['organization_domain_status'], '')} for row in website_checks],
                    {'Candidate': 'name', 'Outcome': 'status', 'Details': 'website_discovery_note'},
                    key='enrichment_websites:' + run['id'], label='Official website checks')
            if checks:
                st.markdown('**Email check history**')
                history = [{**item, 'disposition': {'update': 'Updated', 'reject': 'Rejected'}.get(
                    decisions.get(item.get('proposal_id'), {}).get('decision'), item['disposition'])} for item in checks]
                readonly_table(history, {'Candidate': 'name', 'Result': 'value', 'Checked at': 'at',
                    'Outcome': 'disposition', 'Details': 'detail'}, key='enrichment_checks:' + run['id'],
                    label='Email verification check history')
    if errors := list(dict.fromkeys(run.get('errors') or [])):
        st.warning(' · '.join(errors))


def results_dialog(store, workspace, kind, actor, job_id=None):
    title = 'Candidate search results'
    run = store.get(jobs, workspace, job_id) if job_id else None
    if kind == 'contact':
        @managed_dialog('Profile enrichment results', width='large', on_dismiss=dismiss_results_window)
        def enriched():
            with st.container(key='enrichment_results_layout'):
                latest = store.get(jobs, workspace, job_id) if job_id else None
                if latest:
                    enrichment_results_content(latest, store, workspace, actor)
                else:
                    st.info('This profile enrichment run is no longer available.')
                if st.button('Close', key='result_close'):
                    close_dialog()
        enriched()
        return
    if run and run.get('source_stage') == 'inspect':
        title = 'Review source'
    elif run and run.get('source_url'):
        title = 'Source search results'
    @managed_dialog(title, width='medium' if run and run.get('source_stage') == 'inspect' else 'large', on_dismiss=dismiss_results_window)
    def show():
        results_content(store, workspace, kind, actor, job_id)
    show()


def pending_approval_dialog(store, workspace, actor):
    @managed_dialog('Pending approval', width='large', on_dismiss=dismiss_results_window)
    def show():
        results_content(store, workspace, 'candidate', actor)
    show()


def source_preview_card(store, workspace, run, actor, *, show_skip=True):
    source = run.get('source_preview')
    if not source:
        return
    existing = store.get(sources, workspace, source['id'], include_deleted=True)
    with st.container(border=True):
        st.caption('Source found')
        st.write(source['name'])
        st.caption(f'Organisation: {source.get("organization") or "—"} · Country/region: {source.get("country") or "—"}')
        st.caption(f'Type: {source.get("source_type") or "—"}')
        st.caption('URL: ' + source['url'])
        if source.get('source_observed_at'):
            st.caption('Inspected: ' + local_time(source['source_observed_at']))
        counted = source.get('candidate_count', {})
        count = counted.get('count')
        st.metric('Candidates found', f'{count:,}' if count is not None else 'Not counted')
        if counted:
            st.caption(counted.get('scope', 'Inspected source URL') + ' · ' + counted.get('note', ''))
            if counted.get('complete') and count == 0:
                st.warning('This source URL returns no candidates. You can still append the source.')
            elif not counted.get('complete'):
                st.info('Candidate counting did not finish. Retry inspection for a complete count.')
        else:
            st.caption('Inspect this source again to count candidates from its URL.')
        if run.get('source_note'):
            st.info(run['source_note'])
        if existing:
            st.info('This source is in Deleted sources. Restore it there to use it again.' if existing.get('deleted_at')
                    else f'This URL is already saved in Sources as “{existing["name"]}”. '
                         'You can continue candidate research without appending the source again.')
        elif run.get('source_decision') == 'dismissed':
            st.caption('Source skipped. You can still append its candidates below.')
        with st.container(horizontal=True, horizontal_alignment='right', vertical_alignment='center', gap='xsmall'):
            st.link_button('Open source', source['url'])
            skip = st.button('Skip source', key='source_skip:' + run['id'],
                             disabled=run.get('source_decision') == 'dismissed' or bool(existing)) if show_skip else False
            append_label = ('Source deleted' if existing.get('deleted_at') else 'Already in Sources') if existing else 'Append source'
            append = st.button(append_label, key='source_append:' + run['id'], type='primary', disabled=bool(existing),
                help=('Restore this source from Deleted sources first.' if existing.get('deleted_at') else
                      'This URL is already saved. Continue to candidate search to research its candidates.') if existing else None)
        if skip or append:
            try:
                count = store.review_source(workspace, run['id'], actor, append=append)
                store.log(workspace, 'Source appended' if append else 'Source skipped', source['name'], actor)
                st.session_state.result_notice = ('Source appended to Sources.' if count else 'Source is already in Sources.') if append else 'Source skipped. Candidate results remain available.'
                refresh_tables()
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))


def source_inspection_content(store, workspace, run, actor, *, integrated=False):
    st.caption('Stage 1 · Source details and candidates found')
    if notice := st.session_state.pop('result_notice', ''):
        st.success(notice)
    for event in limit_events(run):
        usage_limit_notice(event, workspace, key='inspection_usage:' + run['id'] + ':' + event_id(event))
    if not run.get('source_preview'):
        st.error('Source inspection did not complete. Check the URL and retry stage 1.')
        for error in run.get('errors', []):
            st.write(error)
    else:
        child = store.get(jobs, workspace, run['candidate_search_job_id']) if run.get('candidate_search_job_id') else None
        if child:
            with st.expander('Stage 1 · Source inspection', expanded=False):
                source_preview_card(store, workspace, run, actor, show_skip=False)
        else:
            source_preview_card(store, workspace, run, actor, show_skip=False)
        st.caption('Stage 2 researches candidates and may follow additional links. No contact search has run during this inspection.')
        deleted = store.get(sources, workspace, run['source_preview']['id'], include_deleted=True)
        if child:
            if integrated:
                st.button('View candidate search', key='inspection_view_search:' + run['id'],
                    on_click=while_open(st.session_state.update), args=({'add_source_flow': {'job_id': child['id']}},))
            else:
                st.button('View candidate search', key='inspection_view_search:' + run['id'],
                    on_click=while_open(request_dialog), args=('open_results', (workspace, 'candidate', child['id'])))
        else:
            st.button('Proceed to candidate search', key='inspection_proceed:' + run['id'], type='primary',
                disabled=not run.get('source_inspection_completed') or bool(deleted and deleted.get('deleted_at')),
                on_click=while_open(prepare_source_candidate_search), args=(workspace, run['id'], run['source_preview']['id']))
    if st.button('Close', key='result_close'):
        close_dialog()


def prepare_source_resume(workspace, ids, run=None):
    if run and run.get('source_inspection_id'):
        prepare_source_candidate_search(workspace, run['source_inspection_id'], ids[0], retry=True)
    else:
        prepare_search(workspace, 'candidate', ids, 'Search source', resume=True)


def prepare_source_candidate_search(workspace, inspection_id, source_id, *, retry=False):
    request = {'workspace': workspace, 'kind': 'candidate', 'ids': [source_id],
        'operation': 'Search source', 'source_inspection_id': inspection_id, 'retry_source': retry,
        'resume': retry, 'token': uuid.uuid4().hex}
    if st.session_state.get('open_add_source') == workspace:
        st.session_state.setdefault('add_source_flow', {})['setup'] = request
    else:
        request_dialog('open_search_setup', request)


def founder_details(row):
    st.caption(discovery_label(row))
    if row.get('founder_evidence'):
        st.write(row['founder_evidence'])
    if url := web_url(row.get('founder_source_url')):
        st.link_button('Open founder source', url)
    if row.get('founder_discovery_note'):
        st.caption(row['founder_discovery_note'])
    if checked := row.get('founder_checked_urls'):
        st.caption(f'{len(checked)} pages checked · {len(row.get("founder_search_queries", []))} search queries')


def results_content(store, workspace, kind, actor, job_id=None, *, integrated=False):
    if kind != 'candidate':
        st.info('View profile enrichment results from the Candidates pool.')
        return
    if job_id and (run := store.get(jobs, workspace, job_id)) and run.get('source_stage') == 'inspect':
        source_inspection_content(store, workspace, run, actor, integrated=integrated)
        return
    data = store.list(pending, workspace, kind=kind)
    if not job_id:
        data.sort(key=lambda row: date_added_order(row, row.get('added_at')))
    run = None
    if job_id:
        run = store.get(jobs, workspace, job_id)
        data = [row for row in data if row.get('search_job_id') == job_id]
        if not run or run['kind'] != kind:
            st.error('This search is no longer available.')
            data = []
        else:
            searched = run.get('searched', run.get('completed', 0))
            noun = ('discovery task' if searched == 1 else 'discovery tasks') if run.get('discovery') else (
                ('source' if searched == 1 else 'sources') if kind == 'candidate' else ('candidate' if searched == 1 else 'candidates'))
            result_noun = 'result' if run['results'] == 1 else 'results'
            st.caption(f'{searched:,} {noun} searched · {run["results"]:,} {result_noun} found')
            if duration := search_duration(run):
                st.caption(f'{"Time taken" if run["status"] in COMPLETED_JOB_STATES else "Elapsed time"}: {duration}')
            for event in limit_events(run):
                usage_limit_notice(event, workspace, key='results_usage:' + job_id + ':' + event_id(event))
            unfinished = []
            from .startup_roster import scan_limits, source_scan_key
            for source_id, coverage in run.get('coverage', {}).items():
                coverage = store.pref(source_scan_key(workspace, source_id), coverage)
                st.caption(f'{coverage["source_name"]}: {coverage["processed"]:,} of {coverage["total"]:,} '
                           f'{coverage["unit_label"]} scanned · {coverage["remaining"]:,} remaining')
                if coverage.get('pause_reason'):
                    st.info(coverage['pause_reason'])
                for reason in scan_limits(coverage):
                    st.caption(reason)
                if coverage['remaining']:
                    unfinished.append(source_id)
            if unfinished and run['status'] in COMPLETED_JOB_STATES:
                catalog = {row['id']: row for row in store.list(sources, workspace, ids=unfinished, include_deleted=True)}
                resumable = [id for id in unfinished if not catalog.get(id, {}).get('deleted_at')
                             and (id in catalog or run.get('source_inspection_id'))]
                if resumable:
                    st.button('Continue source search', key='continue_source_results:' + job_id,
                              help='Resume from saved progress and scan the remaining source sections or startup profiles.',
                              on_click=while_open(prepare_source_resume), args=(workspace, resumable, run))
            if run['status'] == 'cancelled':
                st.info('Search stopped. Results saved so far are shown below.')
    else:
        st.caption(f'{len(data):,} pending results · {WORKSPACES[workspace]}')
    result_scope = f'{workspace}:pending:{kind}' + (f':{job_id}' if job_id else '')
    confirmation = st.session_state.get('discard_confirmation')
    if confirmation and confirmation['scope'] != result_scope:
        st.session_state.pop('discard_confirmation', None)
        confirmation = None
    if notice := st.session_state.pop('result_notice', None):
        st.success(notice)
    if run and run['kind'] == kind and run.get('source_url'):
        with st.expander('Stage 1 · Source inspection', expanded=False):
            source_preview_card(store, workspace, run, actor)
    for r in data:
        r['readiness'] = candidate_status(r)
    columns = {'Name': 'name', 'Organisation': 'organization', 'Country/region': 'country'}
    columns.update({'Sector': 'sector', 'Source': 'source_name', 'Qualification': 'qualification'})
    if workspace == 'judges':
        columns['Method'] = 'discovery_channel'
    if workspace == 'founders':
        unidentified = [row for row in data if missing_founder(row.get('name'), row.get('organization'))]
        if job_id and unidentified:
            if st.checkbox(f'Review startups with no founder identified ({len(unidentified):,})',
                           key=result_scope + ':unidentified'):
                data = unidentified
            st.caption('Append the startups you want to research, then select them for Profile enrichment in Candidates pool.')
        for row in data:
            row['founder_discovery'] = discovery_label(row)
        columns = {'Name': 'name', 'Organisation': 'organization', 'Founder discovery': 'founder_discovery', **columns}
    visible, columns = filter_bar(data, scope=result_scope, label='results',
                                  search_fields=tuple(columns.values()), columns=columns, results_toolbar=True,
                                  facets=PEOPLE_FACETS + [('Source', 'source_name'), QUALIFICATION_FACET]
                                  + ([('Founder discovery', 'founder_discovery')]
                                     if workspace == 'founders' else []))
    selection_scope = f'pending:{kind}:{job_id}' if job_id else 'pending:' + kind
    confirmation_area = st.empty()
    selected = selected_table(store, workspace, actor, 'pending:' + kind, visible, columns,
                              f'results:{workspace}:{kind}:{job_id or "all"}:{len(data)}',
                              selection_scope=selection_scope)
    if kind == 'candidate' and workspace == 'founders' and visible:
        with st.expander('Founder research details'):
            inspect_id = st.selectbox('Result', [r['id'] for r in visible],
                                     format_func=lambda id: next((r.get('name') or 'Founder not identified') + ' · ' + r.get('organization', '') for r in visible if r['id'] == id),
                                     key='founder_result:' + result_scope)
            founder_details(next(r for r in visible if r['id'] == inspect_id))
    eligible = visible
    allowed = {r['id'] for r in eligible}
    chosen = [id for id in selected if id in allowed]
    if confirmation and {id for id, _ in confirmation['entries']} != set(selected):
        st.session_state.pop('discard_confirmation', None)
        confirmation = None
    with st.container(key='result_actions'):
        left, right = st.columns([2, 3], vertical_alignment='center')
        left.caption(f'{len(selected):,} selected · {"Append to" if kind == "candidate" else "Update"} candidates pool')
        with right.container(horizontal=True, horizontal_alignment='right', gap='xsmall'):
            if st.button('Close', key='result_close'):
                close_dialog()
                return
            discard = st.button('Discard selected', disabled=not selected or bool(confirmation),
                                key='remove_pending_results', icon=':material/delete:')
            append_selected = st.button('Append selected', disabled=not chosen or bool(confirmation),
                                        type='primary', key='result_append_selected')
    if discard:
        confirmation = {'scope': result_scope,
                        'entries': [(row['id'], row['_revision']) for row in visible if row['id'] in selected]}
        st.session_state.discard_confirmation = confirmation
        st.rerun()
    if confirmation:
        entries = confirmation['entries']
        with confirmation_area.container(border=True):
            st.warning(f'Discard the {len(entries):,} selected entries?')
            with st.container(horizontal=True, horizontal_alignment='right', gap='xsmall'):
                st.button('Cancel', key='result_discard_cancel', on_click=while_open(st.session_state.pop),
                          args=('discard_confirmation', None))
                if st.button('Confirm discard', key='remove_pending_confirm', icon=':material/delete:'):
                    count = store.discard_pending(workspace, kind, entries)
                    st.session_state[selection_key(actor, workspace, selection_scope)] = []
                    store.log(workspace, 'Results discarded', f'{count} pending {kind} results', actor)
                    st.session_state.pop('discard_confirmation', None)
                    notice = f'Discarded {count:,} selected entries.'
                    if count < len(entries):
                        notice += ' Entries changed since confirmation were retained.'
                    st.session_state.result_notice = notice
                    refresh_tables()
                    st.rerun()
    if append_selected:
        count = store.append(workspace, kind, chosen, actor=actor)
        if count:
            store.log(workspace, 'Results appended', f'{count} to candidates pool', actor)
        refresh_tables()
        if integrated:
            st.session_state.result_notice = f'Appended {count:,} to Candidates pool.'
            st.rerun()
        dismiss_results()
        flash(f'Appended {count:,} result(s).')
        navigate('Candidates pool', workspace)








def run_search(manager, store, workspace, kind, ids, actor, operation='Search email', **kwargs):
    try:
        inspection_id = kwargs.pop('source_inspection_id', None)
        if inspection_id:
            identifier = manager.submit_source_candidates(workspace, inspection_id, actor,
                config_overrides=kwargs.get('config_overrides'), retry=kwargs.get('retry_source', False))
            if st.session_state.get('open_add_source') == workspace:
                st.session_state['add_source_flow'] = {'job_id': identifier}
                st.rerun()
        else:
            manager.submit(workspace, kind, ids, actor, operation, **kwargs)
        clear_search_selection(workspace, actor, kind, ids)
        dismiss_search_setup()
        flash('Research started. Results will open when the run completes.')
        st.rerun()
    except ValueError as exc:
        st.error(str(exc))


def run_source_search(manager, workspace, url, actor, *, retry_id=None):
    if not callable(getattr(manager, 'submit_source_candidates', None)):
        st.error('Restart the sourcing app to load the two-stage source workflow before inspecting a URL.')
        return
    try:
        identifier = manager.submit_source(workspace, url, actor)
        if retry_id:
            manager.store.discard_source_review(workspace, retry_id, actor)
        st.session_state['add_source_flow'] = {'job_id': identifier}
        st.rerun()
    except ValueError as exc:
        st.error(str(exc))


def clear_search_selection(workspace, actor, kind, submitted):
    key = selection_key(actor, workspace, 'sources' if kind == 'candidate' else 'candidates')
    removed = set(submitted)
    selected = st.session_state.get(key, [])
    remaining = [id for id in selected if id not in removed]
    if remaining != selected:
        st.session_state[key] = remaining
        refresh_tables()


def dismiss_search_setup():
    closed = [st.session_state.pop(key, None) for key in
              ('open_search_setup', 'open_add_source', 'open_discovery')]
    if any(value is not None for value in closed):
        st.session_state.pop('add_source_flow', None)
        dialog_closed()


def search_action_key(base):
    return f"{base}:{st.session_state.get('search_action_revision', 0)}"


def dismiss_edit():
    removed = st.session_state.pop('open_edit_candidate', None)
    source_remark = st.session_state.pop('open_source_remark', None)
    st.session_state.pop('edit_candidate_snapshot', None)
    discard_eligibility_drafts()
    if removed is not None or source_remark is not None:
        dialog_closed()


def request_dialog(key, value, *, rerun_dialogs=True):
    """Open from a widget callback, leaving the already-rendered page intact."""
    dismiss_results()
    dismiss_deleted()
    dismiss_search_setup()
    dismiss_edit()
    dismiss_outreach_confirmation()
    dismiss_candidate_import()
    dismiss_usage_notification()
    from .search_log_ui import dismiss as dismiss_search_log
    dismiss_search_log()
    if key == 'open_pending_approval':
        st.session_state.pop('pending_approval_tab:' + value, None)
    dialog_opened()
    st.session_state[key] = value
    if rerun_dialogs:
        st.rerun('sourcing_dialogs')


@st.fragment(key='sourcing_dialogs')
def dialog_host(store, manager, actor):
    try:
        if request := st.session_state.get('open_search_log'):
            from .search_log_ui import search_log_dialog
            search_log_dialog(store, request)
        elif request := st.session_state.get('open_unlimited_usage'):
            unlimited_usage_dialog(*request)
        elif request := st.session_state.get('open_usage_notification'):
            usage_notification_dialog(request)
        elif request := st.session_state.get('open_outreach_confirmation'):
            outreach_confirmation_dialog(store, request, actor)
        elif workspace := st.session_state.get('open_candidate_import'):
            candidate_import_dialog(store, workspace, actor)
        elif workspace := st.session_state.get('open_add_source'):
            add_source_dialog(manager, workspace, actor)
        elif workspace := st.session_state.get('open_discovery'):
            discovery_dialog(manager, workspace, actor)
        elif request := st.session_state.get('open_search_setup'):
            search_setup_dialog(store, manager, request, actor)
        elif request := st.session_state.get('open_edit_candidate'):
            edit_candidate_dialog(store, request[0], request[1], actor)
        elif request := st.session_state.get('open_source_remark'):
            source_remark_dialog(store, *request)
        elif request := st.session_state.get('open_deleted'):
            deleted_dialog(store, request[0], request[1], actor)
        elif workspace := st.session_state.get('open_pending_approval'):
            pending_approval_dialog(store, workspace, actor)
        elif request := st.session_state.get('open_results'):
            results_dialog(store, request[0], request[1], actor,
                           job_id=request[2] if len(request) > 2 else None)
    except ValueError as exc:
        st.error(str(exc))


def prepare_search(workspace, kind, ids, operation='Search email', *, resume=False):
    request_dialog('open_search_setup', {'workspace': workspace, 'kind': kind,
        'ids': list(dict.fromkeys(ids)), 'operation': operation, 'resume': resume, 'token': uuid.uuid4().hex})


def prepare_selected_search(store, workspace, actor, kind, visible_ids):
    # Read at click time so rapid ticks followed by Search use the latest IDs.
    scope = 'sources' if kind == 'candidate' else 'candidates'
    prepare_search(workspace, kind, selected_ids(store, workspace, actor, scope, visible_ids))


def prepare_candidate_edit(store, workspace, actor, visible_ids):
    request_dialog('open_edit_candidate', (workspace, selected_ids(store, workspace, actor, 'candidates', visible_ids)))


def prepare_add_to_outreach(store, workspace, actor, visible_ids):
    ids = selected_ids(store, workspace, actor, 'candidates', visible_ids)
    summary = store.outreach_selection(workspace, ids)
    request_dialog('open_outreach_confirmation', {'workspace': workspace, 'action': 'add',
        'selected': summary['selected'], 'eligible_ids': summary['eligible_ids'], 'summary': summary, 'token': uuid.uuid4().hex})


def prepare_remove_from_outreach(store, workspace, ids, *, selected_count=None):
    ids = list(dict.fromkeys(ids))
    available = store.list(outreach, workspace, ids=ids)
    request_dialog('open_outreach_confirmation', {'workspace': workspace, 'action': 'remove',
        'selected': len(ids) if selected_count is None else selected_count,
        'eligible_ids': [row['id'] for row in available], 'token': uuid.uuid4().hex})


def dismiss_outreach_confirmation():
    if st.session_state.pop('open_outreach_confirmation', None) is not None:
        dialog_closed()


def outreach_confirmation_dialog(store, request, actor):
    adding = request['action'] == 'add'
    workspace = request['workspace']
    ids = request['eligible_ids']
    @managed_dialog('Add to outreach' if adding else 'Remove from outreach',
                    width='medium', on_dismiss=dismiss_outreach_confirmation)
    def show():
        st.caption(WORKSPACES[workspace])
        held_candidates = {}
        acknowledged = False
        if adding:
            summary = request['summary']
            noun = 'candidate' if request['selected'] == 1 else 'candidates'
            st.write(f"{len(ids):,} of {request['selected']:,} selected {noun} will be added to the outreach list.")
            email_conflicts = summary['email_conflicts']
            if excluded := request['selected'] - len(ids):
                reasons = ((summary['already_in_outreach'], 'already on the outreach list'),
                           (summary['missing_email'], 'with no email address'),
                           (summary['invalid_email'], 'with an invalid email address'),
                           (summary['unavailable'], 'deleted or no longer available'),
                           (len(email_conflicts), 'with a duplicate email address'))
                st.write(f'{excluded:,} excluded')
                st.markdown('\n'.join(f'- {count:,} {reason}' for count, reason in reasons if count))
            if email_conflicts:
                st.markdown('**Candidates excluded for duplicate email**')
                st.text('\n'.join(email_conflicts.values()))
            held_candidates = summary['held_candidates']
            if held_candidates:
                st.markdown('**Held candidates to be added**')
                st.text('\n'.join(candidate['name'] for candidate in held_candidates.values()))
                acknowledged = st.checkbox('I acknowledge that the candidates listed above are held and want to add them.',
                                             key='outreach_confirmation_held:' + request['token'])
        else:
            st.write(f"{len(ids):,} candidates of {request['selected']:,} selected will be removed from outreach list.")
            st.caption('Their candidate pool records and correspondence history will be retained.')
            if len(ids) < request['selected']:
                st.caption(f"{request['selected'] - len(ids):,} selected entries could not be matched to the current outreach list.")
        with st.container(horizontal=True, horizontal_alignment='right'):
            if st.button('Cancel', key='outreach_confirmation_cancel:' + request['token']):
                close_dialog()
                return
            if st.button('Confirm add' if adding else 'Confirm removal', type='primary',
                         disabled=not ids or (bool(held_candidates) and not acknowledged),
                         key='outreach_confirmation_confirm:' + request['token']):
                try:
                    # Only the previewed IDs may be changed; the store rechecks
                    # current availability/membership atomically before writing.
                    if adding:
                        approved = {id: row['revision'] for id, row in held_candidates.items()} if acknowledged else {}
                        result = store.add_candidates_to_outreach(
                            workspace, ids, acknowledged_held=approved, actor=actor, return_details=True)
                        count = result['added']
                        skipped = len(result['email_conflicts'])
                        conflicts = {**summary['email_conflicts'], **result['email_conflicts']}
                        st.session_state['flash:outreach_email_conflicts'] = list(conflicts.values())
                    else:
                        count = store.remove_outreach(workspace, ids, actor=actor)
                        skipped = 0
                    message = f"{'Added' if adding else 'Removed'} {count:,} candidates {'to' if adding else 'from'} outreach list."
                    if count + skipped < len(ids):
                        message += ' Entries that changed since confirmation opened were skipped.'
                    dismiss_outreach_confirmation()
                    flash(message)
                    refresh_tables()
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
    show()






def add_source_dialog(manager, workspace, actor):
    @managed_dialog('Add source', width='large', on_dismiss=dismiss_search_setup)
    def show():
        st.caption(WORKSPACES[workspace])
        method_key = 'source_entry_method:' + workspace
        flow = st.session_state.get('add_source_flow', {})
        if setup := flow.get('setup'):
            st.subheader('Candidate search options')
            search_setup_dialog(manager.store, manager, setup, actor, integrated=True)
            return
        if job_id := flow.get('job_id'):
            if st.button('Back to resume list', icon=':material/arrow_back:', key='add_source_back_to_review',
                         on_click=while_open(st.session_state.update),
                         args=({'add_source_flow': {}, method_key: 'Resume review'},)):
                return
            _review_source_run(manager, workspace, actor, job_id)
            return

        reviews = active_reviews(manager.store, workspace, actor)
        method = st.segmented_control('Entry method', ['Inspect a URL', 'Resume review', 'Import seed sources'],
            default='Inspect a URL', required=True, key=method_key,
            format_func=lambda mode: f'Resume review ({len(reviews):,})' if mode == 'Resume review' else mode)
        if method == 'Resume review':
            _resume_source_review(manager.store, workspace, actor, reviews)
            if st.button('Close', key='add_source_review_close'):
                close_dialog()
            return
        importing = method == 'Import seed sources'
        ready = None
        if importing:
            ready = preview_seed_sources(manager.store, workspace)
        else:
            with st.form('add_source'):
                url = st.text_input('Source URL', placeholder='https://…', key='source_url:' + workspace)
                if st.form_submit_button('Inspect source', icon=':material/search:', type='primary', width='stretch'):
                    run_source_search(manager, workspace, url, actor)
            if TEST_MODE:
                st.caption('Use a fictitious URL from this workspace, such as ' +
                           ('https://aurora-launchpad.test/directory' if workspace == 'founders' else 'https://summit-experts.test/directory'))
        with st.container(key='seed_source_import_actions' if importing else None, horizontal=True,
                          horizontal_alignment='right' if importing else 'left', vertical_alignment='center',
                          gap='small'):
            if ready is not None:
                st.button(f'Import {len(ready):,} seed source(s)', type='primary', disabled=not ready,
                          key='import_seed_sources:' + workspace, on_click=while_open(save_seed_sources),
                          args=(manager.store, workspace, actor, ready))
            cancelled = st.button('Cancel', key='add_source_cancel')
        if cancelled:
            close_dialog()
    show()


def _resume_source_review(store, workspace, actor, entries):
    if not entries:
        st.caption('No source reviews to resume.')
        return
    lookup = {entry['root']['id']: entry for entry in entries}

    def label(identifier):
        entry = lookup[identifier]
        run = entry['current']
        name = (run.get('source_preview') or {}).get('name') or run['source_url']
        created = run.get('created_at')
        return ' · '.join(filter(None, (name, entry['label'], local_time(created) if created else None)))

    root_id = st.selectbox('Source review', list(lookup), format_func=label, key='resume_source:' + workspace)
    entry = lookup[root_id]
    run = entry['current']
    if len(entry['runs']) > 1:
        runs = {item['id']: item for item in entry['runs']}
        selected = st.selectbox('Candidate search run', list(runs), index=list(runs).index(run['id']),
            key='resume_source_run:' + root_id,
            format_func=lambda identifier: local_time(runs[identifier].get('created_at')) + ' · ' + runs[identifier]['status'])
        run = runs[selected]
    with st.container(horizontal=True, gap='small'):
        st.button('Open review', type='primary', key='resume_source_open:' + workspace,
            on_click=while_open(st.session_state.update), args=({'add_source_flow': {'job_id': run['id']}},))
        if st.button('Discard from resume list', key='resume_source_discard:' + workspace,
                     help='Remove this review from your list. Saved sources, candidate results and research history are kept.'):
            try:
                store.discard_source_review(workspace, root_id, actor)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.toast('Source review removed from your resume list.')
                st.rerun()


def _review_source_run(manager, workspace, actor, job_id):
    store = manager.store
    run = store.get(jobs, workspace, job_id)
    if not run or run['actor'] != actor or not run.get('source_url'):
        st.info('This source review is no longer available.')
        return
    inspecting = run.get('source_stage') == 'inspect'
    if run['status'] in {'queued', 'running'}:
        st.subheader('Inspecting source' if inspecting else 'Searching for candidates')
        st.progress(min(1.0, run.get('completed', 0) / max(1, run.get('total', 1))), text=run['message'])
        st.caption('You can close this window and return through Resume review.')
        if os.getenv('PRISM_RESEARCH_JOB') and manager.can_start_worker(run) and st.button('Start worker', key='source_review_start_worker'):
            manager.start_worker(workspace, job_id)
            st.rerun()
        if st.button('Stop search', key='source_review_stop'):
            stop_search(manager, workspace, job_id, actor)
        if st.button('Close', key='source_review_close'):
            close_dialog()
        return
    if inspecting and not run.get('source_inspection_completed'):
        if st.button('Retry inspection', key='source_review_retry_inspection'):
            run_source_search(manager, workspace, run['source_url'], actor, retry_id=job_id)
    elif run.get('source_inspection_id') and not run.get('coverage') and run['status'] in {'partial', 'failed', 'cancelled'}:
        if st.button('Retry candidate search', key='source_review_retry_candidate'):
            prepare_source_candidate_search(workspace, run['source_inspection_id'], run['ids'][0], retry=True)
            st.rerun()
    results_content(store, workspace, 'candidate', actor, job_id, integrated=True)


def preview_seed_sources(store, workspace):
    from prism.downloads import render_download
    from prism.full_screen import full_screen_table, reset
    from . import source_import

    st.caption('Enter one source per row. Source and Source URL are required. Imported sources can be selected for research in Sources.')
    render_download('Download Excel template', source_import.template_xlsx(),
                    filename=source_import.TEMPLATE_FILENAME,
                    mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    key='seed_source_template:' + workspace, expected_prefix=b'PK\x03\x04')
    upload = st.file_uploader('Seed source CSV or Excel file', type=['csv', 'xlsx'],
                              key='seed_source_upload:' + workspace)
    full_key = 'seed_source_preview:' + workspace
    if upload is None:
        reset(full_key)
        return
    try:
        entries = source_import.read_upload(upload)
    except ValueError as exc:
        st.error(str(exc))
        return
    if not entries:
        st.info('Add source rows below the headings and upload the file again.')
        return
    review = source_import.preview(store, workspace, entries)
    headings = {label: fields[0] for label, fields in source_import.HEADERS.items()
                if workspace == 'judges' or label != 'Judge type'}
    ready_numbers = {item['number'] for item in review if item['result'] == source_import.READY}
    ready = [(number, row) for number, row in entries if number in ready_numbers]
    with full_screen_table(full_key, f'{len(ready):,} ready to import. {len(review) - len(ready):,} skipped.') as height:
        st.dataframe([{'Row': item['number'], **{label: item['source'].get(field, '') for label, field in headings.items()},
                       'Result': item['result']} for item in review],
                     hide_index=True, height=height, column_config={'Source': st.column_config.TextColumn(pinned=True)},
                     alt='Seed source import preview')
    return ready


def save_seed_sources(store, workspace, actor, entries):
    from .source_import import save

    added = save(store, workspace, entries, actor)
    message = f'Imported {added:,} seed source(s).'
    if skipped := len(entries) - added:
        message += f' {skipped:,} skipped because the list changed.'
    flash(message)
    refresh_tables()
    dismiss_search_setup()
    st.rerun()


def run_depth_choice(config, key, summary):
    """Choose one run's research depth; returns the settings that depth gives this run."""
    active = config['research_depth']
    options = [depth for depth in RESEARCH_DEPTHS if depth != 'Custom' or active == 'Custom']
    depth = st.segmented_control('Research depth', options, default=active, required=True, key=key,
        help='Low is a quick first pass, Medium suits routine research and High searches more widely. High takes longer '
             'and may use more provider credits. Applies to this run only; the default comes from Settings.')
    config = research_depth_preview(config, depth)
    st.caption(summary(config) + (' · Default from Settings' if depth == active else ''))
    return config


def count_label(count, noun, plural=None):
    return f'{count:,} {noun if count == 1 else plural or noun + "s"}'


def discovery_dialog(manager, workspace, actor):
    @managed_dialog('Search for more candidates', width='large', on_dismiss=dismiss_search_setup)
    def show():
        config = manager.settings.load()
        st.caption(WORKSPACES[workspace] + ' · Settings apply to this search only')
        # Outside the form, so choosing a depth updates the limits below straight away.
        config = run_depth_choice(config, 'discovery_depth:' + workspace, lambda limits:
            f"Up to {count_label(limits['max_discovery_pages'], 'web page')} and "
            f"{count_label(limits['max_discovery_results'], 'candidate')} per discovery task")
        depth = config['research_depth']
        with st.form('candidate_discovery:' + workspace):
            if workspace == 'judges':
                left, right = st.columns(2)
                methods = left.multiselect('Discovery methods', list(CHANNELS), default=['web'], format_func=CHANNELS.get,
                    key='judge_discovery_methods')
                categories = right.multiselect('Judge types', list(JUDGE_TYPES), default=['academic'], format_func=JUDGE_TYPES.get,
                    key='judge_discovery_types')
            else:
                methods = ['web']
                categories = st.multiselect('Startup source types', list(STARTUP_SOURCES),
                    default=['portfolio', 'accelerator', 'university'], format_func=STARTUP_SOURCES.get,
                    key='startup_discovery_sources')
            left, right = st.columns(2)
            prefix = 'judge_discovery' if workspace == 'judges' else 'startup_discovery'
            country = left.text_input('Country/region or code', placeholder='Singapore or SG; leave empty for worldwide',
                                      key=prefix + '_country')
            keywords = right.text_input('Sector or keywords', placeholder='Climate technology, food systems, robotics…',
                                         max_chars=200, key=prefix + '_keywords')
            if workspace == 'founders':
                st.caption('Search public startup pages and research missing founder names. Enter a country/region or sector/keywords.')
            else:
                st.caption('OpenAlex searches academics. Enter a sector or keywords to focus the search.')
            changes = {'research_depth': depth}
            with st.expander('Search settings'):
                left, right = st.columns(2)
                options = ['Brave', 'Tavily', 'DuckDuckGo']
                changes['search_provider'] = left.selectbox('Search provider', options,
                    index=options.index(config['search_provider']), key='discovery_search_provider:' + workspace)
                options = ['Firecrawl', 'Crawl4AI', 'Built-in reader']
                changes['crawler_provider'] = right.selectbox('Crawler', options,
                    index=options.index(config['crawler_provider']), key='discovery_crawler:' + workspace)
                changes['max_discovery_pages'] = left.number_input('Web pages per discovery task', min_value=1, max_value=20,
                    value=int(config['max_discovery_pages']), key=f'discovery_pages:{workspace}:{depth}')
                changes['max_discovery_results'] = right.number_input('Candidates per discovery task', min_value=1, max_value=100,
                    value=int(config['max_discovery_results']), key=f'discovery_results:{workspace}:{depth}')
                changes['search_fallback'] = st.checkbox('Use configured search-provider fallback', value=config['search_fallback'],
                    key='discovery_search_fallback:' + workspace)
                changes['crawler_fallback'] = st.checkbox('Use other crawlers and the built-in reader as fallback',
                    value=config['crawler_fallback'], key='discovery_crawler_fallback:' + workspace)
                changes['website_discovery'] = st.checkbox('Find missing official organisation websites',
                    value=config['website_discovery'], key='discovery_websites:' + workspace)
                changes['pdf_search'] = st.checkbox('Include targeted public-PDF searches', value=config['pdf_search'],
                    key='discovery_pdf:' + workspace)
            st.caption('Results open for review before you add them to the candidates pool.')
            if TEST_MODE:
                st.caption('Discovery is simulated. No provider credits are used.')
            else:
                st.caption('Requests use the shared limits and may use provider credits.')
            if st.form_submit_button('Start search', type='primary', icon=':material/travel_explore:', key='discovery_start',
                                     width='stretch'):
                try:
                    manager.submit_discovery(workspace, {'methods': methods, 'categories': categories,
                        'country': country, 'keywords': keywords}, actor, config_overrides=changes)
                    dismiss_search_setup()
                    flash('Candidate discovery started. Results will open for review.')
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
        if st.button('Cancel', key='discovery_cancel'):
            close_dialog()
    show()


def search_setup_dialog(store, manager, request, actor, *, integrated=False):
    workspace, kind = request['workspace'], request['kind']
    def show():
        config = manager.settings.load()
        prefix = 'search_setup:' + request['token'] + ':'
        st.caption(WORKSPACES[workspace] + ' · Settings apply to this search only')
        operation = request['operation']
        chosen = []
        enrichment_mode = 'missing'
        if kind == 'contact':
            options = actions_for(workspace)
            descriptions = {
                'Profile research': 'Research published roles, founder identities and organisation details. Fill missing profile fields and save sources; retain existing values when sources differ. Runs before email research.',
                'Eligibility & experience': ('Find graduation years and student-status evidence for the candidate and supported co-founders. New evidence needs review before establishing eligibility for 2027.'
                    if workspace == 'founders' else 'Research all professional roles, dates and explicitly stated relevant or total years. Judges require both three relevant years in the selected category and fifteen total working years. New evidence needs review; overlapping roles count once.'),
                'Judge category': 'Research whether the person belongs to Industry (startup founders and corporate leaders), Academics, Venture capital, Policymaking, or Technology transfer. Fill an unclassified category; retain reviewed categories and flag conflicting suggestions.',
                'Search email': 'Look for a published individual email address. Optional Hunter or Apollo searches are used only if enabled and public sources find no address; provider credits may apply.',
                'Infer email': 'Suggest an email address from the organisation’s published staff email patterns. Runs only when no individual address is available. An inferred address is unverified.',
                'Verify email': 'Check existing, newly found or inferred addresses with free SMTP verification first, without sending an email. Selected paid fallbacks run only when the free check is inconclusive. Candidates without an individual address are skipped.',
            }
            labels = {
                'Profile research': 'Research profile details',
                'Eligibility & experience': 'Check founder eligibility' if workspace == 'founders' else 'Check judge experience',
                'Judge category': 'Classify judge category',
                'Search email': 'Find an email',
                'Infer email': 'Infer an email',
                'Verify email': 'Verify an email',
            }
            for title, profile_group in (('Profile and suitability', True), ('Email', False)):
                st.markdown(f'**{title}**')
                with st.container(horizontal=True, gap='small'):
                    for action in options:
                        if (action in PROFILE_ACTIONS) != profile_group:
                            continue
                        if st.toggle(labels[action], value=profile_group or action in {'Search email', 'Verify email'},
                                     help=descriptions[action], key=prefix + 'action:' + action):
                            chosen.append(action)
            chosen = ordered_actions(chosen) if chosen else []
            st.caption('Research mode')
            mode_key = prefix + 'mode'
            mode = st.session_state.setdefault(mode_key, 'Fill missing information')
            mode_help = {
                'Fill missing information': 'Research gaps in the selected profiles and reuse existing checked eligibility evidence and reviewed judge categories. This is the default mode.',
                'Refresh existing information': 'Look for newer or conflicting information even when evidence already exists. Retain reviewed evidence and existing profile values; save differences for review.',
            }
            for column, option in zip(st.columns(2), mode_help):
                column.button(option, key=mode_key + ':' + option, width='stretch', help=mode_help[option],
                    type='primary' if mode == option else 'secondary', icon=':material/check:' if mode == option else None,
                    on_click=while_open(st.session_state.update), args=({mode_key: option},))
            enrichment_mode = 'refresh' if mode == 'Refresh existing information' else 'missing'
        researching = kind == 'candidate' or any(action in chosen for action in (*PROFILE_ACTIONS, 'Search email', 'Infer email'))
        changes = {}
        if researching:
            def depth_summary(limits):
                if kind == 'candidate':
                    return (f"Up to {count_label(limits['max_pages_per_source'], 'page')} per source, "
                            f"{count_label(limits['source_batch_size'], 'profile')} per batch")
                parts = []
                if any(action in PROFILE_ACTIONS for action in chosen):
                    parts.append(f"{count_label(limits['enrichment_max_pages'], 'profile page')} and "
                                 f"{count_label(limits['enrichment_max_queries'], 'profile search', 'profile searches')}")
                if 'Search email' in chosen or 'Infer email' in chosen:
                    parts.append(f"{count_label(limits['max_contact_pages'], 'email page')} and "
                                 f"{count_label(limits['max_contact_queries'], 'email search', 'email searches')}")
                return 'Up to ' + ', plus '.join(parts) + ' per candidate'
            config = run_depth_choice(config, prefix + 'depth', depth_summary)
            changes['research_depth'] = config['research_depth']
        depth_prefix = f"{prefix}{config['research_depth']}:"
        table = sources if kind == 'candidate' else candidates
        selected = request['ids']
        available = {row['id']: row for row in store.list(table, workspace, ids=selected)}
        if request.get('source_inspection_id'):
            if not callable(getattr(manager, '_validate_inspection', None)):
                st.error('Restart the sourcing app to load stage 2 candidate search.')
                return
            inspection = store.get(jobs, workspace, request['source_inspection_id'])
            manager._validate_inspection(inspection, actor)
            preview = inspection['source_preview']
            available[preview['id']] = preview
            st.caption('Stage 2 · Candidate search using the inspected source')
        searchable = [id for id in selected if id in available and
                      (kind == 'candidate' or any(eligible(available[id], action) for action in chosen))]
        noun = 'source' if kind == 'candidate' else 'candidate'
        st.markdown(f'**{len(selected):,} selected · {len(searchable):,} {noun}{"s" if len(searchable) != 1 else ""} to search**')
        unavailable = len(selected) - sum(id in available for id in selected)
        if unavailable:
            st.caption(f'{unavailable:,} selected entries are no longer available and will be skipped.')
        without_mailbox = sum(id in available and not individual_mailbox(available[id]) for id in selected)
        if chosen == ['Verify email'] and without_mailbox:
            st.caption(f'{without_mailbox:,} candidates without an individual mailbox will be skipped.')
        if chosen == ['Infer email'] and any(id in available and individual_mailbox(available[id]) for id in selected):
            st.caption('Candidates with an existing individual mailbox will be skipped.')
        blocked = kind == 'contact' and not chosen
        advanced = st.expander('Advanced options', icon=':material/tune:') if kind == 'contact' and chosen else None
        if 'Verify email' in chosen:
            if TEST_MODE:
                st.caption('Verification is simulated in this test version.')
            else:
                st.caption('Verification starts with a free SMTP check. Catch-all or blocked checks remain unconfirmed unless a selected fallback resolves them. No email is sent.')
        if advanced is not None and any(a in chosen for a in ('Search email', 'Verify email')):
            advanced.caption('Paid email fallbacks run after free methods return no conclusive result.')
            for provider, setting in (('Hunter', 'hunter_enabled'), ('Apollo', 'apollo_enabled')):
                ready = TEST_MODE or bool(manager.settings.key(provider))
                changes[setting] = advanced.checkbox('Use ' + provider + ' as a fallback',
                    value=bool(ready and config['paid_enrichment'] and config[setting]),
                    disabled=not ready, key=prefix + setting,
                    help='May use provider credits. Configure the API key in Settings.' if not ready else
                    'Email discovery: used only if public sources find no address. Verification: used only if free SMTP is inconclusive.')
            changes['paid_enrichment'] = changes['hunter_enabled'] or changes['apollo_enabled']
        if researching:
            crawler_options = ['Firecrawl', 'Crawl4AI', 'Built-in reader']
            if kind == 'candidate':
                st.caption('Scan the selected sources for published information. Use Profile enrichment in Candidates pool for follow-up research.')
                crawler_column = st.columns(2)[0]
            else:
                left, crawler_column = advanced.columns(2)
                search_options = ['Brave', 'Tavily', 'DuckDuckGo']
                changes['search_provider'] = left.selectbox('Search provider', search_options,
                    index=search_options.index(config['search_provider']), key=prefix + 'search')
            changes['crawler_provider'] = crawler_column.selectbox('Crawler', crawler_options,
                index=crawler_options.index(config['crawler_provider']), key=prefix + 'crawler')
            with (advanced if advanced is not None else st.expander('Research options')):
                if any(a in PROFILE_ACTIONS for a in chosen):
                    changes['enrichment_max_pages'] = st.number_input('Profile pages per candidate or startup', min_value=1, max_value=input_maximum('enrichment_max_pages', 12),
                        value=int(config.get('enrichment_max_pages', 6)), key=depth_prefix + 'profile_pages',
                        help='Maximum pages shared by profile, eligibility and category research. Already-read pages are reused within the run. Email research has separate limits.')
                    changes['enrichment_max_queries'] = st.number_input('Profile search queries per candidate or startup', min_value=0, max_value=input_maximum('enrichment_max_queries', 4),
                        value=int(config.get('enrichment_max_queries', 2)), key=depth_prefix + 'profile_queries',
                        help='Maximum targeted searches shared by profile, eligibility and category research. Zero skips these searches. Official website lookup has its own limits.')
                if kind == 'candidate':
                    changes['max_pages_per_source'] = st.number_input('Pages per source', min_value=1, max_value=input_maximum('max_pages_per_source', 10),
                        value=int(config['max_pages_per_source']), key=depth_prefix + 'pages')
                    changes['adaptive_source_depth'] = st.checkbox('Adapt source depth automatically',
                        value=config.get('adaptive_source_depth', True), key=depth_prefix + 'adaptive_depth', disabled=is_test_instance())
                    st.caption('Uses one page for a complete roster, the normal limit for other sources, and up to five pages for useful cohort or team PDFs. Turn this off for a fixed page limit.')
                    changes['source_batch_size'] = st.number_input('Source profiles per batch', min_value=1, max_value=input_maximum('source_batch_size', 100),
                        value=int(config.get('source_batch_size', 30)), key=depth_prefix + 'batch_size')
                    changes['restart_source_scan'] = False if request.get('resume') else st.checkbox(
                        'Start again from the first batch', value=False, key=prefix + 'restart_source_scan')
                    st.caption('Searches continue saved progress by default. Large text-only pages are read in bounded sections.')
                if 'Profile research' in chosen:
                    changes['website_discovery'] = st.checkbox('Find missing official organisation websites',
                        value=config['website_discovery'], key=prefix + 'websites')
                if 'Search email' in chosen:
                    changes['pdf_search'] = st.checkbox('Include targeted public-PDF searches', value=config['pdf_search'], key=prefix + 'pdf')
                if kind == 'contact':
                    changes['search_fallback'] = st.checkbox('Use search provider fallbacks', value=config['search_fallback'], key=prefix + 'search_fallback')
                changes['crawler_fallback'] = st.checkbox('Use free page-reading fallbacks',
                    value=config['crawler_fallback'], key=prefix + 'crawler_fallback')
            if TEST_MODE:
                st.caption('Research is simulated. No provider credits are used.')
            elif kind == 'candidate':
                st.caption('Page-reading and language-model requests use the shared limits and may use provider credits.')
        if advanced is not None and not TEST_MODE:
            if changes.get('paid_enrichment'):
                st.caption('Paid email fallbacks are on and may use provider credits.')
            elif any(a in chosen for a in ('Search email', 'Verify email')):
                st.caption('Paid email fallbacks are off.')
            if any(action in chosen for action in (*PROFILE_ACTIONS, 'Search email', 'Infer email')):
                st.caption('Configured search, page-reading and language-model providers may use credits.')
        cap = int(config['max_sources_per_run'] if kind == 'candidate' else config['max_candidates_per_run'])
        if len(searchable) > cap:
            st.info(f'Select at most {cap:,} entries for one search.')
        with st.container(horizontal=True, horizontal_alignment='right', gap='small'):
            if st.button('Cancel', key='search_setup_cancel'):
                if integrated:
                    st.session_state['add_source_flow'].pop('setup', None)
                    st.rerun()
                close_dialog()
                return
            if st.button('Start search' if kind == 'candidate' else 'Start enrichment', type='primary', icon=':material/search:', key='search_setup_start',
                         disabled=not searchable or len(searchable) > cap or blocked,
                         help='Run the selected actions within the configured request limits. Search, page-reading and language-model providers may use credits.' if kind == 'contact' else None):
                kwargs = {'config_overrides': changes}
                if kind == 'contact':
                    kwargs['operations'] = chosen
                    kwargs['enrichment_mode'] = enrichment_mode
                if request.get('source_inspection_id'):
                    kwargs['source_inspection_id'] = request['source_inspection_id']
                    kwargs['retry_source'] = bool(request.get('retry_source'))
                run_search(manager, store, workspace, kind, searchable, actor, operation, **kwargs)
    if integrated:
        show()
    else:
        managed_dialog('Confirm candidate search' if kind == 'candidate' else 'Profile enrichment',
                       width='small' if kind == 'candidate' else 'medium', on_dismiss=dismiss_search_setup)(show)()


def sources_page(store, manager, workspace, actor):
    from .startup_roster import source_scan_key

    actions = page_header('Sources', 'Select seed sources to search.')
    def result_controls():
        search_log_button(store, workspace, actor, 'sources', records)
    records = store.list(sources, workspace)
    saved_progress = store.preferences_with_prefix(f'source_scan:{workspace}:')
    display_timezone = ZoneInfo('Asia/Singapore')
    for row in records:
        searched_at = timestamp(row.get('last_searched_at'))
        row['last_searched_date'] = searched_at.astimezone(display_timezone).date().isoformat() if searched_at else ''
        if searched_at:
            progress = saved_progress.get(source_scan_key(workspace, row['id']), {})
            counts = (('Processed', progress.get('processed')), ('Available', progress.get('total')),
                      ('Remaining', progress.get('remaining')))
            row['last_searched_tooltip'] = [(label, f'{count:,}' if count is not None else '—')
                                            for label, count in counts]
        row['source_quality_label'] = 'Needs review' if row.get('source_review_required') else ''
        if row.get('source_review_required') and row.get('source_review_reason'):
            st.warning(row['name'] + ': ' + row['source_review_reason'])
    facets = [('Country/region', 'country'), ('Organisation', 'organization'), ('Source type', 'source_type')]
    columns = {'Source': 'name', 'Last searched': 'last_searched_date', 'Organisation': 'organization'}
    search_fields = ('name', 'organization', 'country', 'source_type', 'remark')
    if workspace == 'judges':
        for row in records:
            row['judge_types'] = source_judge_types(row)
        facets.insert(0, ('Judge type', 'judge_types'))
        columns['Judge type'] = 'judge_types'
        search_fields += ('judge_types',)
    columns.update({'Country/region': 'country', 'Type': 'source_type', 'Remark': 'remark'})
    if any(row.get('source_review_required') for row in records):
        columns['Source review'] = 'source_quality_label'
    table_key = f'sources:{workspace}'
    visible, columns = filter_bar(records, scope=workspace + ':sources', label='sources', columns=columns,
                         search_fields=search_fields, facets=facets, trailing=result_controls, table_toolbar=False,
                         sort_key=selected_table_key(table_key))
    visible_ids = [row['id'] for row in visible]
    selected_table(store, workspace, actor, 'sources', visible, columns, table_key,
                   selection_fragments=('source_footer',))
    reviews = active_reviews(store, workspace, actor, progress=saved_progress)
    ready = sum(entry['current']['status'] in COMPLETED_JOB_STATES for entry in reviews)
    with actions:
        st.button(f'Add source ({ready:,} to review)' if ready else 'Add source', icon=':material/add:', key='add_source:' + workspace,
                  on_click=request_dialog, args=('open_add_source', workspace),
                  help='Inspect a website, resume a source review, or import seed sources.')
    source_footer(store, workspace, actor, visible_ids, len(records))


def search_log_button(store, workspace, actor, scope, records):
    def open_log():
        subjects = tuple(selected_ids(store, workspace, actor, scope, [row['id'] for row in records]))
        request_dialog('open_search_log', {'workspace': workspace, 'scope': scope, 'subjects': subjects})

    st.button('Search log', icon=':material/history:', key=f'search_log_button:{workspace}:{scope}',
              on_click=open_log, help='View individual search results and outcomes for this workspace.')


@st.cache_resource(max_entries=4, show_spinner=False)
def _pool_rows(_store, url, workspace, versions, day):
    """The pool's records as its table shows them. Every session shares them, so callers must not change them."""
    store = _store
    catalog = store.list(sources, workspace, include_deleted=True)
    from .provenance import source_catalog_index
    index = source_catalog_index(catalog)
    all_rows = [source_view(row, index=index) for row in store.list(candidates, workspace)]
    if workspace == 'judges':
        known = store.list(outreach, workspace) + [row for row in catalog if not row.get('deleted_at')]
        all_rows = link_organisations(all_rows, known)
    for r in all_rows:
        r['readiness'] = candidate_status(r)
        r['has_evidence'] = has_evidence(workspace, r)
        r['eligibility_label'] = r.get('eligibility_label') or 'Needs review'
        r['judge_category_label'] = judge_type_label(r.get('judge_category'))
        r['judge_history_label'] = judge_history.pool_label(r) if workspace == 'judges' else ''
        r['experience_label'] = whole_experience_years(r.get('relevant_experience_months') or None)
        r['total_experience_label'] = whole_experience_years(r.get('total_experience_months') or None)
    return all_rows


def pool_rows(store, workspace):
    """The pool's records, prepared again only when a record changes or a new day starts."""
    # The versions are read first: a change saved meanwhile is at worst loaded twice, never missed.
    tables = (candidates, sources, outreach) if workspace == 'judges' else (candidates, sources)
    return _pool_rows(store, str(store.engine.url), workspace, tuple(store.version(table, workspace) for table in tables), date.today())


def pool_page(store, manager, workspace, actor):
    all_rows = pool_rows(store, workspace)
    footer = st.bottom.empty()
    pool_list(store, workspace, actor, all_rows, footer)


def _pool_outreach_statuses(store, workspace):
    from outreach.config import outreach_status_label
    from outreach.database import get_contacts
    from .config import AUDIENCES
    from .outreach_sync import QUEUES, decode_metadata

    contacts = get_contacts(store.engine, AUDIENCES[workspace], source_queue=QUEUES[workspace],
                            fields=('source_metadata', 'status', 'suppression_status'))
    statuses = {}
    for contact in contacts.itertuples(index=False):
        evidence = decode_metadata(contact.source_metadata)
        if candidate_id := evidence.get('prism_candidate_id') or evidence.get('candidate_id'):
            statuses[candidate_id] = outreach_status_label(contact.status, contact.suppression_status) or 'Not invited'
    return statuses


@st.fragment
def pool_list(store, workspace, actor, all_rows, footer):
    from prism.access import current
    from prism import user_access
    principal = current()
    if principal is None or principal.email != actor:
        st.rerun()
    actions = page_header('Candidates pool', 'Review profiles before adding candidates to outreach.', column_widths=(2, 3))
    with actions:
        st.button('Import candidates', icon=':material/upload:', key='import_candidates:' + workspace,
                  on_click=request_dialog, args=('open_candidate_import', workspace),
                  help='Upload a candidate file and review its entries before importing them into this workspace.')
        export_slot = st.container(width='content', gap='xsmall')
        st.button('Find more candidates', icon=':material/travel_explore:', key='discover_candidates:' + workspace,
                  on_click=request_dialog, args=('open_discovery', workspace),
                  help='Find candidates using your search criteria and selected research providers.')

    def contact_controls():
        search_log_button(store, workspace, actor, 'candidates', all_rows)
        pending_button(store, workspace)

    search_fields = ('name', 'organization', 'sector', 'country', 'email', 'discovery_source_label', 'readiness', 'remark')
    facets = list(PEOPLE_FACETS)
    if workspace == 'judges':
        facets.extend([('Judge category', 'judge_category_label'), ('Judge history', 'judge_history_label')])
    facets.extend([('Status', 'readiness'), QUALIFICATION_FACET, EVIDENCE_FACET, ('Source', 'discovery_source_label')])
    table_key = f'pool:{workspace}'
    tabs = user_access.tabs_for(user_access.snapshot(store.engine), principal, workspace)
    table_columns = pool_columns(workspace, outreach_status_column=not user_access.OUTREACH_TABS.isdisjoint(tabs))
    rows, columns = filter_bar(all_rows, scope=workspace + ':candidates', label='candidates', query_key='filter:' + workspace,
                      columns={**table_columns, 'Remark': 'remark'}, search_fields=search_fields,
                      facets=[*facets, *CONTACT_FACETS], trailing=contact_controls,
                      sort_key=selected_table_key(table_key), results_toolbar=True, show_filter_summary=False,
                      hidden_columns=('judge_history_label', 'contact_status'))
    if rows and 'contact_status' in columns.values():
        statuses = _pool_outreach_statuses(store, workspace)
        rows = [{**row, 'contact_status': statuses.get(row['id'], '')} for row in rows]
    visible_ids = [row['id'] for row in rows]
    selected_table(store, workspace, actor, 'candidates', rows, columns, table_key,
                   selection_fragments=('pool_actions',), organisation_links_resolved=True, export_slot=export_slot)
    with footer:
        pool_actions(store, workspace, actor, visible_ids, len(all_rows))


@st.fragment(key='source_footer')
def source_footer(store, workspace, actor, visible_ids, total):
    selected = selected_ids(store, workspace, actor, 'sources', visible_ids)

    def edit_remark():
        ids = selected_ids(store, workspace, actor, 'sources', visible_ids)
        if not ids:
            return
        rows = store.list(sources, workspace, ids=ids)
        if len(rows) != len(ids):
            st.warning('Some selected sources are no longer available. Select the sources again.')
            refresh_tables()
            return
        request_dialog('open_source_remark', (workspace, rows))

    with st.bottom.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
        st.caption(f'{len(visible_ids):,} of {total:,} sources · {len(selected):,} selected')
        with st.container(horizontal=True, horizontal_alignment='right', gap='xsmall', width='content'):
            st.button('Search candidates from selected sources', icon=':material/search:', type='primary', disabled=not selected,
                      key=search_action_key('search_candidates:' + workspace), on_click=prepare_selected_search,
                      args=(store, workspace, actor, 'candidate', visible_ids),
                      help='Choose search options, then research candidates from the selected sources. Select at least one source first.')
            st.button('Edit remark', icon=':material/edit:', disabled=not selected,
                      key=search_action_key('source_remark:' + workspace), on_click=edit_remark,
                      help='Apply the same remark to all selected sources.')
            remove_button(store, workspace, actor, 'sources', selected)
            deleted_button(store, workspace, 'sources')


@st.fragment(key='pool_actions')
def pool_actions(store, workspace, actor, visible_ids, total):
    selected = selected_ids(store, workspace, actor, 'candidates', visible_ids)
    with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
        st.caption(f'{len(visible_ids):,} of {total:,} {workspace} · {len(selected):,} {workspace} selected')
        with st.container(horizontal=True, horizontal_alignment='right', gap='xsmall', width='content'):
            st.button('Enrich profiles', icon=':material/person_search:', disabled=not selected,
                      key=search_action_key('search_contacts:' + workspace), on_click=prepare_selected_search,
                      args=(store, workspace, actor, 'contact', visible_ids),
                      help='Research profiles, check eligibility or experience, and find or verify email addresses.')
            st.button('Add to outreach', icon=':material/playlist_add:', type='primary', disabled=not selected,
                key=search_action_key('add_to_outreach:' + workspace),
                on_click=prepare_add_to_outreach, args=(store, workspace, actor, visible_ids),
                help='Review how many selected candidates can be added, then confirm. Later pool edits update Outreach automatically.')
            st.button('Edit', icon=':material/edit:', disabled=not selected, key='edit_candidates:' + workspace,
                      on_click=prepare_candidate_edit, args=(store, workspace, actor, visible_ids),
                      help='Edit the selected candidate’s profile, contact details, eligibility evidence and review notes.')
            with st.popover('More actions', icon=':material/more_horiz:', key='pool_more:' + workspace):
                remove_button(store, workspace, actor, 'candidates', selected)
                deleted_button(store, workspace, 'candidates')


def source_remark_dialog(store, workspace, rows):
    @managed_dialog('Edit source remark', on_dismiss=dismiss_edit)
    def show():
        count = len(rows)
        st.caption(f'{count:,} sources selected' if count > 1 else f'1 source selected · {rows[0]["name"]}')
        existing = {row.get('remark') or '' for row in rows}
        if count > 1:
            st.caption('Saving applies this remark to every selected source. Leave it blank to clear their remarks.')
        with st.form('source_remark:' + str(rendering_epoch()), enter_to_submit=False):
            remark = st.text_area('Remark', value=next(iter(existing)) if len(existing) == 1 else '')
            with st.container(horizontal=True, horizontal_alignment='right'):
                cancel = st.form_submit_button('Cancel')
                save = st.form_submit_button('Save changes', type='primary')
        if cancel:
            close_dialog()
        elif save:
            try:
                changed = store.save_source_remarks(workspace, rows, remark)
            except ValueError as exc:
                st.error(str(exc))
                return
            except SQLAlchemyError:
                st.error('The remarks could not be saved. Try again.')
                return
            if not changed:
                close_dialog()
                return
            dismiss_edit()
            flash('Source remark saved.' if count == 1 else f'Remark saved for {count:,} sources.')
            refresh_tables()
            st.rerun()
    show()


SCROLL_TOP_JS = """
export default function ({parentElement, data}) {
  const host = parentElement.host || parentElement;
  const dialog = host.closest('[role="dialog"]');
  if (!dialog) return;
  const previous = dialog.dataset.prismCandidate;
  dialog.dataset.prismCandidate = data;
  if (previous === undefined || previous === data) return;
  for (let node = host.parentElement; node && node !== document.body; node = node.parentElement) node.scrollTop = 0;
}
"""


def start_at_top(record_id):
    """The window stays open between candidates, so return to the top when the candidate changes."""
    st.components.v2.component('prism_edit_candidate_top', js=SCROLL_TOP_JS)(
        data=record_id, key='edit_candidate_top', height=0)


def rerun_window():
    """Redraw the open window only. A full rerun would close and reopen it."""
    try:
        st.rerun(scope='fragment')
    except StreamlitAPIException:
        st.rerun()


def edit_candidate_dialog(store, workspace, ids, actor):
    # Snapshot revisions on opening. A later concurrent change must be reported,
    # rather than silently overwritten, even if another event reruns the host.
    scope = (workspace, tuple(ids))
    snapshot = st.session_state.get('edit_candidate_snapshot')
    if not snapshot or snapshot['scope'] != scope:
        available = {row['id']: row for row in store.list(candidates, workspace, ids=ids)}
        records = {id: available[id] for id in ids if id in available}
        snapshot = {'scope': scope, 'records': records, 'next_id': next(iter(records), None)}
        st.session_state.edit_candidate_snapshot = snapshot
    records = snapshot['records']
    candidate_ids = list(records)
    @managed_dialog('Edit candidate' if len(records) == 1 else 'Edit candidates', width='large', on_dismiss=dismiss_edit)
    def show():
        if not records:
            st.info('These candidates are no longer available. Close this window and refresh the list.')
            with st.container(key='edit_candidate_actions', horizontal=True, horizontal_alignment='right'):
                st.button('Save changes', type='primary', disabled=True)
                if st.button('Cancel', key='edit_candidate_cancel'):
                    close_dialog()
        else:
            id = candidate_ids[0]
            if len(candidate_ids) > 1:
                if next_id := snapshot.pop('next_id', None):
                    st.session_state['edit_candidate_picker'] = next_id
                id = st.selectbox('Candidate', candidate_ids, key='edit_candidate_picker',
                    format_func=lambda id: (records[id].get('name') or 'Unnamed candidate') + ' · ' + records[id].get('organization', ''))
                start_at_top(id)
            position = candidate_ids.index(id)
            has_next = position + 1 < len(candidate_ids)
            row = records[id]
            source = source_info(row)
            previous_source = (source['discovery_source_name'], source['discovery_source_url'], bool(row.get('source_reviewed_at')))
            widget_scope = f'{workspace}:{id}:{rendering_epoch()}'
            key = lambda field: f'edit:{field}:{widget_scope}'
            profile_tab, evidence_tab = st.tabs(['Profile', RECORDS_TAB], key='edit_candidate_tabs:' + widget_scope)
            with profile_tab:
                left, right = st.columns(2)
                old_first, old_last = name_parts(row)
                first = left.text_input('First name', old_first, key=key('first_name'))
                last = right.text_input('Last name', old_last, key=key('last_name'))
                organization = left.text_input('Organisation', row.get('organization', ''), key=key('organization'))
                email = right.text_input('Email', row.get('email', ''), key=key('email'))
                country_column, category_slot = st.columns(2)
                country = country_column.text_input('Country/region *', row.get('country', ''), key=key('country'))
                if workspace == 'founders':
                    eligibility_slot = st.container()
                history = None
                if workspace == 'judges':
                    detected = judge_history.classify(row)
                    known = judge_history.chosen(row)
                    history = st.segmented_control('Judge history *', list(judge_history.LABELS),
                        format_func=judge_history.LABELS.get, key=key('judge_history'),
                        default=detected['judge_history'] if known else None,
                        help='Required. Past judges receive the returning-judge invitation in Outreach.')
                    if known:
                        st.caption(judge_history.BASIS_NOTES[detected['judge_history_basis']])
                    else:
                        st.caption(f"Suggested: {judge_history.LABELS[detected['judge_history']]}. "
                                   f"{judge_history.BASIS_NOTES[detected['judge_history_basis']]}")
                remark = st.text_area('Remark', value=row.get('remark') or '', key=key('remark'))
                with st.expander('Optional profile details', expanded=True):
                    if workspace == 'judges':
                        eligibility_slot = st.container()
                        st.markdown('**Other details**')
                    left, right = st.columns(2)
                    sector = left.multiselect('Sector', list(dict.fromkeys([*SECTOR_NAMES, *sector_names(row)])),
                        default=sector_names(row), key='edit:sector:' + widget_scope)
                    title = right.text_input('Job role' if workspace == 'judges' else 'Role / title', row.get('title', ''),
                                             key=key('title'))
                    organisation_url = left.text_input('Organisation website', row.get('organization_url', ''),
                                                       key=key('organization_url'))
                    linkedin_url = right.text_input('LinkedIn URL', row.get('linkedin_url', ''), key=key('linkedin_url'))
                    with left:
                        mailbox = mailbox_review_fields(row, key=key('mailbox'))
                    email_changed = email.strip().casefold() != str(row.get('email') or '').strip().casefold()
                    saved_source, saved_verification = email_reliability(row)
                    shown_source, shown_verification = ((email_fields.DEFAULT_SOURCE, email_fields.DEFAULT_VERIFICATION)
                                                        if email_changed else (saved_source, saved_verification))
                    sources = list(dict.fromkeys([*email_fields.SOURCES, shown_source]))
                    verifications = list(dict.fromkeys([*email_fields.VERIFICATIONS, shown_verification]))
                    if email_changed and email.strip():
                        st.caption('A new address is recorded as Manual input and Manually verified unless you choose otherwise.')
                    # A changed address starts again from Manual input and Manually verified.
                    state = 'changed' if email_changed else 'saved'
                    left, right = st.columns(2)
                    email_source = left.selectbox('Email source', sources, index=sources.index(shown_source),
                                                  key=key('email_source:' + state))
                    email_verification = right.selectbox('Email verification', verifications,
                        index=verifications.index(shown_verification), key=key('email_verification:' + state))
                    if origin := import_origin(row):
                        st.caption(origin)
                    if recovered := row.get('source_recovery_evidence'):
                        st.caption('Restored from Task 1 records · ' + recovered.get('source_organisation', '') +
                            (f' · seed {recovered["legacy_seed_id"]}' if recovered.get('legacy_seed_id') else ''))
                    if row.get('source_review_reason'):
                        st.info(row['source_review_reason'])
                    left, right = st.columns(2)
                    source_name = left.text_input('Source', previous_source[0], key=key('source_name'))
                    source_url = right.text_input('Source URL', previous_source[1], key=key('source_url'))
                    source_reviewed = st.checkbox('Discovery source reviewed', value=previous_source[2], key=key('source_reviewed'))
                    if url := web_url(previous_source[1]):
                        st.link_button('Open source', url)
            first, last = first.strip(), last.strip()
            name = row.get('name', '') if (first, last) == (old_first, old_last) else full_name(first, last)
            with evidence_tab:
                evidence, eligibility_problem, evidence_compare = evidence_editor(workspace, row, name=name, widget_scope=widget_scope)
                notes = st.text_area('Review notes', row.get('eligibility_review_notes', ''), key=key('eligibility_review_notes'))
                if row.get('evidence') or workspace == 'founders' and any(row.get(field) for field in
                        ('founder_evidence', 'founder_source_url', 'founder_discovery_note', 'founder_checked_urls')):
                    with st.expander('Research notes'):
                        if row.get('evidence'):
                            st.write(row['evidence'])
                        if workspace == 'founders':
                            founder_details(row)
            with eligibility_slot:
                eligibility, category, eligibility_title, profile_compare = profile_fields(workspace, row, evidence, name=name,
                    widget_scope=widget_scope, category_slot=category_slot)
            eligibility_problem = show_result(eligibility_title, workspace, row, evidence, eligibility, category,
                {'profile': profile_compare, 'evidence': evidence_compare}, name=name, scope=widget_scope, problem=eligibility_problem)
            with st.container(key='edit_candidate_actions', gap='xsmall'):
                errors = st.empty()
                if message := snapshot.pop('message', None):
                    # A toast would cover the window's close button.
                    errors.caption(f':green[:material/check_circle: {message}]', text_alignment='right')
                with st.container(horizontal=True, horizontal_alignment='right', vertical_alignment='center', gap='small'):
                    save = st.button('Save and next' if has_next else 'Save changes', type='primary',
                                     icon=':material/save:', key=key('save'))
                    cancel = st.button('Cancel', key='edit_candidate_cancel')
            if cancel:
                close_dialog()
                return
            if save:
                try:
                    if not name.strip() and row.get('name'):
                        raise ValueError('Enter a first or last name.')
                    if email.strip() and not valid_email(email):
                        raise ValueError('Enter a valid email address or leave it empty.')
                    if organisation_url.strip() and not web_url(organisation_url):
                        raise ValueError('Enter a valid organisation website or leave it empty.')
                    if linkedin_url.strip() and not web_url(linkedin_url):
                        raise ValueError('Enter a valid LinkedIn URL or leave it empty.')
                    if missing := missing_profile(workspace, {'country': country, 'judge_history': history, **eligibility}):
                        raise ValueError('Complete the required fields: ' + ', '.join(missing) + '.')
                    if eligibility_problem:
                        raise ValueError(eligibility_problem)
                    updated = changed_contact(row, {'name': name, 'first_name': first, 'last_name': last, 'organization': organization.strip(),
                        'organization_url': web_url(organisation_url), 'linkedin_url': web_url(linkedin_url),
                        'title': title.strip(), 'country': country.strip(), 'sector': '; '.join(sector),
                        'sector_manual': bool(row.get('sector_manual')) or sector != sector_names(row),
                        'email': email.strip(), 'remark': remark,
                        'eligibility_review_notes': notes.strip(),
                        **mailbox_values(row, mailbox),
                        **(judge_history.choose(row, history, 'edit') if history else {}),
                        'reviewed_at': now(), 'reviewed_by': actor})
                    if email.strip():
                        if (email_changed or email_source != saved_source) and email_source in email_fields.SOURCES:
                            updated['email_origin'] = email_fields.SOURCES[email_source]
                        if (email_changed or email_verification != saved_verification) and email_verification in email_fields.VERIFICATIONS:
                            updated.update(email_fields.verification_fields(email_verification, method='manual'))
                    updated = assess(workspace, eligibility_updates(workspace, row, updated, evidence, eligibility, category, name=name))
                    new_source = (source_name.strip(), source_url.strip(), source_reviewed)
                    if new_source != previous_source:
                        store.review_candidate_source(workspace, id, *new_source, actor, row['_revision'],
                                                      candidate_changes=updated)
                    else:
                        store.save_candidate_profile(workspace, updated, actor=actor, expected=row['_revision'])
                    if has_next:
                        records[id] = store.get(candidates, workspace, id) or row
                        discard_eligibility_drafts(widget_scope)
                        snapshot.update(next_id=candidate_ids[position + 1], message='Previous candidate saved.')
                        refresh_tables()  # The page behind is redrawn when the window closes.
                        rerun_window()
                    dismiss_edit()
                    flash('Candidate changes saved.')
                    refresh_tables()
                    st.rerun()
                except ValueError as exc:
                    errors.error(str(exc))
    show()


def mailbox_review_fields(row, *, key=None):
    options = ['Unclear', 'Individual', 'Shared / role']
    default = 'Individual' if individual_mailbox(row) else 'Shared / role' if row.get('email_type') == 'role_shared' else 'Unclear'
    kind = st.selectbox('Mailbox type', options, index=options.index(default), key=key)
    return kind


def mailbox_values(row, choice):
    if choice == 'Unclear' and not individual_mailbox(row) and row.get('email_type') != 'role_shared':
        return {'email_type': row.get('email_type', ''), 'mailbox_type': row.get('mailbox_type', 'unknown')}
    return {'email_type': {'Individual': 'individual', 'Shared / role': 'role_shared', 'Unclear': ''}[choice],
            'mailbox_type': {'Individual': 'person_specific', 'Shared / role': 'role_shared', 'Unclear': 'unknown'}[choice]}








SERVICE_DESCRIPTIONS = {
    'Brave': 'Web search', 'Tavily': 'Search and content retrieval', 'DuckDuckGo': 'Optional search connector',
    'OpenAlex': 'Academic discovery · API key optional. Used alongside the default provider.',
    'Google': 'Profile extraction and review', 'OpenAI': 'Profile extraction and review',
    'DeepSeek': 'Profile extraction and review', 'Anthropic': 'Profile extraction and review',
    'Hunter': 'Email finder and verification', 'Apollo': 'People and contact enrichment',
    'Firecrawl': 'Hosted website reading and rendering', 'Crawl4AI': 'Local browser crawler · no API key required',
    'Built-in reader': 'PRISM’s own page reader · free, nothing to set up',
}
NO_KEY_SERVICES = {'DuckDuckGo', 'Crawl4AI', 'Built-in reader'}


def service_status(settings, provider):
    """The status label, and the problem when a saved key cannot be read."""
    try:
        return settings.credential_status(provider), ''
    except ValueError as exc:
        return 'Not configured', str(exc)


def service_settings(settings, workspace, config, page, draft, setting, options, *, label, extra=()):
    """Choose one service from a list, the default first, then configure it or make it the default."""
    names, default, choice = [*options, *extra], draft.values[setting], 'service_choice:' + page
    draft.describe(setting, 'Default ' + label[0].lower() + label[1:])
    first = draft.saved[setting]
    ordered = [first, *(name for name in names if name != first)]
    focus = st.session_state.get('usage_limit_focus') or {}
    if focus.get('scope') == 'account' and focus.get('provider') in ordered and settings_section(focus) == page:
        # Open on the affected service once; the list stays free to change afterwards.
        if st.session_state.get('service_focus') != event_id(focus):
            st.session_state['service_focus'] = event_id(focus)
            st.session_state[choice] = focus['provider']
    statuses = {name: service_status(settings, name) for name in ordered}
    # Keys and models stay in the draft while another service is shown, so list every one of them.
    for name in draft.values['keys']:
        saved = statuses[name][0] == 'Configured'
        draft.describe('keys.' + name, f'{name} API key', lambda key, saved=saved: 'New key' if key else 'Saved key' if saved else 'Not set')
    for name in draft.values.get('models', {}):
        draft.describe('models.' + name, f'{name} model')

    def option(name):
        model = draft.saved.get('models', {}).get(name)
        return (f'{name} · {model}' if model else name) + (' (default)' if name == default else '')

    with st.container(horizontal=True, vertical_alignment='bottom', gap='small'):
        provider = st.selectbox(label, ordered, key=choice, format_func=option, width=400)
        status, problem = statuses[provider]
        missing = problem or status in {'Not configured', 'Not installed'}
        # A key typed on this page is saved together with the default.
        missing = bool(missing) and not str(st.session_state.get(f'{draft.prefix}credential_value:{provider}')
                                            or draft.values['keys'].get(provider, '')).strip()
        reason = (f'{provider} is already the default.' if provider == default
                  else f'{provider} adds academic discovery and cannot replace web search.' if provider in extra
                  else f'Add an API key for {provider} first.' if missing and provider not in NO_KEY_SERVICES
                  else f'{provider} is not installed here.' if missing
                  else f'Use {provider} by default in both workspaces, once you save.')
        st.button('Set as default', key='set_default:' + page, icon=':material/star:', help=reason,
                  disabled=provider == default or provider in extra or missing,
                  on_click=_set_default, args=(draft, setting, provider))
    draft.undo(st, setting)
    provider_card(settings, workspace, provider, config, draft, status, problem)


def _set_default(draft, setting, provider):
    # Not a widget of its own, so changing the draft is enough. An edit that came with this click is still in its widget.
    draft.state['values'][setting] = provider


def provider_card(settings, workspace, provider, config, draft, status, problem):
    is_model = provider in LANGUAGE_MODEL_KEY_PAGES
    with st.container(border=True, key='provider_card', gap='small'):
        with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
            with st.container(width='content', gap='xxsmall'):
                st.subheader(provider)
                st.caption(SERVICE_DESCRIPTIONS[provider])
            st.badge(status, color='gray' if status in {'Not configured', 'Not installed', 'Key optional'} else 'green')
        if problem:
            st.error(problem)
        needs_key = provider in draft.values['keys']
        if TEST_MODE:
            st.caption('Simulated provider. No API key is required.')
        fields = st.columns(2) if is_model and needs_key else [st.container(width=480)] * 2
        if is_model:
            name = 'models.' + provider
            start = draft.start(name, draft.values['models'][provider], f'{draft.prefix}model_name:{provider}')
            draft.values['models'][provider] = fields[0].text_input('Model name', start, key=f'{draft.prefix}model_name:{provider}',
                help='Enter the exact model name used by the provider.').strip()
            draft.undo(fields[0], name)
        if needs_key:
            # It is a text field hidden by style.css because browsers offer to create or save a password in any password field.
            name, configured = 'keys.' + provider, status == 'Configured'
            start = draft.start(name, draft.values['keys'][provider], f'{draft.prefix}credential_value:{provider}')
            draft.values['keys'][provider] = fields[1].text_input('API key', start, autocomplete='off',
                key=f'{draft.prefix}credential_value:{provider}',
                placeholder='Saved. Leave blank to keep it.' if configured else 'Paste the API key',
                help='The saved key stays on the server and is not shown here.').strip()
            if draft.values['keys'][provider]:
                fields[1].caption(':orange[Replaces the saved key when you save.]' if configured else ':orange[Added when you save.]')
        unsaved = any(name in draft.values and draft.values[name].get(provider) != draft.saved[name].get(provider)
                      for name in ('keys', 'models'))
        with st.container(horizontal=True, vertical_alignment='center', gap='small'):
            test = provider != 'Built-in reader' and st.button('Test connection', key='test:' + provider, disabled=unsaved,
                help='Save your changes first. The test uses the saved settings.' if unsaved else None)
            if key_page := LANGUAGE_MODEL_KEY_PAGES.get(provider):
                st.link_button('Get API key', key_page, type='tertiary',
                               icon=':material/open_in_new:', key='provider_api_key:' + provider,
                               help=f'Open the API key page for {provider} in a new tab.')
            elif website := PROVIDER_WEBSITES.get(provider):
                st.link_button('Official website', website, type='tertiary',
                               icon=':material/open_in_new:', key='provider_website:' + provider,
                               help=f'Open {provider}\'s official website in a new tab.')
        if test:
            client = None
            try:
                with st.spinner('Checking connection…'):
                    if TEST_MODE:
                        st.success('Simulation ready. No real provider request was made.')
                    else:
                        client = Providers(settings, workspace, config)
                        st.success(client.test(provider))
            except ValueError as exc:
                if client and client.usage_events:
                    dialog_opened()
                    st.session_state.open_usage_notification = {'workspace': workspace, 'events': client.usage_events}
                    st.rerun()
                else:
                    st.error(str(exc))


def focused_usage_setting(config, page, draft):
    """The limit that stopped a search, with a shortcut to change it."""
    event = st.session_state.get('usage_limit_focus')
    if not event or settings_section(event) != page:
        return
    with st.container(border=True):
        st.subheader(setting_label(event))
        st.caption('Affected feature: ' + event.get('feature', 'Research'))
        scope = event.get('scope')
        if scope == 'account':
            st.info('Review the affected service below. Service-side rate limits, account quotas and billing limits are managed by the provider.')
        elif scope == 'provider' or scope == 'shared' and event.get('setting_key') in SHARED_LABELS:
            custom = usage_tier_settings(config, 'Custom')
            current = (custom['provider_limits'][event['provider']][event['period']] if scope == 'provider'
                       else custom[event['setting_key']])
            key = 'focused_usage_value:' + event_id(event)
            value = st.number_input(setting_label(event), min_value=0, value=current, step=1, key=key, width=300)
            st.caption('This switches to Custom limits below. Nothing changes until you save.')
            st.button('Use this limit', key='use_focused_limit', disabled=value is None, on_click=_use_focused_limit,
                      args=(draft, custom, event, key))
        if st.button('Show all settings', key='clear_usage_focus'):
            st.session_state.pop('usage_limit_focus', None)
            st.rerun()


def _use_focused_limit(draft, custom, event, key):
    value = st.session_state[key]
    if value is None:
        return
    values = {**deepcopy(draft.state['values']), 'usage_tier': 'Custom', 'provider_limits': deepcopy(custom['provider_limits']),
              **{name: custom[name] for name in SHARED_REQUEST_LIMITS}}
    if event.get('scope') == 'provider':
        values['provider_limits'][event['provider']][event['period']] = value
    else:
        values[event['setting_key']] = value
    draft.restart(values)
    st.session_state.pop('usage_limit_focus', None)


USAGE_SERVICE_CATEGORIES = {
    'search': 'Web search', 'free_search': 'Web search', 'openalex': 'Academic discovery',
    'crawl': 'Crawlers', 'local_crawl': 'Crawlers', 'llm': 'Language models',
    'enrichment': 'Contact enrichment',
}


def usage_request_controls(settings, config, draft):
    store = settings.store
    active = config['usage_tier']
    st.caption(f'Active tier · {active}')
    previous = draft.values['usage_tier']
    tier = draft.field(st, 'selectbox', 'Usage tier', 'usage_tier', USAGE_TIERS, width=300,
                        help='Low halves standard allowances. Medium uses standard allowances. '
                             'High doubles them within deployment ceilings. Custom lets you set each allowance.')
    proposed = usage_tier_settings(config, tier) if tier != active else config
    if tier == 'Custom':
        # Start from the unsaved limits when there are any, such as after coming back to this page.
        fields = ('provider_limits', *SHARED_REQUEST_LIMITS)
        opened_with = {key: (draft.values if previous == 'Custom' else proposed)[key] for key in fields}
        proposed = {**proposed, **draft.start('custom_limits', opened_with, draft.prefix + 'provider_usage_limits')}
    budgets = provider_limits(proposed)
    shared = {key: proposed[key] for key in SHARED_REQUEST_LIMITS}
    today, month = store.usage(), store.usage(monthly=True)
    categories = {provider: USAGE_SERVICE_CATEGORIES[PROVIDER_GROUPS[provider]] for provider in budgets}
    category_order = tuple(dict.fromkeys(USAGE_SERVICE_CATEGORIES.values()))
    services = sorted(budgets, key=lambda provider: category_order.index(categories[provider]))
    configuration = {}
    for provider in services:
        try:
            status = settings.credential_status(provider)
        except ValueError:
            status = 'Credential unavailable'
        indicator = '✓' if status in {'Configured', 'No key required', 'Installed', 'Simulated'} else '○'
        configuration[provider] = f'{indicator} {status}'

    def used(rows, category, *, grouped=False):
        return sum(row['count'] for row in rows
                   if row['category'] == category or grouped and row['category'].startswith(category + ':'))

    def service_row(provider, budget):
        counter = PROVIDER_GROUPS[provider] + ':' + provider
        return {'Category': categories[provider], 'Service': provider, 'Configuration': configuration[provider],
                'Daily requests': budget['daily'], 'Monthly requests': budget['monthly'],
                'Used today': used(today, counter), 'Used this month': used(month, counter)}

    if tier == 'Custom':
        with st.expander('Custom request limits', expanded=True):
            st.caption('Zero disables the allowance. Edits apply to both workspaces from the next request.')
            rows = [service_row(provider, budgets[provider]) for provider in services]
            edited = st.data_editor(pd.DataFrame(rows), hide_index=True, height='content', key=draft.prefix + 'provider_usage_limits',
                disabled=['Category', 'Service', 'Configuration', 'Used today', 'Used this month'],
                column_config={'Daily requests': st.column_config.NumberColumn(min_value=0, step=1, required=True),
                               'Monthly requests': st.column_config.NumberColumn(min_value=0, step=1,
                                   help='DuckDuckGo and Crawl4AI can have a blank monthly limit.')},
                alt='Custom daily and monthly request limits by service category')
            for row in edited.to_dict('records'):
                daily, monthly = row['Daily requests'], row['Monthly requests']
                budgets[row['Service']] = {'daily': int(daily) if pd.notna(daily) else None,
                                           'monthly': int(monthly) if pd.notna(monthly) else None}
            left, right = st.columns(2)
            for index, (key, value) in enumerate(shared.items()):
                column = (left, right)[index % 2]
                shared[key] = column.number_input(SHARED_LABELS[key], min_value=0, value=value, step=1,
                                                  key=draft.prefix + 'custom_usage:' + key)
    limits = effective_limits({**proposed, **shared, 'provider_limits': budgets})
    st.subheader('Effective request limits')
    rows = []
    for provider in services:
        row = service_row(provider, limits['provider_limits'][provider])
        shared_daily, daily, monthly = request_allowances(limits, PROVIDER_GROUPS[provider], provider)
        ceilings = [value for value in (shared_daily, daily) if value is not None]
        row['Daily requests'] = str(min(ceilings)) if ceilings else 'Unlimited'
        row['Monthly requests'] = str(monthly) if monthly is not None else 'Unlimited'
        rows.append(row)
    st.dataframe(rows, hide_index=True, height='content', alt='Effective service limits and request counts across both workspaces')
    shared_rows = []
    for key in SHARED_REQUEST_LIMITS:
        category = key.removeprefix('daily_').removesuffix('_limit')
        shared_rows.append({'Shared allowance': SHARED_LABELS[key],
                            'Daily requests': str(limits[key]) if limits[key] is not None else 'Unlimited',
                            'Used today': used(today, category, grouped=True)})
    st.dataframe(shared_rows, hide_index=True, alt='Effective shared daily allowances across both workspaces')
    st.caption('Request counters reset on UTC day and month boundaries. Provider quotas, spending controls '
               'and per-run research limits still apply.')
    return {'provider_limits': limits['provider_limits'], **{key: limits[key] for key in SHARED_REQUEST_LIMITS}}


def unlimited_usage_dialog(values, save, draft):
    def dismiss():
        st.session_state.pop('open_unlimited_usage', None)

    @managed_dialog('Switch to Unlimited?', on_dismiss=dismiss)
    def show():
        st.write('Unlimited removes configurable PRISM request caps for both workspaces.')
        st.caption('Provider quotas, spending controls, deployment limits and per-run research limits still apply.')
        with st.container(horizontal=True, horizontal_alignment='right'):
            if st.button('Cancel', key='cancel_unlimited_usage'):
                close_dialog()
                return
            if st.button('Confirm Unlimited', key='apply_unlimited_usage', type='primary'):
                try:
                    stored = save(values)
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    dismiss()
                    dialog_closed()
                    draft.complete(stored)
                    st.rerun()

    show()


def research_depth_controls(config, draft):
    from prism.access import cloud_mode

    st.subheader('Per-run research limits')
    active = config['research_depth']
    previous = draft.values['research_depth']
    depth = draft.field(st, 'selectbox', 'Research depth', 'research_depth', RESEARCH_DEPTHS, width=300,
                         help='Choose Low for a first pass, Medium for routine research, High for a deeper search, '
                              'or Custom to adjust individual settings. This is the default; research windows can '
                              'choose another depth for a single run.')
    st.caption(f'Active research depth · {active}. Values below include this deployment’s limits.')
    preview = research_depth_preview(config, depth)
    preset = depth != 'Custom'
    if not preset:
        opened_with = {key: (draft.values if previous == 'Custom' else preview)[key] for key in RESEARCH_DEPTH_FIELDS}
        preview = {**preview, **draft.start('custom_depth', opened_with, f'{draft.prefix}research_depth:Custom:max_pages_per_source')}
    cloud = cloud_mode()
    fixed_source_depth = cloud or is_test_instance()
    changes = {}

    def number(column, field, label, minimum, maximum, help_text):
        if cloud:
            maximum = min(maximum, ONLINE_RESEARCH_LIMITS.get(field, maximum))
        changes[field] = column.number_input(label, min_value=minimum, max_value=input_maximum(field, maximum),
            value=int(preview[field]), disabled=preset, key=f'{draft.prefix}research_depth:{depth}:{field}', help=help_text)
        draft.describe(field, label)

    pages, adaptive_depth = st.columns([1, 2], gap='small', vertical_alignment='bottom')
    number(pages, 'max_pages_per_source', 'Pages per source', 1, 10,
           'Sets the standard page limit for searching each seed source. The starting page counts toward the limit.')
    changes['adaptive_source_depth'] = adaptive_depth.checkbox('Adapt source depth automatically',
        value=preview['adaptive_source_depth'], disabled=preset or fixed_source_depth,
        key=f'{draft.prefix}research_depth:{depth}:adaptive_source_depth',
        help='Adjusts how far PRISM follows a seed source based on the roster and documents it finds.')
    if fixed_source_depth:
        st.caption('This deployment uses a fixed page limit for seed sources.')
    else:
        st.caption('Adaptive depth uses one page for complete rosters and can raise the standard limit to five for '
                   'cohort or team PDFs. Choose Custom to adjust it.')

    with st.expander('Website, profile and contact research limits', expanded=True):
        website_queries, website_pages, organisations = st.columns(3, gap='small', vertical_alignment='bottom')
        number(website_queries, 'max_website_queries', 'Website queries per organisation', 1, 3,
               'Limits the web search queries used to find an organisation’s official website when it is missing.')
        number(website_pages, 'max_website_pages', 'Website pages per organisation', 1, 6,
               'Limits the pages PRISM checks in one research pass to verify an organisation’s official website.')
        number(organisations, 'max_organizations_per_source', 'Organisations per discovery page', 1, 100,
               'Limits how many organisations from one web discovery page get a lookup for a missing official website.')
        contact_queries, contact_pages, _ = st.columns(3, gap='small', vertical_alignment='bottom')
        number(contact_queries, 'max_contact_queries', 'Contact queries per candidate', 1, 8,
               'Limits public web search queries for one candidate’s email address or contact page.')
        number(contact_pages, 'max_contact_pages', 'Contact search pages per candidate', 1, 12,
               'Limits how many pages PRISM checks from the search results for each candidate’s contact details.')
        profile_pages, profile_queries, _ = st.columns(3, gap='small', vertical_alignment='bottom')
        number(profile_pages, 'enrichment_max_pages', 'Profile pages per candidate', 1, 12,
               'Limits the pages shared by profile, eligibility and category research for one candidate or startup.')
        number(profile_queries, 'enrichment_max_queries', 'Profile search queries per candidate', 0, 4,
               'Limits the targeted searches shared by profile, eligibility and category research. Set to zero to skip them.')

    with st.expander('Roster and candidate discovery limits', expanded=True):
        batch_size, retry, timeout = st.columns([1, 1.3, 1], gap='small', vertical_alignment='bottom')
        number(batch_size, 'source_batch_size', 'Default source profiles per batch', 1, 100,
               'Sets the default number of roster entries processed in a batch. Remaining entries can be processed in a later batch.')
        changes['browser_retry'] = retry.checkbox('Retry unreadable source pages in a browser',
            value=preview['browser_retry'], disabled=preset, key=f'{draft.prefix}research_depth:{depth}:browser_retry',
            help='Lets PRISM retry a source page in a browser when the first read produces too little usable content.')
        number(timeout, 'browser_timeout_seconds', 'Browser timeout in seconds', 5, 60,
               'Sets how long PRISM waits for each browser retry before moving on.')
        pages, queries, results, authors = st.columns(4, gap='small', vertical_alignment='bottom')
        number(pages, 'max_discovery_pages', 'Web pages per discovery task', 1, 20,
               'Limits how many distinct search-result pages PRISM opens per web or conference-speaker discovery task.')
        number(queries, 'max_discovery_queries', 'Queries per discovery task', 1, 2,
               'Limits the number of search queries used to find candidates in each web or conference-speaker discovery task.')
        number(results, 'max_discovery_results', 'Results per discovery task', 1, 100,
               'Limits how many candidates PRISM keeps from each discovery task.')
        number(authors, 'max_openalex_authors', 'OpenAlex authors per search', 1, 30,
               'Limits how many author records PRISM checks per OpenAlex academic discovery task. The discovery result limit also applies.')
        st.caption('OpenAlex has its own daily and monthly allowance above; it does not consume Brave/Tavily search allowance.')

    with st.expander('Founder discovery limits', expanded=True):
        st.caption('Automatic founder research during web discovery. Seed source scans collect published details and leave follow-up to Profile enrichment.')
        startups, pages, searches = st.columns(3, gap='small', vertical_alignment='bottom')
        number(startups, 'max_founder_startups_per_source', 'Startups to research per discovery page', 1, 100,
               'Limits how many startups from each source get a separate founder lookup when a founder has yet to be identified.')
        number(pages, 'max_founder_pages_per_startup', 'Founder pages per startup', 1, 8,
               'Limits how many pages PRISM evaluates for founder evidence per startup in one research pass.')
        number(searches, 'max_founder_searches_per_startup', 'Founder search queries per startup', 0, 4,
               'Limits extra web queries used to identify founders for one startup. Set to zero to skip those queries.')
    draft.describe('adaptive_source_depth', 'Adapt source depth automatically')
    draft.describe('browser_retry', 'Retry unreadable source pages in a browser')
    return changes


# The shared settings on each page. API keys are stored separately.
RESEARCH_FIELDS = {
    'Search provider': ('search_provider', 'search_fallback'),
    'Crawlers': ('crawler_provider', 'crawler_fallback', 'crawler_timeout_seconds'),
    'Language models': ('llm_provider', 'models'),
    'Contact enrichment': ('enrichment_provider', 'sgdi_enabled', 'paid_enrichment', 'hunter_enabled', 'apollo_enabled',
                           'website_discovery', 'pdf_search'),
    'Usage & limits': ('usage_tier', 'provider_limits', *SHARED_REQUEST_LIMITS, 'research_depth', *RESEARCH_DEPTH_FIELDS),
}
KEYED_SERVICES = {'Search provider': ('Brave', 'Tavily', 'OpenAlex'), 'Crawlers': ('Firecrawl',),
                  'Language models': tuple(LANGUAGE_MODEL_KEY_PAGES), 'Contact enrichment': ('Hunter', 'Apollo')}


def research_values(config, page):
    values = {name: deepcopy(config[name]) for name in RESEARCH_FIELDS[page]}
    return values if page == 'Usage & limits' else {**values, 'keys': {name: '' for name in KEYED_SERVICES[page] if not TEST_MODE}}


def usage_changes(draft, before, after):
    """Limits are changes of their own only under Custom. Otherwise they follow from the chosen tier or depth."""
    limit = lambda value: 'Unlimited' if value is None else f'{value:,}'
    requests = [(f'{provider} {period} requests', limit(before['provider_limits'][provider][period]), limit(limits[period]))
                for provider, limits in after['provider_limits'].items() for period in ('daily', 'monthly')]
    requests += [(SHARED_LABELS[key], limit(before[key]), limit(after[key])) for key in SHARED_REQUEST_LIMITS]
    rows, also = draft.rows(before, after, ['usage_tier', 'research_depth']), []
    (rows if after['usage_tier'] == 'Custom' else also).extend(row for row in requests if row[1] != row[2])
    (rows if after['research_depth'] == 'Custom' else also).extend(draft.rows(before, after, RESEARCH_DEPTH_FIELDS))
    return rows, also


def settings_page(store, settings, workspace):
    page = st.session_state.get('settings_page', 'Usage & limits')
    page_header(page)
    st.caption(SERVICE_PURPOSES[page])
    config = settings.load()
    values = research_values(config, page)
    draft = Draft('prism:settings:research:' + page, values, secrets=['keys.' + name for name in values.get('keys', {})])
    focused_usage_setting(config, page, draft)
    compare = None
    if page == 'Search provider':
        service_settings(settings, workspace, config, page, draft, 'search_provider', ['Brave', 'Tavily', 'DuckDuckGo'],
                         label='Search provider', extra=('OpenAlex',))
        draft.field(st, 'checkbox', 'Use search provider fallbacks', 'search_fallback')
        st.caption('If Brave is the default, PRISM then tries Tavily and DuckDuckGo. If Tavily is the default, it then tries DuckDuckGo. DuckDuckGo has no fallback. Provider and shared request limits still apply.')
    elif page == 'Crawlers':
        service_settings(settings, workspace, config, page, draft, 'crawler_provider', ['Firecrawl', 'Crawl4AI', 'Built-in reader'],
                         label='Crawler')
        draft.field(st, 'checkbox', 'Use free page-reading fallbacks', 'crawler_fallback')
        st.caption('The free fallbacks are the built-in reader and local Crawl4AI. Firecrawl is used only when it is the default. Successful free fallbacks do not trigger notifications.')
        st.caption('Reads one page at a time, follows relevant links and pagination within the shared limits. Applies to both workspaces.')
        draft.field(st, 'number_input', 'Crawler timeout in seconds', 'crawler_timeout_seconds', min_value=5, max_value=60)
    elif page == 'Language models':
        service_settings(settings, workspace, config, page, draft, 'llm_provider', list(LANGUAGE_MODEL_KEY_PAGES), label='Language model')
    elif page == 'Contact enrichment':
        service_settings(settings, workspace, config, page, draft, 'enrichment_provider', ['Hunter', 'Apollo'], label='Contact provider')
        st.caption('Email discovery: Government Directory → Public sources → Search. Verification: free SMTP first. Selected Hunter/Apollo fallbacks run only if free methods are inconclusive, starting with the default.')
        for label, name in (('Use Singapore Government Directory for policymakers', 'sgdi_enabled'),
                            ('Allow paid contact-provider fallback within budget', 'paid_enrichment'),
                            ('Use Hunter as a fallback', 'hunter_enabled'), ('Use Apollo as a fallback', 'apollo_enabled'),
                            ('Find missing official organisation websites', 'website_discovery'),
                            ('Include targeted public-PDF searches', 'pdf_search')):
            draft.field(st, 'checkbox', label, name)
    else:
        draft.values.update(usage_request_controls(settings, config, draft))
        draft.values.update(research_depth_controls(config, draft))
        compare = lambda before, after: usage_changes(draft, before, after)
        usage = store.usage()
        if usage:
            visible_usage, columns = filter_bar(usage, scope='usage', label='usage records',
                                       columns={'Workspace': 'workspace', 'Category': 'category', 'Requests': 'count'},
                                       search_fields=('workspace', 'category', 'count'),
                                       facets=[('Workspace', 'workspace'), ('Category', 'category')])
            readonly_table(visible_usage, columns, key='usage_table', label='Provider usage')
        else:
            st.caption('No provider requests recorded today.')

    def store_values(values):
        """Save the page and return it as stored, because deployment limits can lower a value."""
        values = deepcopy(values)
        keys = values.pop('keys', {})
        if not all(str(name).strip() for name in values.get('models', {}).values()):
            raise ValueError('Enter a model name.')
        tokens = {provider: store.pref_snapshot('secret:' + provider)[1] for provider, key in keys.items() if key}
        settings.save({**config, **values})
        for provider, token in tokens.items():
            settings.set_key(provider, keys[provider], expected=token)
        stored = research_values(settings.load(), page)
        return {**stored, 'keys': keys} if 'keys' in stored else stored

    def save(values):
        if page == 'Usage & limits' and values['usage_tier'] == 'Unlimited' != config['usage_tier']:
            clear_dialog_requests()
            dialog_opened()
            st.session_state['open_unlimited_usage'] = (values, store_values, draft)
            return None
        return store_values(values)

    draft.finish(page, save, compare=compare, typed='keys' in values, status='All changes saved. Shared by both workspaces.',
                 effect='Applies to both workspaces from the next request.')


def stop_search(manager, workspace, job_id, actor):
    job = manager.store.get(jobs, workspace, job_id)
    if not job or job['actor'] != actor:
        return
    job = manager.cancel(workspace, job_id)
    if job.get('source_url'):
        refresh_tables()
        if st.session_state.get('open_add_source') != workspace:
            flash('Source search stopped. Review any saved results in Add source → Resume review.')
        st.rerun()
    dismiss_results()
    st.session_state.seen_jobs = list(set(st.session_state.get('seen_jobs', [])) | {job_id})
    dialog_opened()
    st.session_state.open_results = (workspace, job['kind'], job_id)
    refresh_tables()
    st.rerun()


def job_status(store, manager, workspace, actor, *, allowed_tabs=None):
    # Register a timer only while this workspace has research in progress.
    # Completion/stop reruns the app, replacing the timed fragment with an
    # untimed one. Normal navigation can still discover new completion notices.
    interval = 1 if store.has_active_jobs(workspace, actor) else None
    render = st.fragment(run_every=interval)(_render_job_status)
    render(store, manager, workspace, actor, allowed_tabs)


def _render_job_status(store, manager, workspace, actor, allowed_tabs=None):
    runs = store.list(jobs, workspace, actor=actor)
    if allowed_tabs is not None:
        from prism import user_access
        # Timed fragments may outlive the shell that first selected these tabs.
        from prism.access import current
        allowed_tabs = set(allowed_tabs) & set(user_access.tabs_for(user_access.snapshot(store.engine), current(), workspace))
        runs = [run for run in runs if user_access.job_tab(run) in allowed_tabs]
    seen_limits = set(st.session_state.get('seen_usage_notifications', []))
    unseen = [(run, event) for run in runs if not run.get('source_url') for event in limit_events(run)
              if run['id'] + ':' + event_id(event) not in seen_limits]
    modal_open = dialog_is_open()
    if unseen and not modal_open:
        run = unseen[-1][0]
        events = [event for item, event in unseen if item['id'] == run['id']]
        st.session_state.seen_usage_notifications = list(seen_limits | {run['id'] + ':' + event_id(e) for e in events})
        dialog_opened()
        st.session_state.open_usage_notification = {'workspace': workspace, 'job_id': run['id'], 'events': events}
        st.rerun()
    active = [r for r in runs if r['status'] in {'running', 'queued'}]
    if active:
        job = active[-1]
        if (job['status'] == 'running' and os.getenv('PRISM_RESEARCH_JOB')
                and job.get('worker_heartbeat', job['updated_at']) <
                    (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()):
            from prism.worker import recover_interrupted
            if recover_interrupted(store):
                st.rerun()
        with st.container(horizontal=True, vertical_alignment='center'):
            st.progress(min(1.0, job['completed'] / max(1, job['total'])), text=job['message'])
            if os.getenv('PRISM_RESEARCH_JOB') and manager.can_start_worker(job) and st.button('Start worker', key='start_worker:' + job['id'],
                    help='Start processing this saved research request.'):
                manager.start_worker(workspace, job['id'])
                st.rerun()
            if st.button('Stop search', icon=':material/stop_circle:', key='stop_search:' + job['id'],
                         help='Stop searching and review results saved so far. Any request already in progress is ignored when it returns.'):
                stop_search(manager, workspace, job['id'], actor)
        if duration := search_duration(job):
            st.caption(f'Elapsed time: {duration}')
    seen = set(st.session_state.get('seen_jobs', []))
    completed = [r for r in runs if r['status'] in COMPLETED_JOB_STATES and r['id'] not in seen]
    source_completed = [r for r in completed if r.get('source_url')]
    if source_completed and (not modal_open or st.session_state.get('open_add_source') == workspace):
        st.session_state.seen_jobs = list(seen | {r['id'] for r in source_completed})
        if not modal_open and active_reviews(store, workspace, actor):
            st.toast('Source review updated. Open Add source → Resume review.')
        refresh_tables()
        st.rerun()
    completed = [r for r in completed if not r.get('source_url')]
    if completed and not modal_open:
        last = completed[-1]
        st.session_state.seen_jobs = list(seen | {r['id'] for r in completed})
        dismiss_results()
        dialog_opened()
        st.session_state.open_results = (workspace, last['kind'], last['id'])
        refresh_tables()
        st.rerun()
