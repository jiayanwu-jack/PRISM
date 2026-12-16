"""Shared navigation and audience state for the integrated application."""
from __future__ import annotations

import base64
from importlib.util import find_spec
import json
from pathlib import Path

import streamlit as st
from sqlalchemy import select

from sourcing import ui as sourcing_ui
from sourcing.config import DATABASE_URL, DATA_DIR, WORKSPACES
from sourcing.jobs import JobManager
from sourcing.settings import Settings
from sourcing.store import Store, sources, candidates, pending, outreach
from sourcing.styling import apply
from sourcing.source_names import refresh_source_names
from sourcing.seed_repairs import repair_birmingham_seed
from sourcing.eligibility_migration import migrate_eligibility
from sourcing.outreach_sync import refresh_tracking
from outreach.state import initialise_state, default_sender, sync_sender_default
from outreach.config import INVITED_FILTER_HELP, outreach_filter_statuses
from outreach.database import get_contacts, contacts
from outreach.audience_ui import render_contacts_tab, render_send_tab
from outreach.template_ui import render_templates_page
from outreach.geography import contact_country_coverage, build_country_choropleth, selected_country_codes, contacts_in_country
from prism.access import actor as current_actor, is_admin
from prism import page_switch, records_ui, settings_form, user_access
from prism.testing import is_test_instance

EMAIL_VIEW, SENDING = 'prism:email_settings_view', 'Sender & response links'
NAME = 'Platform for Recruitment, Intelligence, Scouting & Matching'
USER_GUIDE_URL = 'https://lkygbpc-project.vercel.app/tasks/prism-user-guide.html#getting-started'


def user_guide_url(store=None):
    """The user guide on the project website an administrator set in IT support."""
    from prism import feedback
    try:
        return feedback.user_guide_url(store if store is not None else services()[0])
    except Exception:
        return USER_GUIDE_URL
PAGES = {'Overview': 'dashboard', 'Sources': 'library_books', 'Candidates pool': 'person_search',
         'Outreach contacts': 'groups', 'Send emails': 'outgoing_mail', 'Track replies': 'forum',
         'Settings': 'settings'}
PAGE_LABELS = {'Send emails': 'Prepare invitations'}
HOME_COUNTS = {'Candidates pool': candidates, 'Outreach contacts': outreach}
MODULE_PAGES = {'Matching': 'prism.matching_ui', 'Deck evaluation': 'prism.deck_evaluation_ui'}


@st.cache_data
def brand_icon(name='prism-icon.svg'):
    """The PRISM mark as an image tag; the heading beside it carries the name."""
    svg = (Path(__file__).resolve().parents[1] / 'assets' / name).read_bytes()
    return f'<img class="prism-mark" alt="" src="data:image/svg+xml;base64,{base64.b64encode(svg).decode()}">'


def available_modules(policy, principal):
    """The modules this person may open. Recruitment-only releases ship without them."""
    return tuple(name for name in user_access.modules_for(policy, principal) if find_spec(MODULE_PAGES[name]))


@st.cache_resource
def services():
    from prism.access import cloud_mode
    if not cloud_mode():
        from sqlalchemy.engine import make_url
        from prism.maintenance import retire_local_tables
        url = make_url(DATABASE_URL)
        if url.get_backend_name() == 'sqlite' and url.database not in (None, ':memory:'):
            retire_local_tables(url.database)
    store = Store(DATABASE_URL, immediate_outreach=True)
    settings = Settings(store, data_dir=Path(DATA_DIR))
    if is_test_instance():
        from prism.testing import initialise_test_store
        initialise_test_store(store)
    from prism.schema import schema_lock
    with schema_lock(store.engine):
        # Expensive historical repair is needed only once per migration version;
        # current writes already normalise source names and source countries.
        marker = 'prism:legacy_source_repairs:v1'
        if not store.pref(marker):
            repair_birmingham_seed(store)
            refresh_source_names(store)
            store.sync_university_countries()
            store.save_pref(marker, True)
        from prism.maintenance import remove_crunchbase_data, retire_confirmed_status
        remove_crunchbase_data(store.engine)
        retire_confirmed_status(store)
        store.sync_outreach_statuses()
        store.initialise_immediate_outreach()
        migrate_eligibility(store)
        from sourcing.competition_migration import migrate_competition
        migrate_competition(store)
        from sourcing.sector_migration import migrate_sector_labels
        migrate_sector_labels(store)
    engine = store.engine
    from prism.outlook_tracking import resume as resume_outlook_tracking
    resume_outlook_tracking(engine)
    user_access.install_browser_guard(engine)
    return store, settings, JobManager(store, settings), engine


def navigate(page):
    if page == 'Activity':
        st.session_state['prism:settings_section'] = records_ui.SECTION
        page = 'Settings'
    if page == 'Feedback':
        previous = st.session_state.get('screen', 'Home')
        st.session_state['prism:feedback_context'] = {
            'page': previous, 'workspace': '' if previous in {'Home', 'Matching', 'Deck evaluation'} else st.session_state.get('workspace','')}
    sourcing_ui.set_destination(page)
    st.session_state[f'prism:last_page:{st.session_state.workspace}'] = page


def switch_workspace():
    workspace = st.session_state['prism:workspace_picker']
    sourcing_ui.set_destination(st.session_state.get('prism:last_page:' + workspace, 'Overview'), workspace)
    st.session_state.active_workspace = 'Founder' if workspace == 'founders' else 'Judge'
    st.session_state.pop('outlook_dialog_request', None)


def enter_workspace(workspace):
    st.session_state['prism:workspace_picker'] = workspace
    switch_workspace()


def return_home():
    sourcing_ui.set_destination('Home')
    st.session_state.pop('outlook_dialog_request', None)


def open_matching():
    sourcing_ui.set_destination('Matching')


def open_deck_evaluation():
    sourcing_ui.set_destination('Deck evaluation')


def _home_icon(icon):
    st.html(f'<span class="prism-home-icon" aria-hidden="true">'
            f'<span class="sourcing-material-icon">{icon}</span></span>', width='content')


def _home_workspace(workspace, tabs, totals):
    founders = workspace == 'founders'
    with st.container(border=True, height='stretch', gap='xsmall', key='home_card_' + workspace):
        _home_icon('rocket_launch' if founders else 'gavel')
        st.subheader(WORKSPACES[workspace], anchor=False)
        st.write('Find promising startup founders and invite them to compete.' if founders
                 else 'Find experts and invite them to judge the competition.')
        counts = [
            f'<div><dt>{label}</dt><dd>{totals[table].get(workspace, 0):,}</dd></div>'
            for tab, table, label in (
                ('Candidates pool', candidates, 'Candidates'),
                ('Outreach contacts', outreach, 'Outreach contacts'),
            ) if tab in tabs
        ]
        if counts:
            st.html(f'<dl class="prism-home-counts">{"".join(counts)}</dl>')
        st.space('stretch')
        st.button('Enter founder workspace' if founders else 'Enter judge workspace',
                  icon=':material/arrow_forward:', type='tertiary', key='home_' + workspace,
                  on_click=enter_workspace, args=(workspace,), wrap=True)


def homepage(store, workspace_tabs, modules=()):
    test_instance = is_test_instance()
    with st.container(key='home', gap='medium'):
        with st.container(key='home_header', horizontal=True,
                          horizontal_alignment='distribute', vertical_alignment='center'):
            st.html(f'<div class="prism-home-brand">{brand_icon()}'
                    f'<div><h1>{"PRISM TEST" if test_instance else "PRISM"}</h1>'
                    f'<span class="prism-home-full-name">{NAME}</span></div></div>', width='content')
            with st.container(key='home_actions', horizontal=True, width='content', gap='xsmall'):
                st.link_button('User guide', user_guide_url(store), icon=':material/help_outline:',
                               help='Open the PRISM user guide on the project website.')
                st.button('Feedback', type='tertiary', icon=':material/feedback:', key='home_feedback',
                          on_click=navigate, args=('Feedback',))
                st.button('Shared settings', icon=':material/settings:', key='home_settings',
                          on_click=navigate, args=('Settings',))
        if test_instance:
            st.info('Isolated test data · Maximum 3 candidates per source · Real research uses test request caps · Email sending is simulated.',
                    title='PRISM Test', icon=':material/science:')
        if workspace_tabs:
            with st.container(gap='small'):
                st.header('Recruitment workspaces', anchor=False)
                shown = {tab for tabs in workspace_tabs.values() for tab in tabs}
                totals = {table: store.counts(table) for tab, table in HOME_COUNTS.items() if tab in shown}
                columns = st.columns(len(workspace_tabs), gap=16)
                for column, (workspace, tabs) in zip(columns, workspace_tabs.items()):
                    with column:
                        _home_workspace(workspace, tabs, totals)
        if modules:
            with st.container(gap='small'):
                st.header('Judging & evaluation', anchor=False)
                columns = iter(st.columns(len(modules), gap=16))
                if 'Matching' in modules:
                    with next(columns).container(border=True, height='stretch', gap='xsmall', key='home_card_matching'):
                        _home_icon('hub')
                        st.subheader('Matching', anchor=False)
                        st.write('Build startup judging panels using declared focus areas.')
                        st.space('stretch')
                        st.button('Enter matching workspace', icon=':material/arrow_forward:', type='tertiary',
                                  key='home_matching', on_click=open_matching, wrap=True)
                if 'Deck evaluation' in modules:
                    with next(columns).container(border=True, height='stretch', gap='xsmall', key='home_card_deck'):
                        _home_icon('description')
                        st.subheader('Deck evaluation', anchor=False)
                        st.write('Use AI to score pitch decks on six readiness dimensions.')
                        st.space('stretch')
                        st.button('Enter deck evaluation', icon=':material/arrow_forward:', type='tertiary',
                                  key='home_deck', on_click=open_deck_evaluation, wrap=True)


def sidebar(usage_tier, workspace_tabs, *, module=None, view=None, status=None):
    """Recruitment pages, or the views of a ``module`` such as Matching that has its own menu."""
    with st.sidebar:
        with st.container(key='sidebar_layout'):
            with st.container(key='sidebar_back'):
                st.button('Back to home', icon=':material/arrow_back:', width='stretch',
                          key='prism:home', on_click=settings_form.leave, args=(return_home,))
            st.html(f'<h2 class="prism-sidebar-brand">{brand_icon("prism-icon-small.svg")}PRISM</h2>')
            if module is None and workspace_tabs:
                st.segmented_control('Workspace', list(workspace_tabs),
                                     format_func=lambda workspace: 'Startups' if workspace == 'founders' else 'Judges',
                                     required=True, width='stretch', wrap=False,
                                     key='prism:workspace_picker', on_change=settings_form.picked,
                                     args=('prism:workspace_picker', switch_workspace))
                settings_form.remember('prism:workspace_picker')
            with st.container(key='sidebar_navigation', gap='xxsmall'):
                if module is not None:
                    for page, icon in module.VIEWS.items():
                        st.button(module.nav_label(page, status or {}), icon=f':material/{icon}:', width='stretch', key=module.KEY + 'nav:' + page,
                                  type='primary' if page == view else 'tertiary', on_click=settings_form.leave, args=(module.select_view, page))
                else:
                    for page, icon in PAGES.items():
                        if page != 'Settings' and page not in workspace_tabs.get(st.session_state.workspace, ()):
                            continue
                        st.button(PAGE_LABELS.get(page, page), icon=f':material/{icon}:', width='stretch', key='prism:nav:' + page,
                                   type='primary' if st.session_state.screen == page else 'tertiary',
                                   on_click=settings_form.leave, args=(navigate, page))
                        if page == 'Settings' and usage_tier == 'Unlimited':
                            st.caption(':red[Usage: unlimited]')
            with st.container(key='sidebar_footer'):
                st.link_button('User guide', user_guide_url(), icon=':material/help_outline:', width='stretch',
                               help='Open instructions for sources, profiles, invitations and templates.')
                st.button('Feedback', icon=':material/feedback:', key='prism:nav:Feedback',
                          width='stretch', type='tertiary', on_click=settings_form.leave, args=(navigate, 'Feedback'))


def page_identity(workspace, page):
    with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center', key='prism_identity'):
        st.caption(f'PRISM / {workspace} / {page}')


def _open_pool_task(workspace, task):
    navigate('Candidates pool')
    sourcing_ui.request_dialog(task, workspace, rerun_dialogs=False)


def _open_outreach_attention(workspace):
    from prism.reply_tracker_ui import show_attention
    navigate('Track replies')
    show_attention(workspace)


def overview(store, engine, workspace, audience, tabs):
    can_review_pool = 'Candidates pool' in tabs
    can_review_outreach = 'Outreach contacts' in tabs
    can_track_replies = 'Track replies' in tabs
    listed_contacts = None
    summaries = []
    if not (can_review_pool or can_review_outreach) and 'Sources' in tabs:
        summaries.append(('Sources', store.count(sources, workspace)))
    if can_review_pool:
        summaries.append(('Candidates', store.count(candidates, workspace)))
    if can_review_outreach:
        from sourcing.outreach_sync import QUEUES
        listed_contacts = get_contacts(engine, audience, source_queue=QUEUES[workspace],
                                      fields=('contact_id', 'name', 'organization', 'country', 'status'))
        summaries.append(('In outreach', len(listed_contacts)))
        for status in ('Invited', 'Accepted'):
            summaries.append((status, int(listed_contacts.status.isin(outreach_filter_statuses(status)).sum())))
    show_attention = can_review_pool or can_track_replies
    if show_attention:
        summary, attention = st.columns(2, gap='small', border=True)
    else:
        summary = st.container(border=True)

    with summary, st.container(gap='small', key='prism_overview_summary'):
        st.title('Recruitment overview')
        if summaries:
            with st.container(horizontal=True, horizontal_alignment='distribute', gap='xsmall'):
                for label, count in summaries:
                    st.metric(label, f'{count:,}', width='content', help=INVITED_FILTER_HELP if label == 'Invited' else None)

    if show_attention:
        pending_count = store.count(pending, workspace, kind='candidate') if can_review_pool else 0
        with attention, st.container(gap='small', key='prism_overview_attention'):
            st.title('Needs your attention')
            if pending_count and can_track_replies:
                review_card, outreach_card = st.columns([47, 53], gap='xsmall', vertical_alignment='center')
            else:
                review_card = outreach_card = st.container()
            if pending_count:
                with review_card, st.container(horizontal=True, vertical_alignment='center', gap='xsmall',
                                               key='prism_overview_research_review'):
                    st.metric('Research results to review', f'{pending_count:,}', width='content',
                              help='Check supporting evidence before adding candidates.')
                    st.button('Review', type='primary', width='content', wrap=True,
                              on_click=_open_pool_task, args=(workspace, 'open_pending_approval'))
            if can_track_replies:
                from prism.reply_tracker_ui import attention_count
                count = attention_count(engine, workspace, audience)
                with outreach_card, st.container(horizontal=True, vertical_alignment='center', gap='xsmall',
                                                 key='prism_overview_outreach_review'):
                    st.metric('Outreach needs review', f'{count:,}', width='content',
                              help='All items in Track replies → Needs attention.')
                    st.button('Track replies', type='primary', width='content', wrap=True,
                              on_click=_open_outreach_attention, args=(workspace,))
            if not (pending_count or can_track_replies):
                st.caption('Nothing needs review.')

    if listed_contacts is not None:
        _overview_coverage(listed_contacts, workspace)


def _overview_coverage(listed_contacts, workspace):
    with st.container(key='coverage_section', border=True):
        st.subheader('Explore geographical coverage', icon=':material/public:', anchor=False)
        coverage_key = 'prism:coverage:' + workspace
        scopes = ('Outreach list', 'Invited', 'Accepted')
        if st.session_state.get(coverage_key) not in scopes:
            st.session_state[coverage_key] = 'Outreach list'
        with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
            scope = st.segmented_control('Coverage', scopes,
                key=coverage_key, required=True, persist_state='session', help=INVITED_FILTER_HELP)
            frame = listed_contacts if scope == 'Outreach list' else listed_contacts[
                listed_contacts.status.isin(outreach_filter_statuses(scope))]
            coverage = contact_country_coverage(frame)
            candidate_count = coverage.total_contacts if scope == 'Invited' else coverage.mapped_count
            country_count = coverage.country_count
            candidates_label = 'candidate' if candidate_count == 1 else 'candidates'
            regions_label = 'country/region' if country_count == 1 else 'countries/regions'
            with st.container(border=True, width='content', key='prism_coverage_scorecard'):
                st.markdown(f'**{candidate_count:,}** {candidates_label} from **{country_count:,}** {regions_label}')
        without_country = coverage.missing_count + coverage.unmapped_count
        if without_country:
            label = 'candidate has' if without_country == 1 else 'candidates have'
            st.caption(f'{without_country:,} {label} a missing or unrecognised country/region.')
        if coverage.counts.empty:
            st.caption('No mapped contacts match this selection.')
        else:
            countries = coverage.counts.set_index('iso3')['country'].to_dict()
            country_key = f'prism:coverage_country:{workspace}:{scope}'
            map_key = f'prism:coverage_map:{workspace}:{scope}'

            def inspect_map_country():
                code = next(iter(selected_country_codes(st.session_state[map_key].selection.points)), '')
                if not code or code in countries:
                    st.session_state[country_key] = code

            map_column, detail_column = st.columns([3, 2])
            with map_column:
                figure = build_country_choropleth(coverage.counts, WORKSPACES[workspace])
                if st.context.theme.type == 'dark':
                    for trace in figure.data:
                        if trace.type == 'choropleth' and trace.showscale is not False:
                            trace.colorscale = [[0, '#243959'], [.45, '#3875D5'], [1, '#8EB6FF']]
                st.plotly_chart(figure, key=map_key, on_select=inspect_map_country, selection_mode='points',
                                config={'displaylogo': False, 'scrollZoom': False})
            with detail_column:
                code = st.selectbox('Inspect a country/region', ['', *countries], key=country_key,
                                    format_func=lambda code: countries.get(code, 'All countries/regions'),
                                    persist_state='session')
                if code:
                    selected = contacts_in_country(frame, code)
                    st.caption(f'{len(selected):,} {"candidate" if len(selected) == 1 else "candidates"}')
                    st.dataframe(selected[['name', 'organization', 'status']], hide_index=True,
                                 column_config={'name': st.column_config.TextColumn('Name', pinned=True),
                                                'organization': 'Organisation', 'status': 'Status'})
                else:
                    st.dataframe(coverage.counts[['country', 'contact_count']], hide_index=True,
                                 column_config={'country': 'Country/region', 'contact_count': 'Candidates'})


def contact_page(store, settings, engine, workspace, audience, actor):
    actions = sourcing_ui.page_header('Outreach contacts', 'Profile edits update Candidates pool and Outreach immediately.')
    export_slot = actions.container(width='content', gap='xsmall')
    def remove_selected(contact_ids):
        with engine.connect() as conn:
            selected = conn.execute(select(contacts.c.source_metadata).where(
                contacts.c.contact_type == audience, contacts.c.contact_id.in_(contact_ids))).scalars().all()
        ids = {json.loads(value or '{}').get('prism_candidate_id') or json.loads(value or '{}').get('candidate_id') for value in selected}
        sourcing_ui.prepare_remove_from_outreach(store, workspace, [id for id in ids if id],
                                                selected_count=len(set(contact_ids)))
    def edit_selected(contact_ids):
        with engine.connect() as conn:
            selected = conn.execute(select(contacts.c.source_metadata).where(
                contacts.c.contact_type == audience, contacts.c.contact_id.in_(contact_ids))).scalars().all()
        ids = list(dict.fromkeys(json.loads(value or '{}').get('prism_candidate_id') or
            json.loads(value or '{}').get('candidate_id') for value in selected))
        ids = [id for id in ids if id and store.get(candidates, workspace, id)]
        if ids:
            sourcing_ui.request_dialog('open_edit_candidate', (workspace, ids))
        else:
            st.session_state['flash'] = 'No linked pool records were found for the selection.'
    added_at_by_candidate = {id: added_at for id, added_at in store.added_dates(outreach, workspace).items() if added_at}
    render_contacts_tab(engine, audience, on_remove=remove_selected, on_edit=edit_selected,
                        added_at_by_candidate=added_at_by_candidate, export_slot=export_slot)




def settings_page(store, settings, engine, workspace, actor, policy, workspace_tabs):
    from prism.access import auth_required, cloud_mode, current
    from prism.api_keys import api_url
    from prism.research_voice import settings as voice_settings
    from prism.session import settings_control
    admin = is_admin()
    limited = not admin and not user_access.has_outreach_access(policy, current())
    api_enabled = bool(cloud_mode() and auth_required() and api_url())
    allowed = {tab for tabs in workspace_tabs.values() for tab in tabs}
    alerts = ['research', 'enrichment', 'limit'] if allowed & {'Sources', 'Candidates pool'} else []
    alerts += ['reply_sync'] if 'Track replies' in allowed else []
    modules = available_modules(policy, current())
    alerts += [alert for module, alert in (('Matching', 'matching'), ('Deck evaluation', 'decks')) if module in modules]
    if limited and not api_enabled:
        st.session_state.pop('prism:settings_section', None)
        settings_control(engine)
        if alerts:
            voice_settings(alerts)
        return

    previous = st.session_state.get('prism:settings_section')
    if previous in {'Email', 'Templates'}:
        st.session_state['prism:settings_section'] = 'Email & templates'
    elif previous == 'Research':
        st.session_state['prism:settings_section'] = 'Research tools'
    elif previous == 'Activity':
        st.session_state['prism:settings_section'] = records_ui.SECTION
    elif admin and previous in {'Data', 'Data & backups', 'Feedback'}:
        st.session_state['prism:settings_section'] = records_ui.SECTION
        st.session_state[records_ui.view_key(workspace)] = records_ui.FEEDBACK if previous == 'Feedback' else records_ui.EXPORTS
    sections = [] if limited else ['Email & templates', 'Reply tracking']
    if admin:
        sections = ['Research tools', 'Email & templates', 'Reply tracking', records_ui.SECTION, 'IT support']
        if cloud_mode() and auth_required():
            sections.append('User management')
        if is_test_instance():
            sections.append('Testing tools')
    elif not limited and not policy['restricted']:
        sections.append(records_ui.SECTION)
    if api_enabled:
        sections.append('API access')
    if alerts:
        sections.append('Notifications')
    if st.session_state.get('prism:settings_section') not in sections:
        st.session_state['prism:settings_section'] = 'Reply tracking' if 'Reply tracking' in sections and not admin else sections[0]
    with st.container(key='settings_header', horizontal=True, horizontal_alignment='distribute',
                      vertical_alignment='bottom'):
        section = st.segmented_control('Settings', sections,
                                       required=True, key='prism:settings_section', persist_state='session',
                                       on_change=settings_form.picked,
                                       args=('prism:settings_section', sourcing_ui.clear_dialog_requests))
        settings_form.remember('prism:settings_section')
        settings_control(engine)
    with page_switch.area('prism_settings_page', section):
        _settings_section(store, settings, engine, workspace, actor, workspace_tabs, section, admin, alerts)


def _settings_section(store, settings, engine, workspace, actor, workspace_tabs, section, admin, alerts):
    from prism.research_voice import settings as voice_settings
    if section == 'API access':
        from prism.api_keys_ui import render
        render(engine)
        return
    if section == records_ui.SECTION:
        records_ui.render(store, engine, workspace, actor)
        return
    if section == 'Reply tracking':
        from prism.outlook_tracking_ui import render as outlook_tracking_settings
        outlook_tracking_settings(engine, show_track_replies='Track replies' in workspace_tabs[workspace])
        return
    if section == 'Notifications':
        voice_settings(alerts)
        return
    if not admin:
        if section == 'Email & templates':
            st.title('Email & templates')
            from outreach.template_ui import preview_templates
            preview_templates(engine, workspace, workspace_tabs)
            st.caption(f'Shared default sender: {default_sender(store) or "Not configured"}')
            st.link_button('Preview response page', '?preview-response=1', icon=':material/open_in_new:')
        return
    if section == 'Research tools':
        research_pages = list(sourcing_ui.SETTINGS)
        if st.session_state.get('settings_page') not in research_pages:
            st.session_state['settings_page'] = 'Usage & limits'
        st.selectbox('Research settings', research_pages, key='settings_page', persist_state='session', width=300,
                     on_change=settings_form.picked, args=('settings_page',))
        settings_form.remember('settings_page')
        sourcing_ui.settings_page(store, settings, workspace)
    elif section == 'Email & templates':
        st.title('Email & templates')
        st.session_state.setdefault(EMAIL_VIEW, 'Templates')
        view = st.segmented_control('Email settings', ('Templates', SENDING), required=True, key=EMAIL_VIEW,
                                    label_visibility='collapsed', width='content', persist_state='session',
                                    on_change=settings_form.picked, args=(EMAIL_VIEW, sourcing_ui.clear_dialog_requests))
        settings_form.remember(EMAIL_VIEW)
        if view == SENDING:
            from prism.responses_ui import sending_settings
            sending_settings(store, engine, workspace, actor)
        else:
            render_templates_page(engine, 'Founder' if workspace == 'founders' else 'Judge', choose_audience=True)
    elif section == 'IT support':
        from prism.feedback_ui import support_settings
        support_settings(store)
    elif section == 'Testing tools':
        from prism.testing_ui import testing_tools
        _, _, manager, _ = services()
        testing_tools(store, manager, workspace)
    elif section == 'User management':
        from prism.user_access_ui import render
        render(engine)


def run():
    settings_form.begin()
    initialise_state()
    st.session_state.pop('prism:contact_view:' + st.session_state.get('workspace', 'founders'), None)
    st.session_state.pop('prism:open_profile', None)
    st.session_state.setdefault('workspace', 'founders')
    st.session_state.setdefault('screen', 'Home')
    st.session_state.setdefault('prism:workspace_picker', st.session_state.workspace)
    apply()
    store, settings, manager, engine = services()
    from prism.access import cloud_mode, current
    principal = current()
    policy = user_access.snapshot(engine)
    if not user_access.admitted(policy, principal):
        from prism.session import settings_control
        sourcing_ui.set_destination('Home')
        st.title('Access required')
        st.info('Ask a PRISM administrator to grant access to your signed-in Google account.')
        settings_control(engine)
        return
    workspace_tabs = {workspace: tabs for workspace in WORKSPACES
                      if (tabs := user_access.tabs_for(policy, principal, workspace))}
    workspace = st.session_state.workspace
    screen = st.session_state.screen
    modules = available_modules(policy, principal)

    def voice_alerts():
        from prism.research_voice import watch
        watch(store, principal.email,
              workspaces=tuple(name for name, tabs in workspace_tabs.items() if {'Sources', 'Candidates pool'}.intersection(tabs)))

    if screen in ('Matching', 'Deck evaluation') and screen in modules:
        if screen == 'Matching':
            from prism import matching_ui as module
            view = st.session_state.setdefault(module.KEY + 'view', 'Overview')
            status = module.nav_status(engine)
        else:
            from prism import deck_evaluation_ui as module
            evaluations = module.repository(engine, settings, str(engine.url))
            view = st.session_state.setdefault(module.KEY + 'view', 'Evaluate')
            status = module.nav_status(evaluations)
        page = page_switch.page((screen, view))
        sidebar(settings.load()['usage_tier'], workspace_tabs, module=module, view=view, status=status)
        with page:
            page_identity(screen, view)
            voice_alerts()
            try:
                if screen == 'Matching':
                    module.render(engine, current_actor(), view)
                else:
                    module.render(evaluations, settings, current_actor(), view)
            except ValueError as exc:
                st.error(str(exc))
        return
    if screen == 'Activity':
        st.session_state['prism:settings_section'] = records_ui.SECTION
        screen = 'Settings'
    if workspace not in workspace_tabs:  # Someone with access to a module only has no workspace.
        workspace = next(iter(workspace_tabs), workspace)
    if screen not in user_access.COMMON and screen not in workspace_tabs.get(workspace, ()):
        screen = workspace_tabs[workspace][0] if workspace_tabs else 'Home'
    sourcing_ui.set_destination(screen, workspace)
    if st.session_state.get('prism:workspace_picker') != workspace:
        st.session_state['prism:workspace_picker'] = workspace
    with page_switch.page((screen,) if screen == 'Home' else (screen, workspace)):
        _recruitment_page(store, settings, manager, engine, principal, policy, workspace_tabs, modules, workspace, screen, voice_alerts)


def _recruitment_page(store, settings, manager, engine, principal, policy, workspace_tabs, modules, workspace, screen, voice_alerts):
    from prism.access import cloud_mode
    from prism.reply_tracker_ui import watch_reply_sync
    notices = st.container(key='prism_notices')
    if screen != 'Home':  # Name the new page at once; the checks below take a moment.
        page_identity(WORKSPACES[workspace], PAGE_LABELS.get(screen, screen))
    with notices:
        if cloud_mode():
            from prism.live_updates import acknowledge_changes, shared_data_notice
            acknowledge_changes(engine)
            shared_data_notice(engine)
        voice_alerts()
        if any('Track replies' in tabs for tabs in workspace_tabs.values()):
            watch_reply_sync(engine, principal.email, offscreen=screen != 'Track replies')
    from prism.collaboration import record_session
    record_session(engine)
    sync_sender_default(store)
    if screen == 'Home':
        homepage(store, workspace_tabs, modules)
        return
    actor = current_actor()
    sourcing_ui.initialise_job_notifications(store, actor)
    audience = 'Founder' if workspace == 'founders' else 'Judge'
    st.session_state.active_workspace = audience
    tracking_key = 'prism:tracking_dirty:' + workspace
    if st.session_state.get(tracking_key) and 'Track replies' in workspace_tabs[workspace]:
        refresh_tracking(store, workspace, database_url=store.url, only_changed=True)
        st.session_state.pop(tracking_key, None)
    prefix = audience.casefold()
    st.session_state[f'prism:last_page:{workspace}'] = screen
    sidebar(settings.load()['usage_tier'], workspace_tabs)
    if message := st.session_state.pop('flash', ''):
        st.success(message)
    if names := st.session_state.pop('flash:outreach_email_conflicts', []):
        st.warning('Skipped from Outreach because of duplicate email addresses.')
        st.text('\n'.join(names))
    try:
        if screen not in {'Settings', 'Feedback'}:
            sourcing_ui.job_status(store, manager, workspace, actor, allowed_tabs=workspace_tabs[workspace])
        if screen == 'Overview':
            overview(store, engine, workspace, audience, workspace_tabs[workspace])
        elif screen == 'Sources':
            sourcing_ui.sources_page(store, manager, workspace, actor)
        elif screen == 'Candidates pool':
            sourcing_ui.pool_page(store, manager, workspace, actor)
        elif screen == 'Outreach contacts':
            contact_page(store, settings, engine, workspace, audience, actor)
        elif screen == 'Send emails':
            email_view_key = 'prism:email_view:' + workspace
            st.session_state.setdefault(email_view_key, 'Prepare emails')
            with st.container(key='page_header', horizontal=True, vertical_alignment='center', gap='small'):
                st.title('Prepare invitations', width='content')
                view = st.segmented_control('Email workspace', ['Prepare emails', 'Templates'],
                    format_func=lambda tab: 'Invitations' if tab == 'Prepare emails' else tab,
                    required=True, key=email_view_key, persist_state='session', label_visibility='collapsed',
                    width='content', on_change=settings_form.picked, args=(email_view_key, sourcing_ui.clear_dialog_requests))
                settings_form.remember(email_view_key)
            if view == 'Templates':
                render_templates_page(engine, audience)
            else:
                render_send_tab(engine, audience)
        elif screen == 'Track replies':
            from prism.reply_tracker_ui import render
            render(store, settings, engine, workspace, audience, actor)
        elif screen == 'Feedback':
            from prism.feedback_ui import render
            render(engine, store)
        elif screen == 'Settings':
            settings_page(store, settings, engine, workspace, actor, policy, workspace_tabs)
        sourcing_ui.dialog_host(store, manager, actor)
    except ValueError as exc:
        st.error(str(exc))
