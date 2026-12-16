"""Local organiser workspace for Task 3 profile intake and panel review."""
from datetime import datetime, timezone
from hashlib import sha256
import re
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from prism import matching as model
from prism.access import cloud_mode
from prism.full_screen import full_screen_table, is_full, reset
from prism.labels import is_dark, labels, tint
from prism.matching_store import MatchingStore
from prism.research_voice import follow
from prism.runtime import APP_DIR
from prism.settings_form import Draft
from sourcing.table import readonly_table, render_table, table_rows
from sourcing.ui import page_header

VIEWS = {'Overview': 'dashboard', 'Inputs': 'upload_file', 'Run matching': 'play_circle', 'Panels': 'fact_check',
         'Judge workloads': 'groups', 'Statistics': 'bar_chart', 'Settings': 'settings'}
LEGACY_VIEWS = {'Profiles': 'Inputs', 'Preflight': 'Run matching', 'Review panels': 'Panels',
                'Workloads & export': 'Judge workloads'}
HEAT = {'Short': 'background-color: rgba(189, 37, 43, 0.20)', 'Tight': 'background-color: rgba(204, 140, 40, 0.22)', 'OK': ''}
KEY = 'prism:matching:'
OPEN = KEY + 'open_panel'
FILTERS = ('All panels', 'Needs attention', 'Ready to approve', 'Approved', 'Weak match')
STATUS_COLORS = {'Approved': 'green', 'Needs attention': 'orange', 'Ready to approve': 'blue'}


@st.cache_resource
def repository(_engine, url):
    if cloud_mode():
        from prism.cloud_work import CloudMatching
        return follow('matching', url, CloudMatching(_engine))
    return follow('matching', url, MatchingStore(_engine))


def local(value=None):
    """A saved time, or now, on this computer's clock. The online server runs on UTC, so it shows Singapore time."""
    moment = datetime.fromisoformat(value) if value else datetime.now(timezone.utc)
    return moment.astimezone(ZoneInfo('Asia/Singapore') if cloud_mode() else None)


def finish(message):
    st.session_state[KEY + 'flash'] = message
    st.rerun()


def table(records, empty, *, key=None, label=None, on_open=None):
    if not records:
        st.info(empty)
    elif key:
        first, *remaining = records[0]
        readonly_table([row | {'name': row[first]} for row in records],
                       {first: 'name', **{field: field for field in remaining}}, key=key, label=label, on_row_open=on_open)
    else:
        st.dataframe(records, hide_index=True, width='stretch')


def choice(label, values, current=None, **kwargs):
    return st.selectbox(label, values, index=values.index(current) if current in values else None, **kwargs)


def optional_choice(label, values, current, format_func=str, **kwargs):
    """A dropdown that starts with None, which saves the field as blank."""
    return choice(label, ('', *values), current or '', format_func=lambda value: format_func(value) if value else 'None', **kwargs)


def select_view(view):
    st.session_state[KEY + 'view'] = view


def open_profiles(scope, roster, action=None, readiness='All profiles'):
    st.session_state[scope + ':roster'] = roster
    st.session_state[scope + ':filter:' + roster.lower()] = 'Needs attention' if readiness == 'Needs attention' else 'All'
    for key in (':type', ':area:' + roster.lower()):
        st.session_state.pop(scope + key, None)
    select_view('Inputs')


def count_label(count, noun):
    return f'{count:,} {noun}' + ('' if count == 1 else 's')


def render(engine, actor, view):
    if view not in VIEWS:
        view = LEGACY_VIEWS.get(view, 'Overview')
        select_view(view)
    store = repository(engine, str(engine.url))
    rosters = {row['id']: row for row in store.rosters()}
    roster_id = next(iter(rosters))
    if len(rosters) > 1:
        roster_id = st.selectbox('Saved roster', list(rosters), format_func=lambda key: rosters[key]['name'],
                                 key=KEY + 'roster', width=325)
    cohort = rosters[roster_id]
    scope = KEY + cohort['id']
    follow_job(store, scope)
    if message := st.session_state.pop(KEY + 'flash', ''):
        st.toast(message, icon=':material/check_circle:')
    if store.locked and view != 'Run matching':
        running_note(store)
    if view == 'Overview':
        overview(store, cohort, scope)
    elif view == 'Inputs':
        inputs(store, cohort, scope)
    elif view == 'Run matching':
        run_matching(store, cohort, actor, scope)
    elif view == 'Settings':
        settings_page(store, cohort, scope)
    elif view == 'Panels':
        actions = page_header('Panels', 'Every startup with its judges. Select a startup to review and approve its panel.')
        if run := select_run(store, cohort, scope):
            review(store, cohort, run, actor, scope, actions)
    elif view == 'Statistics':
        page_header('Statistics', 'How the draft shares out the work and how well judges are matched.')
        if run := select_run(store, cohort, scope):
            show_statistics(run, scope)
    else:
        actions = page_header('Judge workloads', 'Find a judge, see their startups and adjust their load. '
                              'Changes stay unsaved until you save them.')
        if run := select_run(store, cohort, scope):
            judge_workloads(store, cohort, run, actor, scope, actions)


WATCHING = KEY + 'watching'


def time_taken(result):
    """How long matching took, or nothing for drafts made before this was recorded."""
    if (seconds := result.get('seconds_taken')) is None:
        return ''
    minutes, rest = divmod(round(seconds), 60)
    return 'Total time taken: ' + (f'{minutes} min {rest} s.' if minutes else f'{rest} s.' if rest else 'under 1 s.')


def follow_job(store, scope):
    """Tell whoever started matching how it ended, on whichever tab they are by then."""
    job = store.job
    if job is None or job.running or st.session_state.get(WATCHING) != job.id:
        return
    del st.session_state[WATCHING]
    if job.state == 'done':
        use_latest(scope)
        result = store.get_run(job.run_id)['result']
        st.session_state[KEY + 'flash'] = ' '.join(filter(None, (
            'New draft ready.' if result['status'] == 'ready' else 'Matching finished with problems. See Run matching.', time_taken(result))))
    elif job.state == 'stopped':
        st.session_state[KEY + 'flash'] = 'Matching stopped. No draft was saved.'


@st.fragment(run_every='2s')
def running_note(store):
    if not store.locked:
        st.rerun()
    st.info(f'Matching is running · {store.job.elapsed}. You can look around, but nothing can be changed until it finishes or is stopped.',
            icon=':material/lock:')


@st.fragment(run_every='1s')
def running_status(store, scope):
    """The headline of Run matching while a run is under way."""
    if not store.locked:
        st.rerun()
    with status_line('blue', ':material/progress_activity:', f'Matching is running · {store.job.elapsed}',
                     'Large rosters can take a few minutes. You can open other tabs, but nothing can be changed until it finishes.'):
        if st.button('Stop', icon=':material/stop:', key='remove_matching_run', help='Ends this run without saving a draft.'):
            store.job.stop()
            st.rerun()
        st.button('Run matching', type='primary', icon=':material/play_arrow:', key=scope + ':generate_running', disabled=True)


def seat_gaps(check):
    """Where a quick check found empty seats, in a few words."""
    if len(check['gaps']) <= 2:
        return '; '.join(f'{row["seats"]:,} {row["role"]} for {row["area"]} ({row["category"]})' for row in check['gaps'])
    totals = {}
    for row in check['gaps']:
        totals[row['role']] = totals.get(row['role'], 0) + row['seats']
    return ', '.join(f'{count:,} {role}' for role, count in totals.items())


def feasibility_body(store, cohort, scope):
    data = cohort['data']
    with st.spinner('Checking every required seat…'):
        check = store.quick_check(cohort)
    if check['status'] == 'ok':
        st.success(f'**Every required seat can be filled.** All {check["seats"]:,} seats fit the current judges and rules.',
                   icon=':material/check_circle:')
    elif check['status'] == 'short':
        st.error(f'**{count_label(check["missing"], "required seat")} cannot be filled** out of {check["seats"]:,}. '
                 'Matching will not finish until this is solved.', icon=':material/error:')
    else:
        st.warning('**The quick check could not decide in time.** Run matching to find out.', icon=':material/help:')
    role_meters(preflight_checks(cohort['id'], cohort['revision'], data)['roles'])
    if check['gaps']:
        st.markdown('**Where seats stay empty**')
        table([{'Required seat': row['role'], 'Startup focus area': row['area'], 'Category': row['category'], 'Empty seats': row['seats']}
               for row in check['gaps']], '', key=scope + ':check_gaps', label='Where seats stay empty')
        st.caption('One way the seats could fall short; judges can often be shared out differently. To close a gap, add judges of that '
                   'organisation type and focus area, raise their maximum panels, or ease a rule in Settings.')
    st.caption('This checks required seats only. It does not look at minimum panels per judge, additional judges or how well each judge matches.')
    with st.container(horizontal=True, gap='small', key='prism_matching_popup_actions'):
        if st.button('Go to Run matching', type='primary', icon=':material/arrow_forward:', key=scope + ':check:run'):
            select_view('Run matching')
            st.rerun()
        if st.button('Close', key=scope + ':check:close'):
            st.rerun()


def inputs(store, cohort, scope):
    data = cohort['data']
    actions = page_header('Inputs', 'The registration exports that matching reads.')
    with actions:
        if st.button('Quick feasibility check', icon=':material/rule:', key=scope + ':check',
                     disabled=store.locked or not (data['startups'] and data['judges']),
                     help='Checks in a few seconds whether every required seat can be filled.'):
            # Closing the window refreshes the page, so the menu shows the result too.
            st.dialog('Quick feasibility check', width='large', on_dismiss='rerun')(feasibility_body)(store, cohort, scope)
        st.button('Continue to Run matching', type='primary', icon=':material/arrow_forward:', key=scope + ':to_run',
                  on_click=select_view, args=('Run matching',))
    roster_key = scope + ':roster'
    if st.session_state.get(roster_key) not in ('Startups', 'Judges'):
        st.session_state[roster_key] = 'Startups'
    tab = st.segmented_control('Roster', ('Startups', 'Judges'), required=True, key=roster_key, persist_state='session',
                               format_func=lambda name: f'{name} · {len(data[name.lower()]):,}', label_visibility='collapsed')
    kind = tab.lower()
    noun = kind[:-1]
    file_summary(store, cohort, kind, scope)
    id_field, name_field = model.FIELDS[kind][:2]
    issues = {row[id_field]: model.judge_issues(row, data['settings']) if kind == 'judges' else [] for row in data[kind]}
    conflicts = {}
    for row in data['conflicts']:
        if row['severity'] != 'CLEARED':
            conflicts[row['judge_id']] = conflicts.get(row['judge_id'], 0) + 1
    if kind == 'judges':
        checks = {'Needs attention': lambda row: bool(issues[row['judge_id']]),
                  'Has conflicts': lambda row: row['judge_id'] in conflicts}
    else:
        checks = {'All': lambda row: True, **{model.category(group): (lambda row, group=group: row['revenue_group'] == group)
                                              for group in model.GROUPS}}
    # The focus area is applied first, so the counts on the other filters follow it.
    area_key = scope + ':area:' + kind
    area = st.session_state.get(area_key)
    in_type = [row for row in data[kind] if area is None or area in (row[field] for field in model.FOCUS_FIELDS)]
    bar = st.container(horizontal=True, vertical_alignment='center', gap='small', key='filters-matching-' + kind)
    if kind == 'judges' and data[kind]:
        types = {row['judge_id']: judge_types(row) for row in in_type}
        options = {name: sum(name in found for found in types.values()) for name in (*model.EXPERIENCE_ROLES, 'Not given')}
        options = {ALL_TYPES: len(types)} | {name: count for name, count in options.items() if count or name in model.ROLES}
        type_key = scope + ':type'
        if st.session_state.get(type_key) not in options:
            st.session_state[type_key] = ALL_TYPES
        with bar:
            organisation = st.segmented_control('Organisation type', list(options), required=True, key=type_key,
                                                persist_state='session', label_visibility='collapsed', width='content',
                                                format_func=lambda name: f'{name} ({options[name]:,})')
        in_type = [row for row in in_type if organisation == ALL_TYPES or organisation in types[row['judge_id']]]
    counts = {name: sum(map(check, in_type)) for name, check in checks.items()}
    filter_key = scope + ':filter:' + kind
    if kind == 'judges':
        # These filters appear only when they would list someone; with none chosen, every judge shows.
        checks = {name: check for name, check in checks.items() if counts[name]}
    if st.session_state.get(filter_key) not in checks:
        st.session_state[filter_key] = 'All' if 'All' in checks else None
    selection_key = scope + ':selected:' + kind
    with bar:
        chosen = st.pills('Show', list(checks), required=kind == 'startups', key=filter_key, label_visibility='collapsed',
                          format_func=lambda name: f'{name} ({counts[name]:,})') if checks else None
        st.selectbox('Focus area', list(model.AREAS), index=None, key=area_key, persist_state='session', width=190,
                     format_func=model.AREAS.get, placeholder='All focus areas', label_visibility='collapsed')
        query = st.text_input('Search profiles', type='search', key=scope + ':search:' + kind, placeholder='Search name, ID or focus area',
                              icon=':material/search:', width='stretch', label_visibility='collapsed')
        if st.button(f'Add {noun}', icon=':material/add:', key=f'{scope}:{kind}:add', disabled=store.locked):
            profile_form_dialog(store, cohort, kind, None)

    def focus(row):
        secondary = model.AREAS.get(row['secondary_focus_area'] or '')
        return model.AREAS[row['primary_focus_area']] + (f' · {secondary}' if secondary else '')

    terms = query.casefold().split()
    rows = [row for row in in_type if (chosen is None or checks[chosen](row))
            and all(term in ' '.join((row[id_field], row[name_field], focus(row))).casefold() for term in terms)]
    if kind == 'startups':
        columns = {'Startup': 'name', 'ID': 'key', 'Category': 'category', 'Focus areas': 'focus', 'Stage': 'stage'}
        records = [{'id': row['startup_id'], 'name': row['startup_name'], 'key': row['startup_id'],
                    'category': model.category(row['revenue_group']), 'focus': focus(row),
                    'stage': detail(row, 'phase best describes', 'startup stage')} for row in rows]
    else:
        columns = {'Judge': 'name', 'ID': 'key', 'Organisation type': 'organisation', 'Focus areas': 'focus',
                   'Capacity': 'capacity', 'Conflicts': 'conflicts'}
        if counts['Needs attention']:
            columns['What to check'] = 'issues'
        records = [{'id': row['judge_id'], 'name': row['judge_name'], 'key': row['judge_id'],
                    'organisation': organisation_text(row) or 'Not given', 'focus': focus(row),
                    'capacity': limit_text(row, data['settings']), 'conflicts': conflicts.get(row['judge_id'], '') or '',
                    'issues': ' · '.join(issues[row['judge_id']])} for row in rows]
    # Only profiles in view stay ticked, so Delete never removes one that a filter hides.
    visible = [row[id_field] for row in rows]
    selected = st.session_state[selection_key] = [key for key in st.session_state.get(selection_key, []) if key in visible]

    def edit(identifier):
        st.session_state[edit_key] = identifier
        st.rerun()

    def open_row(identifier):
        profile_dialog(kind, identifier, data, chosen_run(store, cohort, scope)[0], None if store.locked else ('Edit profile', ':material/edit:', edit))

    edit_key = f'{scope}:{kind}:edit_next'
    if (editing := st.session_state.pop(edit_key, None)) is not None:
        profile_form_dialog(store, cohort, kind, editing)
    if not records:
        st.info('No profiles in this view.' if data[kind] else 'Upload the registration export to get started.')
    else:
        render_table(table_rows(records, columns), list(columns.items()), key=f'{scope}:{kind}_grid', label=tab,
                     selected=selected, on_selection=lambda ids: st.session_state.update({selection_key: ids}),
                     on_row_open=open_row, open_on_click=True, selection_fragments=('matching_inputs_actions',))
    if data[kind]:
        input_actions(store, cohort, kind, scope, visible, selection_key)


@st.fragment(key='matching_inputs_actions')
def input_actions(store, cohort, kind, scope, visible, selection_key):
    """The bar under the table. Ticking a row reruns only this bar, so the table stays as it is."""
    selected = [key for key in st.session_state.get(selection_key, []) if key in visible]
    noun = kind[:-1]
    with st.bottom.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
        st.caption(f'{len(visible):,} of {count_label(len(cohort["data"][kind]), noun)} shown · {len(selected):,} selected. '
                   'Click a row to open its profile.')
        with st.container(horizontal=True, horizontal_alignment='right', gap='xsmall', width='content'):
            if st.button('Edit', icon=':material/edit:', key=f'{scope}:{kind}:edit', disabled=store.locked or len(selected) != 1,
                         help='Tick one row to edit it.'):
                profile_form_dialog(store, cohort, kind, selected[0])
            if st.button(f'Delete ({len(selected)})' if selected else 'Delete', icon=':material/delete:',
                         key=f'remove_matching_{kind}', disabled=store.locked or not selected, help='Tick the rows to delete.'):
                st.dialog(f'Delete {count_label(len(selected), noun)}?')(delete_body)(store, cohort, kind, selected, selection_key)


def judge_types(judge):
    """The organisation types a judge gave, or 'Not given'."""
    found = {model.organisation_type(judge.get(f'{position}_experience_role')) for position in ('primary', 'secondary')}
    return found - {''} or {'Not given'}


def detail(row, *phrases):
    """A registration answer found by part of its question, for answers matching does not use."""
    return next((value for label, value in (row.get('details') or {}).items()
                 if any(phrase in label.casefold() for phrase in phrases)), '')


def limit_text(judge, settings):
    low, high = model.limits(judge, settings)
    custom = judge['min_assignments'] is not None or judge['max_assignments'] is not None
    return f'{low}–{high}' + ('' if custom else ' (default)')


def form_reading(kind):
    if kind == 'startups':
        st.caption('Startup name and participation ID identify the startup. Primary and secondary focus area drive the '
                   'match score. Category is Beta or Infinity.')
    else:
        st.caption('Primary and secondary organisation type decide the required seats a judge can fill, as set in '
                   'Settings. Industry expertise gives the focus areas for the match score. Experience '
                   'length, availability, appointment and the English acknowledgement are not matching rules.')
    st.caption('Every other answer, such as job title, LinkedIn, funding or stage, is kept for the profile window.')


def import_profiles(store, cohort, kind, scope):
    st.caption('Upload a CSV or Excel (.xlsx) file with headers in row 1. PRISM reads the first worksheet of an Excel '
               'file. A matching ID updates an existing record when you apply the import.')
    if kind == 'judges':
        settings = cohort['data']['settings']
        st.caption(f'Where the minimum or maximum is blank, the default set in Run matching is used: '
                   f'{settings["minimum"]}–{settings["maximum"]} panels. '
                   'If the file has no such columns, judges already saved keep their limits.')
    upload = st.file_uploader(f'{kind.capitalize()} file', type=['csv', 'xlsx'], key=scope + ':import:' + kind)
    full_key = scope + ':import_preview:' + kind
    if upload is None:
        reset(full_key)
        return
    try:
        frame = model.read_upload(upload.name, upload.getvalue())
    except ValueError as exc:
        st.error(str(exc))
        return
    mapping = map_columns(kind, frame, scope + ':columns:' + sha256(upload.getvalue()).hexdigest())
    try:
        rows, errors, preview = model.preview_upload(kind, frame, mapping, cohort['data'])
    except ValueError as exc:
        st.warning(str(exc))
        return
    if not rows and not errors:
        st.info('This file contains no records.')
        return
    existing = {model.row_key(kind, row): row for row in cohort['data'][kind]}
    new = sum(model.row_key(kind, row) not in existing for row in rows)
    same = sum(existing.get(model.row_key(kind, row)) == row for row in rows)
    attention = len(errors) + (sum(bool(model.judge_issues(row, cohort['data']['settings'])) for row in rows) if kind == 'judges' else 0)
    with st.container(horizontal=True, gap='small'):
        for label, value in (('New', new), ('Updated', len(rows) - new - same), ('Unchanged', same), ('Need attention', attention)):
            with st.container(border=True, gap='xxsmall'):
                st.metric(label, f'{value:,}')
    if errors:
        st.error('Correct these rows in the file and upload it again to import.')
        table(errors, '')
    if preview:
        items = []
        for number, action, row in preview:
            item = {'Row': number, 'Action': action}
            for field in (*model.FIELDS[kind][:2], *model.FOCUS_FIELDS):
                item[field.replace('_', ' ').capitalize()] = model.AREAS.get(row[field], '') if field in model.FOCUS_FIELDS else row[field]
            if kind == 'startups':
                item['Category'] = model.category(row['revenue_group'])
            else:
                item['Organisation type'] = organisation_text(row)
                item['Capacity'] = limit_text(row, cohort['data']['settings'])
                item['What to check'] = ' · '.join(model.judge_issues(row, cohort['data']['settings']))
            item['Profile details'] = len(row.get('details', {}))
            items.append(item)
        # Once the table has been in full screen, the section stays open on the way back.
        section = st.container() if is_full(full_key) else st.expander(
            f'Rows in this file ({len(items):,})', expanded=full_key + ':full_screen' in st.session_state)
        with section, full_screen_table(full_key, f'{count_label(len(items), "row")} in this file') as height:
            st.dataframe(items, hide_index=True, width='stretch', height=height)
    if st.button(f'Apply import · {count_label(len(rows), "record")}', key=scope + ':apply:' + kind, type='primary',
                 disabled=bool(errors)):
        store.upsert(cohort, kind, rows, source={'file': upload.name, 'at': datetime.now(timezone.utc).isoformat(),
                                                 'rows': len(rows)})
        st.session_state.pop(scope + ':replace:' + kind, None)
        finish(f'Import applied · {new:,} new, {len(rows) - new - same:,} updated.')


def map_columns(kind, frame, scope):
    suggested = model.suggest_columns(kind, frame.columns)
    needs_mapping = any(suggested[field] is None for field in model.IMPORT_REQUIRED[kind])
    with st.expander('Map file columns', expanded=needs_mapping, key=f'{scope}:{kind}:mapping'):
        st.caption('Check which columns supply the PRISM fields. Unmapped fields retain saved values for existing IDs.')
        mapping = {}
        columns = st.columns(2)
        for index, (field, suggestion) in enumerate(suggested.items()):
            values = (None, *frame.columns)
            if isinstance(suggestion, tuple):
                values = (*values, suggestion)
            label = model.field_label(field).capitalize()
            if field in model.IMPORT_REQUIRED[kind]:
                label += ' (required)'
            with columns[index % len(columns)]:
                mapping[field] = choice(label, values, suggestion, key=f'{scope}:{kind}:{field}',
                                        format_func=lambda value: 'Unmapped' if value is None else
                                        ' + '.join(value) if isinstance(value, tuple) else str(value))
        return mapping


def focus_inputs(values, old, prefix):
    left, right = st.columns(2)
    with left:
        primary = choice('Primary focus area (required)', tuple(model.AREAS), old.get('primary_focus_area'),
                         format_func=model.AREAS.get, key=prefix + ':primary_focus')
    with right:
        options = tuple(code for code in model.AREAS if code != primary)
        key = prefix + ':secondary_focus'
        if primary and st.session_state.get(key) == primary:
            st.session_state[key] = ''
        secondary = optional_choice('Secondary focus area (optional)', options, old.get('secondary_focus_area'),
                                    model.AREAS.get, key=key)
    values.update(primary_focus_area=primary, secondary_focus_area=secondary)


def judge_inputs(values, old, prefix, settings):
    st.markdown('**Organisation type**')
    st.caption('A judge can fill a required seat for either organisation type. Settings decide which seat each type fills.')
    columns = st.columns(2)
    for column, role, label, pick in zip(columns, ('primary_experience_role', 'secondary_experience_role'),
                                         ('Primary organisation type (required)', 'Secondary organisation type (optional)'),
                                         (choice, optional_choice)):
        with column:
            values[role] = pick(label, model.EXPERIENCE_ROLES, model.organisation_type(old.get(role)), key=prefix + role)
    st.markdown('**Assignment limits**')
    st.caption(f'Leave blank to use the default of {settings["minimum"]}–{settings["maximum"]} panels.')
    left, right = st.columns(2)
    for column, field, label in zip((left, right), ('min_assignments', 'max_assignments'),
                                    ('Minimum panels', 'Maximum panels')):
        with column:
            values[field] = st.number_input(label, min_value=0, max_value=99, value=old.get(field), step=1,
                                             key=prefix + field, placeholder='Default')


def conflict_inputs(data, judge_id, prefix):
    """Startups this judge must not judge. Rarely needed, so organisers record them on the profile."""
    startups = {row['startup_id']: row['startup_name'] for row in data['startups']}
    mine = {row['startup_id']: row for row in data['conflicts']
            if judge_id and row['judge_id'].casefold() == judge_id.casefold()}
    current = [key for key, row in mine.items() if row['severity'] != 'CLEARED' and key in startups]
    st.markdown('**Conflicts of interest**')
    st.caption('Rare. Matching never seats this judge on a startup listed here.')
    chosen = st.multiselect('Startups this judge must not judge', list(startups), default=current,
                            format_func=lambda key: f'{startups[key]} · {key}', key=prefix + ':conflicts',
                            placeholder='No conflicts', disabled=not startups)
    reason = st.text_input('Reason for new conflicts', key=prefix + ':conflict_reason',
                           placeholder='For example: adviser to the startup') if set(chosen) - set(current) else ''

    def records(saved_id):
        kept = [row | {'judge_id': saved_id} for key, row in mine.items()
                if (key in chosen and row['severity'] != 'CLEARED') or (key not in chosen and row['severity'] == 'CLEARED')]
        added = [{'startup_id': key, 'judge_id': saved_id, 'severity': 'DISQUALIFYING',
                  'reason': reason.strip() or 'Recorded by organiser'} for key in chosen if key not in current]
        return kept + added

    return records


def organisations(judge):
    roles = [model.organisation_type(judge.get(f'{position}_experience_role')) for position in ('primary', 'secondary')]
    return list(dict.fromkeys(role for role in roles if role))


def organisation_text(judge):
    return ' · '.join(organisations(judge))


def escape(value):
    """Show registration answers as plain text inside Markdown."""
    return ''.join('\\' + char if char in '\\`*_[]()#+-.!$<>|~{}' else char for char in str(value)).replace('\n', '  \n')


def answer(value):
    value = str(value).strip()
    if value.startswith(('http://', 'https://')) and not any(char in value for char in ' ()<>'):
        return f'[{escape(value)}]({value})'
    return escape(value)


def profile_dialog(kind, key, data, run=None, action=None):
    """Open the profile window of one startup or judge, titled with their name.

    ``action`` is an optional (label, icon, callback) for the main button; the callback receives the profile's ID.
    """
    id_field, name_field = model.FIELDS[kind][:2]
    sources = (data, run['inputs']) if run else (data,)
    row = next((row for source in sources for row in source[kind] if row[id_field] == key), None)

    def body():
        profile_body(kind, row, data, run)
        if action and row:
            label, icon, callback = action
            with st.container(horizontal=True, gap='small', key='prism_matching_popup_actions'):
                if st.button(label, type='primary', icon=icon, key=f'{KEY}profile_action:{kind}'):
                    callback(key)

    st.dialog(row[name_field] if row else 'Profile', width='large')(body)()


PROFILE_HIGHLIGHTS = {
    'startups': (('Company overview', 'Target customers'), ('Startup country', 'Founded in', 'Team size', 'Website')),
    'judges': (('Professional overview', 'Judging experience'), ('Primary organisation', 'Job title', 'Based in country')),
}


def profile_body(kind, row, data, run):
    """What the startup or judge registered, and the seats they have in the draft, in two tabs."""
    if row is None:
        st.info('This profile is no longer in the roster.')
        return
    profile, seats = st.tabs(['Profile information', 'Matching assignments'])
    with profile:
        profile_information(kind, row, data)
    with seats:
        profile_assignments(kind, row, run)


def profile_assignments(kind, row, run):
    if run is None:
        st.caption('No draft yet. Run matching to assign judges to startups.')
        return
    id_field, other = model.FIELDS[kind][0], 'judge_name' if kind == 'startups' else 'startup_name'
    key = row[id_field]
    edges = [edge for edge in run['result']['edges'] if edge[id_field] == key]
    approved = run['result']['approved']
    notes = [f'Draft from {run_time(run["created_at"])}']
    if edges and kind == 'startups':
        notes += [count_label(len(edges), 'judge'), 'panel approved' if key in approved else 'panel not approved yet']
    elif edges:
        judge = next(item for item in run['inputs']['judges'] if item['judge_id'] == key)
        notes += [count_label(len(edges), 'panel'), 'limits ' + limit_text(judge, run['inputs']['settings'])]
    st.caption(' · '.join(notes))
    if not edges:
        st.caption('This judge has no seats in this draft.' if kind == 'judges' else 'This startup has no judges in this draft.')
        return
    edges.sort(key=lambda edge: (edge['assignment_type'] != 'MANDATORY', -edge['total_score'], edge[other]))
    st.dataframe([{'Judge' if kind == 'startups' else 'Startup': edge[other], 'Seat': edge['panel_role'], 'Match score': edge['total_score'],
                   **({} if kind == 'startups' else {'Panel': 'Approved' if edge['startup_id'] in approved else 'Not approved'})}
                  for edge in edges], hide_index=True, width='stretch', height='content')


def profile_information(kind, row, data):
    """Matching facts, conflicts and every other registration answer, grouped."""
    id_field = model.FIELDS[kind][0]
    key = row[id_field]
    primary = model.AREAS.get(row['primary_focus_area'], '')
    secondary = model.AREAS.get(row.get('secondary_focus_area') or '', '') or '—'
    if kind == 'startups':
        labels(model.category(row['revenue_group']))
        facts = [('ID', key), ('Stage', detail(row, 'phase best describes', 'startup stage') or '—'),
                 ('Primary focus', primary), ('Secondary focus', secondary), ('Category', model.category(row['revenue_group']))]
    else:
        labels(*(organisations(row) or ['No organisation type']))
        startups = {item['startup_id']: item['startup_name'] for item in data['startups']}
        listed = [startups.get(item['startup_id'], item['startup_id']) for item in data['conflicts']
                  if item['judge_id'] == key and item['severity'] != 'CLEARED']
        facts = [('ID', key), ('Required seats', ', '.join(sorted(model.judge_roles(row, data['settings']))) or 'Additional only'),
                 ('Capacity', limit_text(row, data['settings'])), ('Conflicts', ', '.join(listed) or 'None'),
                 ('Primary focus', primary), ('Secondary focus', secondary)]
    details = row.get('details') or {}
    detail_labels = {label.casefold(): label for label in details}
    summary_fields, background_fields = PROFILE_HIGHLIGHTS[kind]
    summary = [detail_labels[field.casefold()] for field in summary_fields if field.casefold() in detail_labels]
    background = [detail_labels[field.casefold()] for field in background_fields if field.casefold() in detail_labels]
    if summary or background:
        with st.container(border=True, gap='small'):
            for label in summary:
                st.markdown(f'**{escape(label)}**  \n{answer(details[label])}')
            if background:
                with st.container(horizontal=True, gap='medium'):
                    for label in background:
                        st.markdown(f':gray[{escape(label)}]  \n{answer(details[label])}', width='content')
    columns = st.columns(2, gap='small')
    for index, (label, value) in enumerate(facts):
        with columns[index % 2], st.container(border=True, gap='xxsmall'):
            st.caption(label)
            st.markdown(f'**{escape(value)}**')
    if details and all(label in summary or label in background for label in details):
        return
    if not details:
        st.caption('No other registration answers were imported for this profile.')
        return
    grouped = {name: [] for name, _ in DETAIL_GROUPS} | {'Other': []}
    for label, value in details.items():
        if label in summary or label in background:
            continue
        name = next((name for name, words in DETAIL_GROUPS if any(word in label.casefold() for word in words)), 'Other')
        grouped[name].append((label, value))
    for name, items in grouped.items():
        if items:
            st.markdown(f'**{name}**')
            with st.container(border=True, gap='small'):
                # Short answers share a row; long ones take the full width.
                short = [item for item in items if max(map(len, map(str, item))) <= 60]
                for start in range(0, len(short), 2):
                    for column, (label, value) in zip(st.columns(2, gap='small'), short[start:start + 2]):
                        column.markdown(f':gray[{escape(label)}]  \n{answer(value)}')
                for label, value in (item for item in items if item not in short):
                    st.markdown(f':gray[{escape(label)}]  \n{answer(value)}')


def run_matching(store, cohort, actor, scope):
    data = cohort['data']
    runs = store.list_runs(cohort['id'])
    latest = store.get_run(runs[0]['id']) if runs else None
    current = latest if latest and latest['input_revision'] == cohort['revision'] else None
    page_header('Run matching', 'Fill every required seat, then add more judges where they fit.')
    if not data['startups'] or not data['judges']:
        status_line('gray', ':material/upload:', 'Add profiles first',
                    'Upload the startup and judge registration exports in Inputs.')
        st.button('Go to Inputs', type='primary', icon=':material/upload:', on_click=open_profiles,
                  args=(scope, 'Startups' if not data['startups'] else 'Judges'))
        return
    if store.locked:
        running_status(store, scope)
        rules_line(data['settings'], scope)
        return
    if store.job and store.job.state == 'failed' and store.job.cohort_id == cohort['id']:
        st.error(escape(store.job.error))
    checks, quick = preflight_checks(cohort['id'], cohort['revision'], data), store.checked(cohort)
    missing = [(row['Startup'], role) for row in checks['coverage'] for role in model.required_roles(data['settings']) if row[role] == 0]
    color, icon, title, text = run_status(latest, current, missing, checks['roles'], quick)
    if current and (taken := time_taken(current['result'])):
        text += ' ' + taken
    # A failed draft holds no approvals, so they are kept from the last complete one.
    complete = latest if latest and latest['result']['status'] == 'ready' else store.last_complete(cohort['id'])
    carry = len(complete['result']['approved']) if complete else 0
    keep = False
    with status_line(color, icon, title, text):
        if carry:
            keep = st.toggle(f'Keep {count_label(carry, "approved panel")}', value=True, key=scope + ':keep_approvals',
                             help=f'Approved panels from the draft of {run_time(complete["created_at"])} stay exactly as approved where they still fit '
                                  'the current profiles and rules. Only the other panels are rebuilt.')
        done = current is not None and current['result']['status'] == 'ready'
        generate = st.button('Run matching', type='secondary' if done else 'primary', icon=':material/play_arrow:', key=scope + ':generate',
                             disabled=not any(row['qualified'] for row in checks['roles']))
        if done:
            st.button('Review panels', type='primary', icon=':material/arrow_forward:', key=scope + ':review_panels',
                      on_click=review_latest, args=(scope, current['id']))
    if generate:
        st.session_state[WATCHING] = store.start(cohort, actor, keep_from=complete['id'] if keep else None).id
        st.rerun()
    if tight := [row['role'] for row in checks['roles'] if row['status'] == 'No slack']:
        st.caption(f':material/info: No slack for {name_list(tight)}: one withdrawal could leave a panel without this role.')
    rules_line(data['settings'], scope)
    problem = bool(missing) or (quick or {}).get('status') == 'short' or any(row['status'] == 'Short' for row in checks['roles']) or (
        current is not None and current['result']['status'] == 'blocked')
    with st.expander('Check details · judges by role and focus area', icon=':material/grid_view:', expanded=problem):
        if quick:
            st.caption(f'Quick feasibility check at {local(quick["at"]):%H:%M}: '
                       + {'ok': 'every required seat can be filled.', 'unknown': 'it could not decide in time.',
                          'short': f'{count_label(quick["missing"], "required seat")} cannot be filled · {seat_gaps(quick)}.'}[quick['status']])
        role_meters(checks['roles'])
        if missing:
            table([{'Startup': name, 'Required role': role, 'Issue': 'No eligible judge with a shared focus area'}
                   for name, role in missing], '', key=scope + ':coverage_gaps', label='Required seats without an eligible judge')
        area_heatmap(data, checks, scope)


TIME_LIMITED = ('Matching reached its time limit, so this is the best draft it found. Every rule is respected, '
                'but a slightly better match may exist.')


def run_status(latest, current, missing, roles, quick=None):
    """The one headline of the tab: what the latest draft achieved, or whether the inputs are ready to run."""
    short = [row['role'] for row in roles if row['status'] == 'Short']
    if not any(row['qualified'] for row in roles):
        return ('red', ':material/block:', 'No judge can fill a required seat',
                'Give judges an organisation type in Inputs, or change which seat each type fills in Settings.')
    if current:
        result = current['result']
        if result['status'] == 'ready':
            return ('green', ':material/check:', 'Up to date · every required seat is filled',
                    f'Draft from {run_time(current["created_at"])} · {count_label(len(result.get("edges", [])), "seat")} filled. '
                    + (TIME_LIMITED if result.get('time_limited') else 'Run again only after you change profiles or rules.'))
        if result['status'] == 'mandatory only':
            return ('orange', ':material/warning:', 'Required seats are filled, but the draft is incomplete',
                    'Additional judges could not be added within the workload rules. Change the judge limits or rules, then run again.')
        if result.get('time_limited'):
            return ('red', ':material/timer_off:', 'Matching ran out of time',
                    'It found no complete draft in time, but one may exist. Raise the maximum panels per judge or ease a rule in Settings, then run again.')
        gaps = ', '.join(f'{row["shortage"]:,} {row["panel_role"]}' for row in result['shortages'] if row['shortage'])
        return ('red', ':material/error:', 'Matching could not fill every required seat',
                (f'Unfilled seats: {gaps}. ' if gaps else '') + 'Add judges, raise their limits or review conflicts, then run again.')
    if quick and quick['status'] == 'short':
        return ('red', ':material/error:', f'{count_label(quick["missing"], "required seat")} cannot be filled',
                f'Quick check: {seat_gaps(quick)}. Add judges, raise their limits or ease a rule in Settings before you run matching.')
    passed = quick is not None and quick['status'] == 'ok'
    if missing:
        return ('orange', ':material/warning:', f'{count_label(len(missing), "required seat")} without an eligible judge',
                'Matching cannot finish until each one has a judge of that role who shares a focus area. See Check details.')
    if short and not passed:
        return ('orange', ':material/warning:', f'Not enough judges for {name_list(short)}',
                'Matching may not finish. Add judges or raise their maximum panels. See Check details.')
    if latest:
        return ('orange', ':material/refresh:', 'Profiles or rules changed · run again',
                f'The latest draft is from {run_time(latest["created_at"])}. '
                + ('The quick check found that every required seat can be filled.' if passed else 'Every required seat has an eligible judge.'))
    return ('green', ':material/check:', 'Ready to run', 'The quick check found that every required seat can be filled.' if passed
            else 'Every required seat has at least one eligible judge.')


def rules_text(settings):
    seats = model.required_roles(settings)
    return ' · '.join((
        *([f'required seats: {name_list(seats)}'] if seats != model.ROLES else []),
        f'{settings["minimum"]}–{settings["maximum"]} panels per judge', f'suitable match: {settings["threshold"]} or above',
        *([f'up to {count_label(settings["additional"], "additional judge")}', f'additional assignment cost {settings["cost"]:g}']
          if settings['additional'] else ['no additional judges']),
        f'sector matching: {model.sector_level(settings) or "Custom"}',
        *([] if settings['single_category'] else ['judges may serve both Beta and Infinity']),
        'exceptions allowed' if settings['relax'] else 'no exceptions allowed'))


def rules_line(settings, scope):
    with st.container(border=True, horizontal=True, horizontal_alignment='distribute', vertical_alignment='center', gap='small',
                      key='prism_matching_rules'):
        st.markdown('**Rules** · ' + rules_text(settings), width='content')
        st.button('Change in Settings', icon=':material/settings:', type='tertiary', key=scope + ':edit_rules',
                  on_click=select_view, args=('Settings',))


@st.cache_data(max_entries=4, show_spinner=False)
def preflight_checks(cohort_id, revision, _data):
    """Capacity checks for one roster revision; the revision makes the cache key safe."""
    if not _data['startups']:
        return {'coverage': [], 'roles': [], 'areas': [], 'edges': []}
    edges = model.mandatory_candidates(_data) if _data['judges'] else []
    return {'coverage': model.coverage(_data), 'roles': model.role_capacity(_data),
            'areas': model.area_capacity(_data, edges), 'edges': edges}


def role_meters(roles):
    for column, row in zip(st.columns(len(roles), gap='medium'), roles):
        with column, st.container(gap='xxsmall'):
            with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
                st.markdown(f'**{row["role"]}**', width='content')
                st.badge(row['status'], color={'OK': 'green', 'No slack': 'orange', 'Short': 'red'}[row['status']], width='content')
            st.markdown(f'**{row["qualified"]:,}** qualified · {row["needed"]:,} needed')


def area_heatmap(data, checks, scope):
    import pandas as pd

    areas, seats = checks['areas'], model.required_roles(data['settings'])
    with st.container(gap='small'):
        with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
            st.subheader('Eligible judges by startup focus area', width='content')
            st.caption('Select a cell to see the judges and the startups that depend on them', width='content')
        frame = pd.DataFrame([{'Focus area': row['area'], 'Startups': row['startups'],
                               **{role: row[role]['judges'] for role in seats}} for row in areas])
        styles = pd.DataFrame([{'Focus area': '', 'Startups': '', **{role: HEAT[row[role]['status']] for role in seats}}
                               for row in areas])
        event = st.dataframe(frame.style.apply(lambda _: styles, axis=None), hide_index=True, width='stretch',
                             on_select='rerun', selection_mode='single-cell', key=scope + ':heatmap',
                             column_config={role: st.column_config.NumberColumn(role, help=f'Judges who can fill the {role} '
                                            'seat for startups led by this area') for role in seats})
        short = sum(row[role]['status'] == 'Short' for row in areas for role in seats)
        st.caption(f'Red: these judges\' combined capacity is below the number of startups. Orange: under 1.5×. Capacity is '
                   f'shared with other areas, so treat tight cells as risks. {count_label(short, "cell")} short.')
        cells = event.selection.cells if event else []
        if cells and cells[0][1] in seats and cells[0][0] < len(areas):
            row, role = areas[cells[0][0]], cells[0][1]
            cell = row[role]
            judges, startups = model.area_detail(data, row['code'], role, checks['edges'])
            with st.container(border=True, gap='small', key='prism_matching_area_detail'):
                st.markdown(f'**{row["area"]} · {role}**')
                st.caption(f'{count_label(cell["judges"], "eligible judge")} with combined capacity {cell["capacity"]:,} '
                           f'for {count_label(row["startups"], "startup")} ({cell["ratio"]:.1f}×).')
                left, right = st.columns(2, gap='medium')
                with left:
                    table(judges, f'No judge can fill the {role} seat for these startups.')
                with right:
                    table(startups, '')


AREA_SHORT = dict(zip(model.AREAS, ('Carbon', 'Climate', 'Emerging', 'Energy', 'Food & land', 'Buildings', 'Health', 'Materials',
                                    'Transport', 'Mobility', 'Security', 'Water'), strict=True))


def settings_page(store, cohort, scope):
    page_header('Settings', 'Rules for the whole competition. Limits and conflicts for one judge are set in their profile.')
    settings_form(store, cohort, scope)
    clear_card(store, cohort, scope)


@st.fragment(key='matching_settings')
def settings_form(store, cohort, scope):
    """Every matching rule on one page. Changes stay unsaved until Save, in the bar at the bottom of the window."""
    # This form refreshes on its own, so read the roster again: it may have been saved elsewhere since the page opened.
    cohort = next(row for row in store.rosters() if row['id'] == cohort['id'])
    draft = Draft(scope + ':settings', cohort['data']['settings'])
    settings, locked = draft.values, store.locked

    def number(column, name, label, ceiling, help=None, report=''):
        return draft.field(column, 'number_input', label, name, min_value=0, max_value=ceiling, step=1, help=help, disabled=locked,
                           report=report)

    with st.container(border=True, gap='small', key='prism_matching_settings_card_1'):
        st.markdown('**Panels and judge capacity**')
        left, middle, right = st.columns(3)
        number(left, 'minimum', 'Default minimum panels per judge', 99, 'Used for judges without a minimum of their own.')
        number(middle, 'maximum', 'Default maximum panels per judge', 99, 'Used for judges without a maximum of their own.')
        number(right, 'additional', 'Additional judges per startup', 4,
               'The most judges a panel can have on top of its required seats.')
        draft.field(st, 'pills', 'Required seats on every panel', 'required', model.ROLES, selection_mode='multi', disabled=locked,
                    help='Matching fills one seat of each selected type for every startup.')
        draft.field(st, 'toggle', 'Keep each judge within one category, Beta or Infinity', 'single_category', disabled=locked)
    with st.container(border=True, gap='small', key='prism_matching_settings_card_2'):
        st.markdown('**Organisation types**')
        st.caption('The required seat each organisation type can fill. A judge with two types can fill either seat.')
        columns = st.columns(3)
        seat_name = lambda seat: seat or 'Additional seats only'
        for index, name in enumerate(model.EXPERIENCE_ROLES):
            draft.field(columns[index % 3], 'selectbox', name, 'seats.' + name, ('', *model.ROLES), format_func=seat_name,
                        disabled=locked, report=f'Seat for {name}', show=seat_name)
    with st.container(border=True, gap='small', key='prism_matching_settings_card_3'):
        st.markdown('**Match score**')
        st.caption('A judge gets the best score that applies to a startup. Required seats go to suitable matches: judges who '
                   'reach the minimum score below. A weak match is used only where a seat would otherwise stay empty, and its panel is '
                   'marked. Additional judges must be suitable matches.')
        columns = st.columns(5)
        for column, name, label in zip(columns, ('primary', 'mixed', 'secondary'),
                                       ('Primary on both', 'Primary with secondary', 'Secondary on both')):
            number(column, 'scores.' + name, label, 100, report='Match score: ' + label[0].lower() + label[1:])
        number(columns[3], 'threshold', 'Minimum score for a suitable match', 100,
               '**Required assignments:** a strong preference. A judge below this score is used only where a seat would otherwise '
               'stay empty, and the panel is marked as a weak match.\n\n'
               '**Additional assignments:** a minimum score. A judge below it is not added, unless flagged exceptions are allowed '
               'and judge minimums cannot be met without them. A judge who does not need more panels to reach their minimum must '
               'also score above this minimum plus the additional assignment cost.')
        number(columns[4], 'cost', 'Additional assignment cost', 100,
               'How far above the minimum score for a suitable match a judge must score to be added to a panel. Raise it for fewer additional '
               'judges, or lower it for more.\n\n'
               'For example, with a minimum of 55, a cost of 5 adds judges who score above 60. A cost of 50 would need a score '
               'above 105, so nobody is added on match score alone.\n\n'
               'Judges below their minimum number of panels can still be added. Required seats are not affected.')
    with st.container(border=True, gap='small', key='prism_matching_settings_card_4'):
        st.markdown('**Matching between sectors**')
        st.caption('How freely a judge can be matched with a startup from a different sector (focus area).')
        settings['related'], settings['similarity'] = sector_matching(draft.saved, settings, draft.prefix + 'similarity', locked)
        if sector_changes(draft.saved, settings)[0]:
            draft.undo(st, 'similarity', 'related', text=level_name(draft.saved))
    with st.container(border=True, gap='small', key='prism_matching_settings_card_5'):
        st.markdown('**When there are not enough judges**')
        draft.field(st, 'toggle', 'Allow flagged exceptions for additional judges', 'relax', disabled=locked,
                    help='If judge minimums cannot be met, matching relaxes the minimum score for a suitable match first, then one category '
                         'per judge, then the maximum. Each affected assignment is flagged for review.')
    problem = ''
    try:
        model.validate_inputs(cohort['data'] | {'settings': settings})
    except ValueError as exc:
        problem = str(exc)
    drafts = store.list_runs(cohort['id'])

    def compare(before, after):
        rows, also = sector_changes(before, after)
        return draft.rows(before, after) + rows, also

    def save(values):
        store.save_data(cohort, cohort['data'] | {'settings': values})
        return values

    draft.finish('Matching settings', save, problem=problem, compare=compare, locked=locked, defaults=model.default_settings(),
                 unsaved='The draft will be out of date, so run matching again after saving.' if drafts else '',
                 effect='Applies to the next matching run.',
                 note=lambda before, after: 'The current draft used the old rules. Run matching again to use these settings.' if drafts else '',
                 actions=[('Go to Run matching', lambda: select_view('Run matching'))] if drafts else [])


def level_name(settings):
    return model.sector_level(settings) or 'Custom'


def sector_changes(before, after):
    """The sector level as one change, with the pairs that follow from it. Values edited by hand are listed one by one."""
    old, new = (settings['similarity'] if settings['related'] else dict.fromkeys(model.SIMILARITY, 0) for settings in (before, after))
    pairs = [(' and '.join(model.AREAS[code] for code in pair.split('|')), f'{old[pair]:.2f}', f'{new[pair]:.2f}')
             for pair in model.SIMILARITY if old[pair] != new[pair]]
    if not pairs:
        return [], []
    level = [('Sector matching level', level_name(before), level_name(after))] if level_name(before) != level_name(after) else []
    return (level + pairs, []) if level_name(after) == 'Custom' else (level, pairs)


def sector_matching(base, settings, prefix, locked=False):
    """Five levels that fill in the similarity matrix, which can still be edited. Returns the related and similarity settings.

    ``settings`` holds the unsaved values that the page opens with, and ``base`` the saved ones.
    """
    level_key = prefix + ':level'
    shown = settings['similarity'] if settings['related'] else model.level_similarity(model.SAME_SECTOR)
    for pair, value in shown.items():
        st.session_state.setdefault(f'{prefix}:{pair}', float(value))
    st.session_state.setdefault(level_key, model.sector_level(settings))

    # Clearing all data forgets these values while the browser still reports them, which calls both of these once more.
    def fill():
        if chosen := st.session_state.get(level_key):
            for pair, value in model.level_similarity(chosen).items():
                st.session_state[f'{prefix}:{pair}'] = float(value)

    def edited():
        if any(f'{prefix}:{pair}' not in st.session_state for pair in model.SIMILARITY):
            return
        values = {pair: round(st.session_state[f'{prefix}:{pair}'], 2) for pair in model.SIMILARITY}
        st.session_state[level_key] = next((name for name in model.SECTOR_LEVELS if model.level_similarity(name) == values), None)

    level = st.segmented_control('Sector matching level', list(model.SECTOR_LEVELS), key=level_key, required=True, on_change=fill,
                                 label_visibility='collapsed', disabled=locked, width='stretch')
    with st.container(horizontal=True, horizontal_alignment='distribute'):
        st.caption('Most flexible', width='content')
        st.caption('Most strict', width='content')
    if level is None:
        st.markdown('**Custom.** You edited the values below. Choosing a level replaces them.')
    else:
        st.markdown(f'**{level}.** {model.SECTOR_LEVELS[level][0]}')
    if level == 'Any sector':
        st.warning('Judges from a startup\'s own sector get no preference, so most seats can go to judges from other sectors. '
                   'Choose Broad to allow every sector and still prefer the closest ones.', icon=':material/warning:')
    threshold, best = settings['threshold'], settings['scores']['primary']
    values = {pair: round(st.session_state[f'{prefix}:{pair}'], 2) for pair in model.SIMILARITY}
    kinds = {pair: 'good' if round(best * value, 1) >= threshold and value else 'weak' if value else 'never' for pair, value in values.items()}
    count = list(kinds.values()).count
    st.html('<style>' + ''.join(
        ','.join('.st-key-' + re.sub(r'[^a-zA-Z0-9_-]', '-', f'{prefix}:{pair}') + ' :is([data-baseweb="input"], [data-testid="stNumberInputContainer"], input)'
                 for pair in kinds if kinds[pair] == kind) + f'{{background:var(--prism-fit-{kind})}}'
        for kind in ('good', 'weak', 'never') if count(kind)) + '</style>')
    st.html('<div class="prism-fit-legend">' + ''.join(
        f'<span><i style="background:var(--prism-fit-{kind})"></i>{text}: {count(kind)} of {len(kinds)} pairs</span>'
        for kind, text in (('good', 'Can be a suitable match'), ('weak', 'Weak match only'), ('never', 'Never matched'))) + '</div>')
    similarity_matrix(prefix, edited, locked)
    st.caption('The match score is multiplied by these values: 1 counts in full and 0 never matches. Colours show the best possible score, '
               f'with the sector as primary on both profiles, against the minimum of {threshold} for a suitable match. The values behind Broad, Balanced and Close '
               'come from the Task 3 app and should be reviewed by programme experts.')
    if not any(values.values()):
        # Off keeps the stored values, so settings saved before the levels existed are not changed by opening this page.
        return False, base['similarity'] if not base['related'] else model.default_settings()['similarity']
    return True, values


def similarity_matrix(prefix, on_change, locked=False):
    """How close each pair of focus areas is, as one box per pair. Each pair appears once, above the diagonal."""
    codes, widths = list(model.AREAS), [2.6, *[1] * len(model.AREAS)]
    with st.container(gap='xsmall', key='prism_matching_similarity'):
        for cell, code in zip(st.columns(widths, gap='xxsmall', vertical_alignment='bottom')[1:], codes):
            cell.caption(AREA_SHORT[code], text_alignment='center')
        for index, row in enumerate(codes):
            cells = st.columns(widths, gap='xxsmall', vertical_alignment='center')
            cells[0].markdown(model.AREAS[row])
            cells[index + 1].caption('1', text_alignment='center')
            for cell, column in zip(cells[index + 2:], codes[index + 1:]):
                pair = model.area_pair(row, column)
                cell.number_input(
                    f'Similarity of {model.AREAS[row]} and {model.AREAS[column]}', min_value=0.0, max_value=1.0, step=0.05, format='%.2f',
                    key=f'{prefix}:{pair}', on_change=on_change, label_visibility='collapsed', disabled=locked)


def clear_card(store, cohort, scope):
    data, drafts = cohort['data'], store.list_runs(cohort['id'])
    with st.container(border=True, horizontal=True, horizontal_alignment='distribute', vertical_alignment='center', gap='small', key='prism_matching_settings_card_6'):
        with st.container(gap='xxsmall', width='stretch'):
            st.markdown('**Start a new cycle**')
            st.caption('Deletes every startup, judge, conflict and draft, including approved panels. These settings stay.')
        if st.button('Clear all data', icon=':material/delete:', key='remove_matching_cycle',
                     disabled=store.locked or not (data['startups'] or data['judges'] or drafts)):
            st.dialog('Clear all matching data?')(clear_body)(store, cohort, scope, len(drafts))


def clear_body(store, cohort, scope, drafts):
    data, run = cohort['data'], store.last_complete(cohort['id'])
    approved = len(run['result']['approved']) if run else 0
    st.markdown(f'This deletes **{count_label(len(data["startups"]), "startup")}**, **{count_label(len(data["judges"]), "judge")}** '
                f'and **{count_label(drafts, "draft")}**'
                + (f', including **{count_label(approved, "approved panel")}** in the latest draft' if approved else '')
                + '. It cannot be undone.')
    st.caption('Save copies first if you need them.')
    with st.container(horizontal=True, gap='small'):
        if data['startups'] or data['judges']:
            st.download_button('Profiles and conflicts (Excel)', model.inputs_xlsx(data), f'matching-inputs-{local():%Y%m%d-%H%M}.xlsx',
                               'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', on_click='ignore',
                               icon=':material/download:', key=scope + ':clear:inputs')
        if approved:
            st.download_button('Approved panels (CSV)', approved_export(run), f'prism-matching-{run["id"][:8]}.csv', 'text/csv',
                               on_click='ignore', icon=':material/download:', key=scope + ':clear:panels')
    ready = st.checkbox('I have the copies I need', key=f'{scope}:clear:ready:{cohort["revision"]}')
    with st.container(horizontal=True, gap='small', key='prism_matching_popup_actions'):
        if st.button('Delete everything', icon=':material/delete:', key='remove_matching_cycle_confirm', disabled=not ready):
            try:
                store.clear(cohort)
            except ValueError as exc:
                st.error(str(exc))
            else:
                for key in [key for key in st.session_state if str(key).startswith(scope)]:
                    del st.session_state[key]
                close_panel()
                finish('All matching data was cleared.')
        if st.button('Cancel', key=scope + ':clear:cancel'):
            st.rerun()


def use_latest(scope):
    """Follow the newest draft again after an older one was picked on Overview."""
    for key in (':draft', ':draft_picker'):
        st.session_state.pop(scope + key, None)


def pick_draft(scope):
    st.session_state[scope + ':draft'] = st.session_state[scope + ':draft_picker']


def chosen_run(store, cohort, scope):
    """The draft every tab shows: the newest one unless an older draft was picked on Overview."""
    choices = {row['id']: row for row in store.list_runs(cohort['id'])}
    if not choices:
        return None, choices
    key = st.session_state.get(scope + ':draft')
    return store.get_run(key if key in choices else next(iter(choices))), choices


def select_run(store, cohort, scope):
    """The draft in use, with a notice only when it is older than the newest or no longer matches the inputs."""
    run, choices = chosen_run(store, cohort, scope)
    if run is None:
        with st.container(border=True, gap='small'):
            st.markdown('**No draft yet**')
            st.caption('Run matching to create the first draft of panels.')
            st.button('Go to Run matching', on_click=select_view, args=('Run matching',), icon=':material/arrow_forward:')
        return None
    if run['id'] != next(iter(choices)):
        with status_line('orange', ':material/history:', 'You are viewing an older draft',
                         f'Draft from {run_time(run["created_at"])}. Newer drafts are available.'):
            st.button('Use latest draft', on_click=use_latest, args=(scope,), key=scope + ':use_latest')
    elif run['input_revision'] != cohort['revision']:
        kept = len(run['result']['approved'])
        with status_line('orange', ':material/refresh:', 'Profiles or rules changed after this draft',
                         'Run matching again to review current assignments.'
                         + (f' Its {count_label(kept, "approved panel")} will be kept where they still fit.' if kept else '')):
            st.button('Go to Run matching', on_click=select_view, args=('Run matching',), icon=':material/arrow_forward:')
    return run


def open_queue(scope, run_id, queue='All panels'):
    for name in ('category', 'area', 'search', 'pick'):  # So the list shows every panel that was counted.
        st.session_state.pop(f'{scope}:{run_id}:{name}', None)
    st.session_state[f'{scope}:{run_id}:queue'] = queue
    close_panel()
    select_view('Panels')


def show_statistics(run, scope):
    from prism import matching_statistics_ui

    def open_panels(label, ids):
        open_queue(scope, run['id'])
        st.session_state[f'{scope}:{run["id"]}:pick'] = {'label': label, 'ids': ids}

    def open_judges(label, ids):
        prefix = f'{scope}:{run["id"]}:workloads'
        for name in ('type', 'category', 'status'):  # So the list shows every judge that was counted.
            st.session_state.pop(f'{prefix}:{name}', None)
        st.session_state[prefix + ':pick'] = {'label': label, 'ids': ids}
        select_view('Judge workloads')

    def open_area(area):
        open_queue(scope, run['id'])
        st.session_state[f'{scope}:{run["id"]}:area'] = area

    matching_statistics_ui.render(run, f'{scope}:{run["id"]}:statistics', open_panels, open_judges,
                                  lambda: open_queue(scope, run['id'], 'Weak match'), open_area)


def picked(prefix, rows, id_field):
    """Only the rows behind a bar chosen in Statistics, with a note saying so and a way back to all of them."""
    key = prefix + ':pick'
    if not (pick := st.session_state.get(key)):
        return rows, ''
    with st.container(horizontal=True, vertical_alignment='center', gap='small'):
        st.markdown(f':blue-badge[:material/bar_chart: {pick["label"]}]', width='content')
        st.button('Show all', icon=':material/close:', type='tertiary', key=key + ':clear', on_click=st.session_state.pop, args=(key, None))
    ids = set(pick['ids'])
    return [row for row in rows if row[id_field] in ids], pick['label']


def review_latest(scope, run_id):
    use_latest(scope)
    open_queue(scope, run_id)


def open_workloads(scope, run_id):
    prefix = f'{scope}:{run_id}:workloads'
    st.session_state.pop(prefix + ':pick', None)
    st.session_state.update({prefix + ':type': 'All', prefix + ':category': 'All categories', prefix + ':status': 'Needs attention'})
    select_view('Judge workloads')


def overview(store, cohort, scope):
    data = cohort['data']
    actions = page_header('Overview', 'Where matching stands and what to do next.')
    run, choices = chosen_run(store, cohort, scope)
    if len(choices) > 1:
        newest = next(iter(choices))
        st.session_state[scope + ':draft_picker'] = run['id']
        with actions, st.popover(f'Draft: {run_time(run["created_at"])}', icon=':material/history:'):
            st.selectbox('Draft shown in every tab', list(choices),
                         key=scope + ':draft_picker', on_change=pick_draft, args=(scope,),
                         format_func=lambda key: run_time(choices[key]['created_at']) + (' · latest' if key == newest else ''))
    checks, quick = preflight_checks(cohort['id'], cohort['revision'], data), store.checked(cohort)
    missing = [(row['Startup'], role) for row in checks['coverage'] for role in model.required_roles(data['settings']) if row[role] == 0]
    older = run is not None and run['id'] != next(iter(choices))
    current = run if run and run['input_revision'] == cohort['revision'] else None
    board = model.panel_board(run, current is not None) if run else []
    run_id = run['id'] if run else None
    judge_gaps = (open_profiles, (scope, 'Judges', None, 'Needs attention'))
    targets = {
        'startups': ('Upload startups', open_profiles, (scope, 'Startups')),
        'judges': ('Upload judges', open_profiles, (scope, 'Judges')),
        'types': ('Review judges', *judge_gaps),
        'latest': ('Use latest draft', use_latest, (scope,)),
        'run': ('Go to Run matching', select_view, ('Run matching',)),
        'ready': ('Review panels', open_queue, (scope, run_id, 'Ready to approve')),
        'attention': ('Review panels', open_queue, (scope, run_id, 'Needs attention')),
        'weak': ('Review panels', open_queue, (scope, run_id, 'Weak match')),
        'loads': ('Review judges', open_workloads, (scope, run_id)),
    }
    step, color, icon, title, text = next_step(data, run, older, current, missing, checks['roles'], board, quick)
    with status_line(color, icon, title, text):
        if step == 'done':
            st.download_button('Download approved panels (CSV)', approved_export(run), f'prism-matching-{run_id[:8]}.csv',
                               'text/csv', type='primary', icon=':material/download:', on_click='ignore', key=scope + ':next_step')
        else:
            label, action, args = targets[step]
            st.button(label, type='primary', icon=':material/arrow_forward:', key=scope + ':next_step',
                      on_click=action, args=args)
    if not data['startups'] and not data['judges']:
        return
    progress_cards(data, run, scope)
    left, right = st.columns(2, gap='small')
    with left, st.container(border=True, gap='small', height='stretch', key='prism_matching_attention'):
        st.markdown('**Needs attention**')
        # The headline already names its own problem, so it is not repeated here.
        items = [item for item in attention_items(data, checks['roles'], missing, current, board, quick) if item[0] != title]
        for index, (message, target) in enumerate(items):
            _, action, args = targets[target]
            st.button(message, type='tertiary', icon=':material/arrow_forward:', key=f'{scope}:attention:{index}',
                      on_click=action, args=args)
        if not items:
            st.caption('Nothing needs attention.' if color in ('green', 'blue') else 'Nothing else needs attention.')
    with right, st.container(border=True, gap='small', height='stretch', key='prism_matching_draft'):
        draft_card(run, older, current is not None)


def next_step(data, run, older, current, missing, roles, board, quick=None):
    """The single most useful thing to do now: (step, colour, icon, title, text)."""
    if not data['startups']:
        return ('startups', 'gray', ':material/upload:', 'Upload the startup registration export',
                'Matching needs both startups and judges. You can also add profiles one by one in Inputs.')
    if not data['judges']:
        return ('judges', 'gray', ':material/upload:', 'Upload the judge registration export',
                f'{count_label(len(data["startups"]), "startup")} loaded. Matching also needs judges.')
    if older:
        return ('latest', 'orange', ':material/history:', 'You are viewing an older draft',
                f'Draft from {run_time(run["created_at"])}. Panels and Judge workloads show this draft too.')
    if not (current and current['result']['status'] == 'ready'):
        color, icon, title, text = run_status(run, current, missing, roles, quick)
        if color == 'green':
            title = 'Ready to run matching'
        return ('run' if any(row['qualified'] for row in roles) else 'types', color, icon, title,
                text.replace(' See Check details.', ''))
    counts = {status: sum(row['status'] == status for row in board) for status in STATUS_COLORS}
    if ready := counts['Ready to approve']:
        return ('ready', 'blue', ':material/fact_check:', f'{count_label(ready, "panel")} ready to approve',
                f'{counts["Approved"]:,} of {count_label(len(board), "panel")} approved so far.')
    if attention := counts['Needs attention']:
        return ('attention', 'orange', ':material/warning:', f'{count_label(attention, "panel")} with exceptions to review',
                'Check each flagged exception before approving the panel.')
    return 'done', 'green', ':material/check:', 'All panels are approved', 'Download the approved panels to share them.'


def attention_items(data, roles, missing, current, board, quick=None):
    """Problems to look at, as (message, target). Draft problems are listed only while the draft matches the inputs."""
    ready = current is not None and current['result']['status'] == 'ready'
    items = []
    if limited := sum(bool(model.judge_issues(judge, data['settings'])) for judge in data['judges']):
        items.append((f'{count_label(limited, "judge")} can fill additional seats only', 'types'))
    if not data['startups'] or not data['judges']:
        return items
    if missing:
        items.append((f'{count_label(len(missing), "required seat")} without an eligible judge', 'run'))
    known = quick['status'] if quick else ''
    if known == 'short':
        items.append((f'{count_label(quick["missing"], "required seat")} cannot be filled', 'run'))
    elif known != 'ok' and current is None and (short := [row['role'] for row in roles if row['status'] == 'Short']):
        items.append((f'Not enough judges for {name_list(short)}', 'run'))
    if tight := [row['role'] for row in roles if row['status'] == 'No slack']:
        items.append((f'No slack for {name_list(tight)}: one withdrawal could leave a gap', 'run'))
    if ready:
        waiting = {row['startup_id'] for row in board if row['status'] != 'Approved'}
        reopened = {row['startup_id'] for row in (current['result'].get('carried') or {}).get('reopened', [])}
        for count, noun, text, target in (
                (sum(row['status'] == 'Needs attention' for row in board), 'panel', 'with exceptions to review', 'attention'),
                (len(reopened & waiting), 'reopened approval', 'to review again', 'ready'),
                (sum(row['weak_fit'] and row['startup_id'] in waiting for row in board), 'unapproved panel', 'with a weak match', 'weak'),
                (outside_limits(current), 'judge', 'outside their panel limits', 'loads')):
            if count:
                items.append((f'{count_label(count, noun)} {text}', target))
    return items


def outside_limits(run):
    return sum(row['Status'] in ('Below minimum', 'Above maximum')
               for row in model.workloads(run['inputs'], run['result']['edges']))


def progress_cards(data, run, scope):
    able = sum(bool(model.judge_roles(judge, data['settings'])) for judge in data['judges'])
    groups = ' · '.join(f'{sum(row["revenue_group"] == group for row in data["startups"]):,} {model.category(group)}'
                        for group in model.GROUPS)
    cards = [('Startups', f'{len(data["startups"]):,}', groups, None, open_profiles, (scope, 'Startups')),
             ('Judges', f'{len(data["judges"]):,}', f'{able:,} can fill required seats', None, open_profiles, (scope, 'Judges'))]
    if run and run['result']['edges']:
        approved, total = len(run['result']['approved']), len(run['inputs']['startups'])
        loads = [row['Assigned'] for row in model.workloads(run['inputs'], run['result']['edges'])]
        seated, outside = [load for load in loads if load], outside_limits(run)
        cards += [('Panels approved', f'{approved:,} of {total:,}', None, approved / total, open_queue, (scope, run['id'])),
                  ('Judge workloads', f'{sum(seated) / len(seated):.1f} panels',
                   f'Average for {len(seated):,} of {count_label(len(loads), "judge")} · '
                   + (f'{outside:,} outside limits' if outside else 'all within limits'), None, select_view, ('Judge workloads',))]
    else:
        note = 'Matching produced no panels' if run else 'No draft yet'
        cards += [('Panels approved', '—', note, None, select_view, ('Panels',)),
                  ('Judge workloads', '—', note, None, select_view, ('Judge workloads',))]
    for index, (column, (label, value, note, share, action, args)) in enumerate(zip(st.columns(4, gap='small'), cards)):
        with column, st.container(border=True, gap='xxsmall', height='stretch', key=f'prism_matching_card_{index}'):
            st.button(label, type='tertiary', icon=':material/arrow_forward:', key=f'{scope}:card:{index}', on_click=action, args=args)
            st.markdown(f'### {value}')
            if share is not None:
                st.progress(share)
            if note:
                st.caption(note)


def draft_card(run, older, current):
    with st.container(horizontal=True, vertical_alignment='center', gap='small'):
        st.markdown('**Draft in use**' if older else '**Latest draft**', width='content')
        if run:
            complete = run['result']['status'] == 'ready'
            st.badge('Older draft' if older else 'Out of date' if not current else 'Up to date' if complete else 'Incomplete',
                     width='content', color='green' if current and complete and not older else 'orange')
    if run is None:
        st.caption('No draft yet. Run matching creates the first one.')
        return
    result = run['result']
    st.markdown(' · '.join([run_time(run['created_at']), *(result_parts(run) if result['edges'] else ['no panels produced'])]))
    if result.get('error') and not result['shortages']:
        st.caption(escape(model.rule_text(result['error'])))
    elif result['status'] == 'ready' and result.get('time_limited'):
        st.caption(TIME_LIMITED)
    st.caption('Rules used: ' + rules_text(run['inputs']['settings']))
    carried = result.get('carried')
    if carried and result['status'] == 'blocked':
        st.caption('Panels approved in earlier drafts are not lost. You can keep them in the next run.')
    elif carried:
        with st.container(horizontal=True, vertical_alignment='center', gap='small'):
            changed = carried['changed_panels']
            st.markdown(f'Since the previous draft: {count_label(len(carried["kept"]), "approved panel")} kept · '
                        + (f'{count_label(len(changed), "other panel")} changed' if changed else 'no other panel changed'), width='content')
            if (changed or carried['reopened'] or carried['load_changes']) and st.button(
                    'See changes', type='tertiary', key=f'prism_matching_changes:{run["id"]}'):
                st.dialog('Changes since the previous draft', width='large')(draft_changes)(run, carried)


def result_parts(run):
    """What a draft achieved; workload limits are named only when a judge is outside them."""
    edges, threshold = run['result']['edges'], run['inputs']['settings']['threshold']
    weak = sum(edge['total_score'] < threshold for edge in edges if edge['assignment_type'] == 'MANDATORY')
    flagged = sum(bool(edge.get('rule_violation')) for edge in edges)
    parts = [f'{count_label(len(edges), "seat")} filled',
             f'average match score {sum(edge["total_score"] for edge in edges) / len(edges):.0f}',
             (f'{weak:,} weak {"match" if weak == 1 else "matches"} in required seats' if weak
              else 'every required seat has a suitable match'),
             count_label(flagged, 'rule exception') if flagged else 'no rule exceptions']
    if outside := outside_limits(run):
        parts.append(f'{count_label(outside, "judge")} outside their limits')
    return parts


def open_panel(startup_id):
    st.session_state[OPEN] = startup_id


def close_panel():
    st.session_state.pop(OPEN, None)


def name_list(names, limit=4):
    if len(names) <= limit:
        return ', '.join(names[:-1]) + (' and ' if len(names) > 1 else '') + names[-1]
    return ', '.join(names[:limit]) + f' and {len(names) - limit:,} more'


def board_rows(rows, open_id, settings):
    compact = open_id is not None
    records = []
    for row in rows:
        record = {'id': row['startup_id'], 'name': row['startup_name'], 'status': row['status'],
                  'judges': judge_chips(row, settings['threshold'], model.required_roles(settings)), 'lowest_fit': '' if row['lowest_fit'] is None else f'{row["lowest_fit"]:g}',
                  '_links': {}, '_tooltips': {'status': row['blocker'] or ' · '.join(row['reasons']),
                                              'judges': ' · '.join(f'{role}: {edge["judge_name"]} ({edge["total_score"]:g})'
                                                                   for role, edge in row['required'].items())}}
        if not compact:
            record |= {'revenue_group': model.category(row['revenue_group']), 'primary_focus_area': row['primary_focus_area'],
                       'additional': len(row['additional']), 'notes': ' · '.join(row['reasons'])}
        records.append(record | {'_highlighted': row['startup_id'] == open_id})
    return records


def review(store, cohort, run, actor, scope, actions):
    result = run['result']
    current = run['input_revision'] == cohort['revision']
    if result['status'] == 'blocked':
        st.warning('Matching ran out of time before it found a complete draft. One may still exist.' if result.get('time_limited')
                   else 'Required judging roles could not all be filled. See Overview for the shortage.')
    elif result['status'] == 'mandatory only':
        st.warning('Required judges were assigned, but the additional assignments could not meet judge workload rules.')
    if result.get('mode') and result['mode'] != 'strict':
        st.warning('Some additional assignments have exceptions. Review each flag before approving its panel.')
    prefix = scope + ':' + run['id']
    board = model.panel_board(run, current)
    by_id = {row['startup_id']: row for row in board}
    listed, pick = picked(prefix, board, 'startup_id')
    # Category and focus area are applied first, so the counts on the review queue follow them.
    category, area = st.session_state.get(prefix + ':category'), st.session_state.get(prefix + ':area')
    in_scope = [row for row in listed if category in (None, row['revenue_group']) and area in (None, row['primary_focus_area'])]

    def in_queue(row, name):
        return name == 'All panels' or (row['weak_fit'] if name == 'Weak match' else row['status'] == name)

    counts = {name: sum(in_queue(row, name) for row in in_scope) for name in FILTERS}
    # A filter for problems appears only when there is one to list.
    filters = [name for name in FILTERS if name not in ('Needs attention', 'Weak match') or any(in_queue(row, name) for row in board)]
    if st.session_state.get(prefix + ':queue') not in filters:
        st.session_state[prefix + ':queue'] = 'All panels'
    with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center', gap='small'):
        queue = st.segmented_control('Review queue', filters, required=True, key=prefix + ':queue',
                                     label_visibility='collapsed', format_func=lambda name: f'{name} ({counts[name]:,})')
        layout = st.segmented_control('Layout', ('List', 'Matrix'), default='List', required=True, key=scope + ':layout',
                                      persist_state='session', label_visibility='collapsed',
                                      format_func=lambda name: {'List': ':material/view_list: List',
                                                                'Matrix': ':material/grid_on: Matrix'}[name])
    with st.container(horizontal=True, vertical_alignment='center', gap='small', key='filters-matching-panels'):
        query = st.text_input('Search panels', type='search', key=prefix + ':search', placeholder='Search startup, judge or focus area',
                              icon=':material/search:', width='stretch', label_visibility='collapsed', persist_state='session')
        st.selectbox('Category', list(model.GROUPS), index=None, key=prefix + ':category', persist_state='session', width=160,
                     format_func=model.category, placeholder='All categories', label_visibility='collapsed')
        st.selectbox('Primary focus area', list(model.AREAS.values()), index=None, key=prefix + ':area', persist_state='session',
                     width=230, placeholder='All primary focus areas', label_visibility='collapsed')
    terms = query.casefold().split()
    visible = [row for row in in_scope if in_queue(row, queue)
               and all(term in row['search'] for term in terms)]
    visible_ids = [row['startup_id'] for row in visible]
    open_id = st.session_state.get(OPEN)
    if open_id not in by_id:
        open_id = None
        close_panel()

    selection_key, generation_key = prefix + ':selected', prefix + ':board_generation'
    selected = [key for key in st.session_state.get(selection_key, []) if key in visible_ids]
    with actions:
        if result['approved'] and current:
            st.download_button(f'Download {count_label(len(result["approved"]), "approved panel")} (CSV)', approved_export(run),
                               f'prism-matching-{run["id"][:8]}.csv', 'text/csv', on_click='ignore', icon=':material/download:',
                               key=prefix + ':download')
        if open_id is None and (pending := [row for row in visible if row['status'] != 'Approved']):
            st.button('Start reviewing', icon=':material/play_arrow:', key=prefix + ':start',
                      on_click=open_panel, args=(pending[0]['startup_id'],), help='Open the first panel in this view that is not yet approved.')

    def review_panel(identifier):
        open_panel(identifier)
        st.rerun()

    def open_row(identifier):
        profile_dialog('startups', identifier, cohort['data'], run, ('Review panel', ':material/fact_check:', review_panel))

    if open_id:
        left, right = st.columns([3, 2], gap='medium')
    else:
        left, right = st.container(), None
    with left:
        if visible and layout == 'Matrix':
            matrix_view(visible, run, cohort['data'], f'{prefix}:{queue}:{query}:{category}:{area}:{pick}', open_row)
        elif visible:
            compact = open_id is not None
            headings = [('Startup', 'name'), ('Status', 'status'), ('Required judges · match', 'judges')] + ([] if compact else [
                ('Category', 'revenue_group'), ('Primary focus area', 'primary_focus_area'), ('Additional', 'additional'),
                ('Lowest match score', 'lowest_fit'), ('Notes', 'notes')])
            render_table(board_rows(visible, open_id, run['inputs']['settings']), headings, key=f'{prefix}:board:{st.session_state.get(generation_key, 0)}',
                         selected=selected, label='Panels', on_row_open=review_panel, open_on_click=True,
                         on_selection=lambda ids: st.session_state.update({selection_key: ids}),
                         selection_fragments=('matching_panel_actions',))
            st.caption(fit_key(run['inputs']['settings']['threshold']) + ' Click a row to review its panel; tick rows to approve '
                       'several at once.')
        else:
            st.info('No panels match this view.' if board else 'This run has no panels.')
    if right is not None:
        with right:
            panel_sheet(store, run, actor, by_id[open_id], visible_ids, prefix, current, cohort['data'])
    if visible and layout == 'List':
        panel_actions(store, run, actor, by_id, visible_ids, prefix, selection_key, generation_key, current)


@st.fragment(key='matching_panel_actions')
def panel_actions(store, run, actor, by_id, visible_ids, prefix, selection_key, generation_key, current):
    """The bar under the panel list. Ticking a row reruns only this bar, so the list stays as it is."""
    selected = [key for key in st.session_state.get(selection_key, []) if key in visible_ids]
    eligible = [key for key in selected if by_id[key]['status'] == 'Ready to approve']
    with st.bottom.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
        st.caption(f'{len(visible_ids):,} of {count_label(len(by_id), "panel")} shown · {len(selected):,} selected')
        with st.container(horizontal=True, horizontal_alignment='right', gap='xsmall', width='content'):
            if st.button('Review panel', icon=':material/fact_check:', disabled=len(selected) != 1, key=prefix + ':review_selected',
                         help='Tick one panel to check its judges beside the list.'):
                open_panel(selected[0])
                st.rerun()
            if st.button(f'Approve ({len(eligible)})' if selected else 'Approve', type='primary', icon=':material/done_all:',
                         disabled=store.locked or not eligible or not current, key=prefix + ':bulk',
                         help='Approve the ticked panels that are ready. Panels that need attention are skipped.'):
                st.dialog(f'Approve {count_label(len(eligible), "panel")}?')(approve_body)(
                    store, run, actor, by_id, selected, eligible, selection_key, generation_key)


def approve_body(store, run, actor, by_id, selected, eligible, selection_key, generation_key):
    already = sum(by_id[key]['status'] == 'Approved' for key in selected)
    attention = len(selected) - len(eligible) - already
    skipped = [f'{count:,} {text}' for count, text in ((already, 'already approved'), (attention, 'that need attention')) if count]
    st.markdown(name_list([by_id[key]['startup_name'] for key in eligible]) + '.')
    st.caption('Each approval is recorded under your name and can be reopened later.'
               + (' Skipping ' + ' and '.join(skipped) + '.' if skipped else ''))
    with st.container(horizontal=True, gap='small', key='prism_matching_popup_actions'):
        if st.button(f'Approve {count_label(len(eligible), "panel")}', type='primary', key=selection_key + ':bulk_confirm'):
            store.approve_many(run, eligible, actor)
            st.session_state[selection_key] = []
            st.session_state[generation_key] = st.session_state.get(generation_key, 0) + 1
            finish(f'{count_label(len(eligible), "panel")} approved.')
        if st.button('Cancel', key=selection_key + ':bulk_cancel'):
            st.rerun()


@st.fragment
def matrix_view(visible, run, data, signature, open_row):
    """Every panel in one grid, one column per required role and one per additional seat."""
    threshold = run['inputs']['settings']['threshold']
    seats = model.required_roles(run['inputs']['settings'])
    columns, shown, ids = model.panel_matrix(visible, threshold, seats)
    extra = [column for column in columns if column.startswith('Additional')]
    frame = pd.DataFrame(shown, columns=columns)
    style = frame.style.set_properties(subset=['Startup'], **{'font-weight': '600'})
    for role in seats:
        style = style.set_properties(subset=[role], **{'background-color': tint(role)})
    if extra:
        style = style.set_properties(subset=extra, **{'background-color': tint('Additional')})
    red, green = ('#ffb4ab', '#83d9b5') if is_dark() else ('#b42318', '#15803d')
    style = style.map(lambda value: f'color: {red}; font-style: italic' if value == 'Unfilled' else '',
                      subset=list(seats))
    style = style.map(lambda value: f'color: {green}; font-weight: 600' if value == 'Approved' else '', subset=['Status'])
    key = 'prism_matching_matrix_' + sha256(signature.encode('utf-8')).hexdigest()[:10]
    event = st.dataframe(style, hide_index=True, width='stretch', height=min(640, 40 + 36 * len(frame)), row_height=36,
                         key=key, on_select='rerun', selection_mode='single-cell',
                         column_config={'Startup': st.column_config.TextColumn('Startup', width='medium', pinned=True),
                                        'Status': None,  # Hidden until shown from the table's column menu.
                                        **{column: st.column_config.TextColumn(column, width='medium')
                                           for column in (*seats, *extra)}})
    with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
        st.caption(f'Cells show judge · match score. 🔴 weak match, below {threshold} · 🚨 rule exception. Select a startup or '
                   'judge to open their profile.')
        clean = [{column: re.sub(r'^(🔴|🚨) ', '', str(value)) for column, value in row.items()} for row in shown]
        st.download_button('Matrix (CSV)', model.csv_bytes(columns, clean), f'prism-panel-matrix-{run["id"][:8]}.csv',
                           'text/csv', on_click='ignore', icon=':material/download:', key=key + ':download', type='tertiary')
    if not event.selection.cells:
        return
    row_index, column = event.selection.cells[-1]
    if not 0 <= row_index < len(ids) or not (identifier := ids[row_index].get(column)):
        return
    startup = column in ('Startup', 'Status')
    if not opened_cell(event, key, shown[row_index]['Startup'] if startup else clean[row_index][column].split(' · ')[0]):
        return
    if startup:
        open_row(identifier)
    else:
        profile_dialog('judges', identifier, data, run)


def opened_cell(event, key, name):
    """Whether to open the cell selected in a table: right after the click, or from the button that reopens it.

    The grid keeps a clicked cell selected and reports nothing when it is clicked again, hence the button.
    """
    cell = tuple(event.selection.cells[-1])
    fresh = st.session_state.get(key + ':opened') != cell
    st.session_state[key + ':opened'] = cell
    again = st.button(f'Open {name}', icon=':material/badge:', type='tertiary', key=key + ':reopen')
    return fresh or again


def draft_changes(run, carried):
    names = {row['startup_id']: row['startup_name'] for row in run['inputs']['startups']}
    reopened, changed, moved = (carried[key] for key in ('reopened', 'changed_panels', 'load_changes'))
    if reopened:
        st.markdown('**Reopened approvals**')
        table([{'Startup': row['startup_name'], 'Why it was reopened': row['reason']} for row in reopened], '',
              key=f'redraft_reopened:{run["id"]}', label='Reopened approvals')
    if changed:
        st.markdown('**Panels that changed**')
        st.caption(name_list([names.get(key, key) for key in changed], limit=12))
    if moved:
        st.markdown('**Workload changes**')
        table([{'Judge': row['judge_name'], 'Before': row['before'], 'After': row['after'],
                'Change': f'{row["after"] - row["before"]:+d}'} for row in moved], '',
              key=f'redraft_loads:{run["id"]}', label='Workload changes')


def next_pending(startup_id, order, statuses):
    if startup_id in order:
        index = order.index(startup_id)
        order = order[index + 1:] + order[:index]
    return next((key for key in order if key != startup_id and statuses[key] != 'Approved'), None)


def panel_sheet(store, run, actor, row, order, prefix, current, data):
    result = run['result']
    approved = result['approved']
    startup_id = row['startup_id']
    statuses = {key: 'Approved' if key in approved else '' for key in order}
    index = order.index(startup_id) if startup_id in order else 0
    with st.container(border=True, gap='small', key='prism_matching_panel_sheet'):
        with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
            with st.container(gap='xxsmall', width='content'):
                st.caption(f'Panel {index + 1:,} of {len(order):,} in this view' if startup_id in order else 'Panel')
                st.subheader(row['startup_name'], width='content')
            with st.container(horizontal=True, width='content', gap='xsmall'):
                if st.button('Profile', icon=':material/badge:', key=prefix + ':profile', type='tertiary',
                             help='Open the startup profile'):
                    profile_dialog('startups', startup_id, data, run)
                st.button('Close', icon=':material/close:', key=prefix + ':close', on_click=close_panel, type='tertiary')
        with st.container(horizontal=True, vertical_alignment='center', gap='xsmall'):
            st.badge(row['status'], color=STATUS_COLORS[row['status']])
            labels(model.category(row['revenue_group']))
            if row['weak_fit']:
                st.badge('Weak match', color='orange', icon=':material/warning:')
        st.caption(row['primary_focus_area'] + (f' · {row["secondary_focus_area"]}' if row['secondary_focus_area'] else ''))
        reopened = next((item for item in result.get('carried', {}).get('reopened', []) if item['startup_id'] == startup_id), None)
        if startup_id in approved and (source := approved[startup_id].get('kept_from')):
            st.caption(f'Approval kept from draft {source[:6]}.')
        elif reopened and startup_id not in approved:
            st.info('Approval reopened by the new draft. ' + reopened['reason'] + '.', icon=':material/undo:')
        if startup_id not in approved:
            if row['blocker']:
                st.info('Approval blocked. ' + row['blocker'])
            elif row['flagged']:
                st.warning('Review the flagged assignments and record a reason to approve this panel.')
            elif row['weak_fit']:
                st.caption(':orange[A required judge is a weak match. This is allowed where no suitable match was free, but check it.]')
        can_replace = not store.locked and not row['blocker'] and startup_id not in approved and result.get('mode') == 'strict'
        with st.container(height=420, border=False):
            assignments(store, run, actor, [*row['required'].values(), *row['additional']], prefix + ':panel:' + startup_id,
                        can_replace, data)
        if startup_id in approved and (note := approved[startup_id]['note']):
            st.caption('Exception approval reason')
            st.text(note)
        reason = ''
        if startup_id not in approved and not row['blocker'] and row['flagged']:
            reason = st.text_area('Reason for approving these exceptions', key=prefix + ':note:' + startup_id)
        following = next_pending(startup_id, order, statuses)
        with st.container(horizontal=True, vertical_alignment='center', gap='small', key='prism_matching_panel_actions'):
            if startup_id in approved:
                if st.button('Reopen panel', disabled=store.locked or not current, key=prefix + ':reopen', icon=':material/undo:'):
                    store.reopen(run, startup_id, actor)
                    finish('Panel reopened.')
            elif not row['blocker']:
                blocked = store.locked or (row['flagged'] and not reason.strip())
                approve_next = following and st.button('Approve & next', type='primary', icon=':material/check:', shortcut='A',
                                                       disabled=blocked, key=prefix + ':approve_next:' + startup_id)
                approve = st.button('Approve panel', type='secondary' if following else 'primary', icon=':material/check:',
                                    disabled=blocked, key=prefix + ':approve:' + startup_id,
                                    shortcut=None if following else 'A')
                if approve_next or approve:
                    store.approve(run, startup_id, actor, reason)
                    if approve_next:
                        open_panel(following)
                    finish('Panel approved.' + (' Showing the next panel.' if approve_next else ''))
            if len(order) > 1 and startup_id in order:
                st.button('Previous', icon=':material/chevron_left:', key=prefix + ':previous', disabled=index == 0, shortcut='K',
                          on_click=open_panel, args=(order[max(index - 1, 0)],), type='tertiary')
                st.button('Next', icon=':material/chevron_right:', key=prefix + ':next', disabled=index == len(order) - 1,
                          shortcut='J', on_click=open_panel, args=(order[min(index + 1, len(order) - 1)],), type='tertiary')
        st.caption('Keyboard: A approves · J next · K previous')
        if events := [event for event in result['history'] if event['startup_id'] == startup_id]:
            with st.expander('Review history'):
                table(events, '')


def assignments(store, run, actor, edges, prefix, can_replace, data):
    required = {edge['panel_role']: edge for edge in edges if edge['assignment_type'] == 'MANDATORY'}
    additional = [edge for edge in edges if edge['assignment_type'] == 'ADDITIONAL']
    for title, slots in (('Required judges', [(role, required.get(role)) for role in model.required_roles(run['inputs']['settings'])]),
                         ('Additional judges', [('Additional', edge) for edge in additional])):
        with st.container(border=True, gap='small'):
            st.markdown(f'**{title}**')
            if not slots:
                st.caption('No additional judges assigned.')
            for role, edge in slots:
                if edge is None:
                    with st.container(horizontal=True, vertical_alignment='center', gap='xsmall'):
                        labels(role)
                        st.caption('Unfilled', width='content')
                    continue
                assignment_id = edge['assignment_id']
                with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
                    with st.container(width='content', gap='xxsmall'):
                        with st.container(horizontal=True, vertical_alignment='center', gap='xsmall'):
                            labels(role)
                            if st.button(edge['judge_name'], key=f'{prefix}:judge:{assignment_id}', type='tertiary',
                                         help=f'Open the profile of {edge["judge_name"]}'):
                                profile_dialog('judges', edge['judge_id'], data, run)
                        basis = edge['basis'].replace(' · ', ' / ')
                        st.caption(f'{edge["focus_area"]} · {basis} · {edge["total_score"]:g}')
                        if details := edge.get('violated_rules'):
                            st.warning(model.rule_text(details), icon=':material/warning:')
                    if can_replace and st.button('Replace', key=f'{prefix}:replace:{assignment_id}', icon=':material/swap_horiz:',
                                                 help=f'See who can replace {edge["judge_name"]}'):
                        replacement_dialog(store, run, actor, assignment_id)
            if (title == 'Additional judges' and can_replace and edges
                    and len(additional) < run['inputs']['settings']['additional']):
                if st.button('Add judge', key=prefix + ':add_judge', icon=':material/person_add:', type='tertiary'):
                    addition_dialog(store, run, actor, edges[0]['startup_id'])


def judge_option(row, effect, label, key):
    with st.container(border=True, gap='xxsmall'):
        with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
            with st.container(width='content', gap='xxsmall'):
                st.markdown(f'**{row["judge_name"]}**  ·  match score {row["total_score"]:g}')
                st.caption(f'{row["focus_area"]} · {row["basis"]}')
                st.caption(effect)
            return st.button(label, key=key)


@st.dialog('Replace judge', width='large')
def replacement_dialog(store, run, actor, assignment_id):
    review = model.replacement_review(run['inputs'], run['result'], assignment_id)
    current = review['current']
    if current is None:
        st.info('This assignment can no longer be replaced. Close this dialog and review the current draft.')
        return
    st.markdown(f'**{current["panel_role"]}** seat on **{current["startup_name"]}**, now held by {current["judge_name"]} '
                f'(match score {current["total_score"]:g}).')
    options = review['options']
    if not options:
        st.info('No judge can take this seat without breaking a workload, category or eligibility rule.')
    shown = options if len(options) <= 6 or st.toggle(f'Show all {len(options)} options', key=f'replace_all:{assignment_id}') else options[:6]
    for row in shown:
        if row['action'] == 'replace':
            effect = f'Load {row["load"]} → {row["load"] + 1} of {row["maximum"]}' + (f' · serves {row["group"]}' if row['group'] else '')
            label = 'Use'
        else:
            moved, back = row['swap_from'], row['swap_edge']
            effect = (f'Full ({row["load"]}/{row["maximum"]}). Swap: {current["judge_name"]} takes their {moved["panel_role"]} seat on '
                      f'{moved["startup_name"]} (match score {back["total_score"]:g}). Net match score change {row["net_fit"]:+g}; both workloads unchanged.')
            label = 'Swap'
        if judge_option(row, effect, label, f'replace:{assignment_id}:{row["judge_id"]}'):
            if row['action'] == 'replace':
                store.replace(run, assignment_id, row['judge_id'], actor)
                finish(f'{row["judge_name"]} replaced {current["judge_name"]}.')
            store.swap(run, assignment_id, row['judge_id'], actor)
            finish(f'Swapped {current["judge_name"]} and {row["judge_name"]}.')
    if review['rejected']:
        with st.expander(f'Not eligible ({len(review["rejected"]):,})'):
            st.dataframe([{'Judge': row['judge_name'], 'Match score': row['total_score'], 'Load': f'{row["load"]}/{row["maximum"]}',
                           'Reason': row['reason']} for row in review['rejected']], hide_index=True, width='stretch')
    if review['unrelated']:
        st.caption(f'{count_label(review["unrelated"], "other judge")} share no focus area with this startup.')


@st.dialog('Add judge', width='large')
def addition_dialog(store, run, actor, startup_id):
    options = model.addition_options(run['inputs'], run['result'], startup_id)
    loads = {}
    for edge in run['result']['edges']:
        loads[edge['judge_id']] = loads.get(edge['judge_id'], 0) + 1
    maximum = {row['judge_id']: model.limits(row, run['inputs']['settings'])[1] for row in run['inputs']['judges']}
    if not options:
        st.info('No additional judge fits this panel without an exception or breaking a workload rule.')
        return
    st.caption('Suitable matches with spare capacity who serve this startup category.')
    shown = options if len(options) <= 6 or st.toggle(f'Show all {len(options)} options', key=f'add_all:{startup_id}') else options[:6]
    for edge in shown:
        key = edge['judge_id']
        if judge_option(edge, f'Load {loads.get(key, 0)} → {loads.get(key, 0) + 1} of {maximum[key]}', 'Add',
                        f'add:{startup_id}:{key}'):
            store.add_judge(run, startup_id, key, actor)
            finish(f'{edge["judge_name"]} added to the panel.')


def approved_export(run):
    approved = run['result']['approved']
    rows = [edge | {'category': model.category(edge['revenue_group']), 'match_score': edge['total_score'], 'violated_rules': model.rule_text(edge.get('violated_rules')),
                    'approved_by': approved[edge['startup_id']]['actor'], 'approved_at': approved[edge['startup_id']]['at'],
                    'approval_note': approved[edge['startup_id']]['note']}
            for edge in run['result']['edges'] if edge['startup_id'] in approved]
    fields = ['startup_id', 'startup_name', 'category', 'panel_role', 'judge_id', 'judge_name', 'focus_area',
              'basis', 'match_score', 'violated_rules', 'approved_by', 'approved_at', 'approval_note']
    return model.csv_bytes(fields, rows)


ALL_TYPES = 'All'


WORKLOAD_HEIGHT = 600  # Shared by the judge table and the sheet beside it, which scrolls.


def judge_workloads(store, cohort, run, actor, scope, actions):
    data, result = run['inputs'], run['result']
    current = run['input_revision'] == cohort['revision']
    prefix = f'{scope}:{run["id"]}:workloads'
    loads = {row['Judge ID']: row for row in model.workloads(data, result['edges'])}
    listed, pick = picked(prefix, data['judges'], 'judge_id')
    with st.container(horizontal=True, vertical_alignment='center', horizontal_alignment='distribute', gap='small'):
        kind = st.segmented_control('Organisation type', ('All', *model.required_roles(data['settings'])), default='All', required=True, key=prefix + ':type',
                                    label_visibility='collapsed')
        group = st.segmented_control('Category', ('All categories', *map(model.category, model.GROUPS)), default='All categories',
                                     required=True, key=prefix + ':category', label_visibility='collapsed')
        in_scope = [row for row in listed if (kind == 'All' or kind in model.judge_roles(row, data['settings']))
                    and (group == 'All categories' or group in loads[row['judge_id']]['Category'].split(', '))]
        attention = ('Below minimum', 'Above maximum')
        checks = {'All': lambda row: True, 'Needs attention': lambda row: row['Status'] in attention,
                  'At maximum': lambda row: row['Maximum'] and row['Assigned'] >= row['Maximum']}
        counts = {name: sum(check(loads[row['judge_id']]) for row in in_scope) for name, check in checks.items()}
        # Shown only when it lists someone. If another filter empties it while it is chosen, it stays until a new choice.
        chosen = st.session_state.get(prefix + ':status') == 'Needs attention' and any(map(checks['Needs attention'], loads.values()))
        if not counts['Needs attention'] and not chosen:
            del checks['Needs attention']
        if st.session_state.get(prefix + ':status') not in checks:
            st.session_state[prefix + ':status'] = 'All'
        status = st.pills('Status', list(checks), required=True, key=prefix + ':status',
                          label_visibility='collapsed', format_func=lambda name: f'{name} ({counts[name]:,})', width='content')
    judges = [row for row in in_scope if checks[status](loads[row['judge_id']])]
    workload_board(store, cohort, run, actor, judges, loads, prefix, f'{prefix}:grid:{kind}:{group}:{status}:{pick}', current)


@st.fragment
def workload_board(store, cohort, run, actor, judges, loads, prefix, grid_key, current):
    """The judge table and the sheet beside it. Clicking a judge reruns only this part of the page."""
    open_key = prefix + ':open'
    if st.session_state.get(open_key) not in {row['judge_id'] for row in judges}:
        st.session_state[open_key] = judges[0]['judge_id'] if judges else None
    left, right = st.columns([3, 2], gap='medium')
    with left:
        if not judges:
            st.info('No judges in this view.')
        else:
            ceiling = max((loads[row['judge_id']]['Maximum'] for row in judges), default=1) or 1
            # A click on any cell opens that judge. The selection is read first, so the open row is already marked when drawn.
            cells = st.session_state.get(grid_key, {}).get('selection', {}).get('cells')
            if cells and cells[-1][0] < len(judges):
                st.session_state[open_key] = judges[cells[-1][0]]['judge_id']
            opened = next(index for index, row in enumerate(judges) if row['judge_id'] == st.session_state[open_key])
            frame = pd.DataFrame(
                [{'Judge': row['judge_name'], 'Load': loads[row['judge_id']]['Assigned'],
                  'Limits': f'{loads[row["judge_id"]]["Minimum"]}–{loads[row["judge_id"]]["Maximum"]}',
                  'Status': loads[row['judge_id']]['Status'], 'Type': organisation_text(row) or 'Not given',
                  'Category': loads[row['judge_id']]['Category'] or '—',
                  'Flagged': str(loads[row['judge_id']]['Flagged assignments'] or '')} for row in judges])
            if not frame['Flagged'].any():
                frame = frame.drop(columns='Flagged')
            mark = f'background-color: {"#243959" if is_dark() else "#eaf1fe"}'
            st.dataframe(
                frame.style.apply(lambda row: [mark if row.name == opened else ''] * len(row), axis=1),
                hide_index=True, width='stretch', on_select='rerun', selection_mode='single-cell',
                key=grid_key, height=WORKLOAD_HEIGHT,
                column_config={'Load': st.column_config.ProgressColumn('Load', min_value=0, max_value=ceiling, format='%d panels')})
            st.caption(f'{len(judges):,} of {count_label(len(loads), "judge")} shown. '
                       'Click anywhere in a row to see and change that judge\'s panels.')
    judge = next((row for row in judges if row['judge_id'] == st.session_state.get(open_key)), None)
    if judge is not None:
        with right:
            workload_sheet(store, cohort, run, actor, judge, loads[judge['judge_id']], prefix, current)


def workload_sheet(store, cohort, run, actor, judge, load, prefix, current):
    data, result = run['inputs'], run['result']
    judge_id = judge['judge_id']
    draft_key = f'{prefix}:draft:{judge_id}'
    draft = st.session_state.setdefault(draft_key, {'remove': [], 'add': []})
    editable = current and result['status'] == 'ready' and not store.locked
    needs = ('Workloads are locked while matching is running.' if store.locked else
             'Workload changes need a current, complete draft.')
    mine = sorted((edge for edge in result['edges'] if edge['judge_id'] == judge_id),
                  key=lambda edge: (edge['assignment_type'] != 'MANDATORY', edge['startup_name'].casefold()))
    names = {row['startup_id']: row['startup_name'] for row in data['startups']}
    before = len(mine)
    total = before - len(draft['remove']) + len(draft['add'])
    low, high = load['Minimum'], load['Maximum']

    def change(remove=None, add=None):
        if remove:
            draft['remove'] = [*draft['remove'], remove]
        if add:
            restored = {edge['assignment_id'] for edge in mine if edge['startup_id'] == add}
            if restored & set(draft['remove']):
                draft['remove'] = [key for key in draft['remove'] if key not in restored]
            else:
                draft['add'] = [*draft['add'], add]

    with st.container(border=True, gap='small', height=WORKLOAD_HEIGHT, key=f'prism_matching_workload_sheet_{judge_id}'):
        with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
            st.subheader(judge['judge_name'], width='content')
            if st.button('Open profile', type='tertiary', key=f'{draft_key}:profile', icon=':material/badge:'):
                profile_dialog('judges', judge_id, cohort['data'], run)
        labels(*(organisations(judge) or ['No organisation type']),
               *(load['Category'].split(', ') if load['Category'] else ['No panels yet']))
        st.progress(min(1.0, total / high) if high else 0.0, text=f'**{total}** panels · limits {low}–{high}')
        if draft['remove'] or draft['add']:
            changes = len(draft['remove']) + len(draft['add'])
            within = low <= total <= high
            effect = 'within limits' if within else 'below minimum' if total < low else 'above maximum'
            with st.container(border=True, horizontal=True, vertical_alignment='center', gap='small',
                              key='prism_matching_workload_draft'):
                with st.container(gap='xxsmall'):
                    st.markdown(f'**{count_label(changes, "unsaved change")}**')
                    st.markdown(f':{"green" if within else "orange"}-badge[{before} → {total} panels · {effect}]')
                st.button('Discard', key=draft_key + ':discard', on_click=st.session_state.pop, args=(draft_key, None),
                          disabled=store.locked)
                if st.button('Save changes', type='primary', key=draft_key + ':save', disabled=store.locked):
                    try:
                        store.edit_judge(run, judge_id, draft['remove'], draft['add'], actor)
                    except ValueError as exc:
                        st.error(str(exc))
                    else:
                        st.session_state.pop(draft_key, None)
                        finish(f'Workload changes for {judge["judge_name"]} saved.')
        st.caption('ASSIGNED STARTUPS')
        if not mine and not draft['add']:
            st.caption('No panels in this draft.')
        for edge in mine:
            if edge['assignment_id'] in draft['remove']:
                continue
            approved = edge['startup_id'] in result['approved']
            removable = editable and edge['assignment_type'] == 'ADDITIONAL' and not approved
            role = 'Additional' if edge['assignment_type'] == 'ADDITIONAL' else edge['panel_role']
            with st.container(horizontal=True, vertical_alignment='center', gap='xsmall'):
                labels(role)
                if st.button(f'{edge["startup_name"]} · match score {edge["total_score"]:g}' + (' · approved' if approved else ''),
                             type='tertiary', key=f'{draft_key}:startup:{edge["assignment_id"]}',
                             help=f'Open the profile of {edge["startup_name"]}'):
                    profile_dialog('startups', edge['startup_id'], cohort['data'], run)
                if removable:
                    st.button('Remove', type='tertiary', key=f'prism_matching_remove_{draft_key}:{edge["assignment_id"]}',
                              help='Remove this additional seat', on_click=change, kwargs={'remove': edge['assignment_id']})
                else:
                    st.button('', icon=':material/lock:', type='tertiary', disabled=True, key=f'{draft_key}:lock:{edge["assignment_id"]}',
                              help='Approved panel: reopen it in Panels first.' if approved else
                              'Required seat: replace this judge from Panels.' if role != 'Additional' else
                              needs)
        for key in draft['add']:
            with st.container(horizontal=True, vertical_alignment='center', gap='xsmall'):
                labels('Additional')
                st.markdown(f'{escape(names[key])} :green[· new]', width='content')
        st.caption('Required and approved seats are locked here. Replace a required judge from Panels.')
        st.divider()
        with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
            st.markdown('**Suitable startups for this judge**', width='content')
            st.caption('No rule broken', width='content')
        options = []
        if editable:
            edges = [edge for edge in result['edges'] if edge['assignment_id'] not in draft['remove']]
            try:
                edges = model.add_seats(data, result | {'edges': edges}, judge_id, draft['add'])
            except ValueError as exc:
                st.error(str(exc))
            else:
                options = model.judge_additions(data, result | {'edges': edges}, judge_id)
        room = total < high
        if not editable:
            st.caption(needs)
        elif not room:
            removable = any(edge['assignment_type'] == 'ADDITIONAL' and edge['startup_id'] not in result['approved']
                            and edge['assignment_id'] not in draft['remove'] for edge in mine)
            st.caption(f'This judge is at their maximum of {count_label(high, "panel")}. '
                       + ('Remove an additional seat to add another startup.' if removable else
                          'Discard your unsaved changes to choose a different startup.' if draft['add'] else
                          'All their seats are required or approved, so none can be removed here.'))
        elif not options:
            st.caption('No other startup is a suitable match for this judge without breaking a rule.')
        startups = {row['startup_id']: row for row in data['startups']}
        for edge in options[:3]:
            startup = startups[edge['startup_id']]
            with st.container(border=True, horizontal=True, vertical_alignment='center', gap='small'):
                with st.container(gap='xxsmall'):
                    st.markdown(f'**{escape(edge["startup_name"])}** · match score {edge["total_score"]:g}')
                    st.caption(f'{model.AREAS.get(startup["primary_focus_area"], "")} · {model.category(startup["revenue_group"])}')
                st.button('Add', key=f'{draft_key}:suggest:{edge["startup_id"]}', disabled=not room,
                          on_click=change, kwargs={'add': edge['startup_id']})
        if len(options) > 3:
            scores = {edge['startup_id']: edge['total_score'] for edge in options[3:]}
            with st.container(horizontal=True, vertical_alignment='bottom', gap='small'):
                choice_key = draft_key + ':add_pick'
                chosen = st.selectbox(f'More startups ({len(scores):,})', list(scores), index=None, key=choice_key,
                                      disabled=not room, format_func=lambda key: f'{names[key]} · match score {scores[key]:g}',
                                      placeholder='Choose a startup')
                if st.button('Add as additional', disabled=chosen is None, key=draft_key + ':add'):
                    change(add=chosen)
                    st.session_state.pop(choice_key, None)
                    st.rerun()



def nav_status(engine):
    """Menu badges, shown only for tabs where something needs action. Overview holds the progress figures."""
    store = repository(engine, str(engine.url))
    rosters = {row['id']: row for row in store.rosters()}
    cohort = rosters.get(st.session_state.get(KEY + 'roster')) or next(iter(rosters.values()))
    data, status = cohort['data'], {}
    if attention := sum(bool(model.judge_issues(judge, data['settings'])) for judge in data['judges']):
        status['Inputs'] = ('orange', f'! {attention}')
    if store.locked:
        return status | {'Run matching': ('blue', 'Running')}
    runs, quick = store.list_runs(cohort['id']), store.checked(cohort)
    if quick and quick['status'] == 'short':
        status['Run matching'] = ('red', f'{quick["missing"]:,} short')
    if not runs:
        return status
    if runs[0]['input_revision'] != cohort['revision']:
        return {'Run matching': ('orange', 'Out of date')} | status
    run = store.get_run(runs[0]['id'])
    if run['result']['status'] != 'ready':
        return status | {'Run matching': ('orange', 'Incomplete')}
    if flagged := sum(row['status'] == 'Needs attention' for row in model.panel_board(run)):
        status['Panels'] = ('orange', f'! {flagged}')
    if outside := outside_limits(run):
        status['Judge workloads'] = ('orange', f'! {outside}')
    return status


def nav_label(page, status):
    color, text = status.get(page, ('gray', ''))
    return f'{page} :{color}-badge[{text}]' if text else page


def file_summary(store, cohort, kind, scope):
    """One line about the file in use; uploading or replacing it happens in a pop-up window."""
    data = cohort['data']
    rows = data[kind]
    source = (data.get('imports') or {}).get(kind)
    with st.container(border=True, horizontal=True, vertical_alignment='center', gap='small', key=f'prism_matching_file_{kind}'):
        if rows:
            others = len({label for row in rows for label in (row.get('details') or {})})
            if kind == 'startups':
                counts = ', '.join(f'{sum(row["revenue_group"] == group for row in rows):,} {model.category(group)}'
                                   for group in model.GROUPS)
            else:
                counts = f'{sum(bool(model.judge_roles(row, data['settings'])) for row in rows):,} can fill required seats'
            when = f'Imported {local(source["at"]):%d %b, %H:%M} · ' if source else ''
            st.markdown(':green-badge[:material/check:]', width='content')
            with st.container(gap='xxsmall'):
                st.markdown(f'**{escape(source["file"]) if source else "Saved " + kind}**')
                st.caption(f'{when}{count_label(len(rows), kind[:-1])} · {counts} · '
                           f'{count_label(others, "other answer")} kept for profiles')
        else:
            st.markdown(':gray-badge[:material/upload_file:]', width='content')
            with st.container(gap='xxsmall'):
                st.markdown(f'**No {kind[:-1]} registration export yet**')
                st.caption('Upload the export as a CSV or Excel file, or add profiles one by one.')
        label = 'Replace file' if rows else 'Upload file'
        if st.button(label, icon=':material/upload:', key=f'{scope}:{kind}:upload', type='secondary' if rows else 'primary',
                     disabled=store.locked):
            st.dialog(f'{label} · {kind.capitalize()}', width='large')(upload_body)(store, cohort, kind, scope)
        filename = f'matching-{kind}-template.xlsx'
        st.download_button('Excel template', (APP_DIR / 'assets' / filename).read_bytes(), filename,
                           'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                           key=scope + ':template:' + kind, on_click='ignore', icon=':material/download:')
        if data['startups'] or data['judges']:
            st.download_button('Export Excel', model.inputs_xlsx(data), f'matching-inputs-{local():%Y%m%d-%H%M}.xlsx',
                               'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                               key=scope + ':export:' + kind, on_click='ignore', icon=':material/table_view:',
                               help='Startups, judges and conflicts in one workbook, with every registration answer kept.')


DETAIL_GROUPS = (('Contact', ('salutation', 'name', 'email', 'phone', 'mobile', 'linkedin', 'country', 'nationality',
                              'address', 'website', 'resident')),
                 ('Organisation', ('organisation', 'organization', 'company', 'job', 'title', 'designation', 'position',
                                   'years', 'funding', 'stage', 'phase', 'revenue', 'employee', 'team', 'industry', 'sector')))


def run_time(created_at):
    return f'{local(created_at):%d %b, %H:%M}'


def status_line(color, icon, title, text):
    """The headline state of a page, with room for its main action on the right."""
    outer = st.container(border=True, horizontal=True, vertical_alignment='center', gap='medium', key='prism_matching_status')
    with outer:
        st.markdown(f':{color}-badge[{icon}]', width='content')
        with st.container(gap='xxsmall'):
            st.markdown(f'**{title}**')
            st.caption(text)
    return outer.container(horizontal=True, vertical_alignment='center', gap='small', width='content')


def fit_dot(score, threshold):
    return '🟢' if score >= max(75, threshold) else '🟡' if score >= threshold else '🔴'


def fit_key(threshold):
    """What the match score dots mean, with the minimum for a suitable match from the draft's settings."""
    middle = f' · 🟡 {threshold}–74' if threshold < 75 else ''
    return f'Match score: 🟢 {max(75, threshold)}+{middle} · 🔴 below {threshold}. A suitable match is {threshold} or above.'


def judge_chips(row, threshold, seats):
    """The required judges as short chips: role initial, name, fit dot."""
    chips = []
    for role in seats:
        edge = row['required'].get(role)
        if edge is None:
            chips.append(f'{role[0]} · unfilled')
            continue
        first, *rest = edge['judge_name'].split()
        chips.append(f'{role[0]} {first}{" " + rest[-1][0] + "." if rest else ""} {fit_dot(edge["total_score"], threshold)}')
    return '   '.join(chips)


def upload_body(store, cohort, kind, scope):
    with st.expander('How the form is read', icon=':material/info:'):
        form_reading(kind)
    import_profiles(store, cohort, kind, scope)


def delete_body(store, cohort, kind, keys, selection_key):
    id_field, name_field = model.FIELDS[kind][:2]
    names = [row[name_field] for row in cohort['data'][kind] if row[id_field] in keys]
    linked = sum(row[id_field] in keys for row in cohort['data']['conflicts'])
    st.markdown(name_list(names, limit=10) + '.')
    st.caption(('This profile is' if len(names) == 1 else 'These profiles are') + ' removed from the roster' + (f', with {count_label(linked, "recorded conflict")}' if linked else '')
               + '. The current draft becomes out of date until you run matching again.')
    with st.container(horizontal=True, gap='small', key='prism_matching_popup_actions'):
        if st.button(f'Delete {count_label(len(names), kind[:-1])}', icon=':material/delete:', key='remove_matching_confirm'):
            store.remove_many(cohort, kind, keys)
            st.session_state[selection_key] = []
            finish(f'{count_label(len(names), kind[:-1])} deleted.')
        if st.button('Cancel', key=selection_key + ':cancel'):
            st.rerun()


def profile_form_dialog(store, cohort, kind, key):
    id_field, name_field = model.FIELDS[kind][:2]
    row = next((row for row in cohort['data'][kind] if row[id_field] == key), None)
    title = f'Edit {row[name_field]}' if row else f'Add {kind[:-1]}'
    st.dialog(title, width='large')(profile_form)(store, cohort, kind, row)


def profile_form(store, cohort, kind, old):
    """Add or edit one profile. For judges this holds organisation type, assignment limits and conflicts too."""
    old = old or {}
    fields = model.FIELDS[kind]
    prefix = f'{KEY}{cohort["id"]}:form:{kind}:{old.get(fields[0], "new")}:{cohort["revision"]}'
    values = {'details': old.get('details', {})}
    left, right = st.columns(2)
    for column, field in zip((left, right), fields[:2]):
        with column:
            values[field] = st.text_input(('Startup' if kind == 'startups' else 'Judge') + (' ID' if field == fields[0] else ' name'),
                                          old.get(field, ''), disabled=bool(old) and field == fields[0], key=prefix + field)
    focus_inputs(values, old, prefix)
    conflicts = None
    if kind == 'startups':
        values['revenue_group'] = choice('Category', model.GROUPS, old.get('revenue_group'), key=prefix + ':group',
                                         format_func=model.category)
    else:
        judge_inputs(values, old, prefix, cohort['data']['settings'])
        conflicts = conflict_inputs(cohort['data'], old.get('judge_id'), prefix)
    if old and (details := old.get('details')):
        st.caption(f'{count_label(len(details), "other registration answer")} stay on the profile unchanged.')
    with st.container(horizontal=True, gap='small', key='prism_matching_popup_actions'):
        if st.button('Save profile', type='primary', key=prefix + ':save'):
            try:
                record = model.record(kind, values)
                # Imports may leave the type out, so only this window insists on it.
                if kind == 'judges' and not record['primary_experience_role']:
                    raise ValueError('Select a primary organisation type.')
                low, high = model.limits(record, cohort['data']['settings']) if kind == 'judges' else (0, 0)
                if low > high:
                    raise ValueError('The minimum number of panels is above the maximum.')
            except ValueError as exc:
                st.error(str(exc))
            else:
                if kind == 'judges':
                    store.save_judge(cohort, record, conflicts(record['judge_id']))
                else:
                    store.upsert(cohort, kind, [record])
                finish(f'{record[fields[1]]} saved.')
        if st.button('Cancel', key=prefix + ':cancel'):
            st.rerun()
