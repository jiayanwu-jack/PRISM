"""Search log controls and read-only item views."""
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

import streamlit as st

from prism.access import current
from prism.dialogs import close, managed_dialog, rendering_epoch
from prism.table_controls import search_input
from . import search_history
from .readiness import timestamp
from .store import jobs
from .table import readonly_table, render_table

REQUEST = 'open_search_log'
STATUSES = {'running': 'Running', 'completed': 'Completed', 'partial': 'Partial',
            'failed': 'Failed', 'cancelled': 'Stopped'}
SGT = ZoneInfo('Asia/Singapore')


def dismiss():
    st.session_state.pop(REQUEST, None)


def _when(value):
    date = timestamp(value)
    return date.astimezone(SGT).strftime('%d %b %Y, %H:%M:%S') if date else ''


def columns_for(workspace, scope, team):
    headings = {'Date and time (SGT)': 'at', 'Seed source' if scope == 'sources' else 'Candidate': 'target'}
    if scope == 'candidates':
        headings['Organisation'] = 'organization'
    headings['Search type'] = 'search_type'
    if scope == 'sources' and workspace == 'founders':
        headings['Organisations found'] = 'organizations'
    headings['Individuals found'] = 'individuals'
    if scope == 'candidates':
        headings.update({'Profile research': 'profile_research', 'Official website': 'website_check', 'Email search': 'email_search',
                         'Email inference': 'email_inference', 'Email verification': 'email_verification'})
        if workspace == 'founders':
            headings.update({'Founder identified': 'founder_identity', 'Founder eligibility': 'founder_eligibility'})
        else:
            headings.update({'Judge category': 'judge_category', 'Relevant experience': 'relevant_experience',
                             'Total experience': 'total_experience'})
    headings['Status'] = 'status_label'
    if team:
        headings['Run by'] = 'actor'
    return headings


def _grid_row(entry, headings):
    display = {**entry, 'target': entry['name'], 'status_label': STATUSES.get(entry['status'], entry['status']),
               **search_history.enrichment_columns(entry)}
    row = {field: display.get(field, '') for field in headings.values()}
    row.update(id=entry['id'], _display={'at': _when(entry['at']),
        **{field: '—' if display.get(field) is None else str(display[field])
           for field in ('organizations', 'individuals') if field in row}})
    if entry.get('time_basis'):
        row['_tooltips'] = {'at': entry['time_basis'] + ' for this older entry'}
    return row


def _details(store, workspace, scope, identifier, team, state_key):
    entry, run = search_history.load_details(store, workspace, scope, identifier, team=team)
    if st.button('Back to run history' if scope == 'sources' else 'Back to search log', icon=':material/arrow_back:'):
        st.session_state.pop(state_key, None)
        st.rerun()
    if not entry or not run:
        st.info('This search entry is no longer available.')
        return
    st.subheader(entry['name'] or entry['search_type'])
    st.caption(f"{entry['search_type']} · {_when(entry['at'])} SGT · {STATUSES.get(entry['status'], entry['status'])}")
    if entry.get('recovered'):
        st.caption(f"{entry['time_basis']} shown for this older entry. Results cover the material still retained.")
    if entry.get('url'):
        st.link_button('Open source page', entry['url'], icon=':material/open_in_new:')
    if entry.get('criteria'):
        st.write(entry['criteria'])
    if entry.get('note'):
        st.write(entry['note'])
    if scope == 'sources' and (coverage := entry.get('coverage') or run.get('coverage', {}).get(entry['subject_id'])):
        st.caption(f'{coverage["processed"]:,} of {coverage["total"]:,} {coverage["unit_label"]} scanned at the end of this run.')
    if entry.get('errors'):
        for error in entry['errors']:
            st.warning(error)

    principal = current()
    owns_run = principal and principal.email == run['actor']
    complete = run['status'] in search_history.TERMINAL
    if entry['search_type'] == 'Profile enrichment':
        from .ui import enrichment_results_content
        steps = list(entry.get('steps', {}).values())
        if steps:
            readonly_table([{'action': step['action'], 'at': _when(step['at']), 'result': (
                step.get('reason') or (step.get('summary') or {}).get('outcome') or step['status'].capitalize())}
                for step in steps], {'Action': 'action', 'Time (SGT)': 'at', 'Result': 'result'},
                key=state_key + ':steps:' + identifier, label='Profile enrichment actions')
        reports = [report for report in run.get('enrichment_results', []) if report['id'] == entry['subject_id']]
        if reports:
            errors = list(dict.fromkeys(error for step in steps for error in step.get('errors', [])))
            filtered = {**run, 'enrichment_results': reports, 'message': 'Saved findings for this candidate.', 'errors': errors}
            enrichment_results_content(filtered, store if owns_run and complete else None, workspace, entry['actor'])
    elif entry.get('results'):
        readonly_table(entry['results'], {'Candidate': 'name', 'Organisation': 'organization', 'Evidence link': 'url'},
                       key=state_key + ':results:' + identifier, label='People and organisations found')
    elif entry['search_type'] == 'Seed source search' and entry.get('individuals') == 0:
        st.info('The search recorded no candidates for this source.')

    if owns_run and complete:
        from .ui import request_dialog
        st.button('Open full run', icon=':material/launch:', on_click=request_dialog,
                  args=('open_results', (workspace, run['kind'], run['id'])), key=state_key + ':open_run')


def _source_details(store, workspace, row, key, team):
    if st.button('Back to search log', icon=':material/arrow_back:', key=key + ':back'):
        st.session_state.pop(key + ':source', None)
        st.session_state.pop(key + ':page', None)
        st.rerun()
    st.subheader(row['name'])
    coverage = row['scan']
    st.caption(row['status'] + (f' · {coverage["processed"]:,} of {coverage["total"]:,} {coverage["unit_label"]} scanned'
                                 if coverage else ''))
    if row['status'] == 'Ready to continue' and not row['deleted']:
        from .ui import prepare_source_resume
        last = row['last_run']
        principal = current()
        run = store.get(jobs, workspace, last['job_id']) if not row['catalogued'] and last else None
        if row['catalogued'] or (run and run.get('source_inspection_id') and run['actor'] == principal.email):
            st.button('Continue source search', icon=':material/play_arrow:', type='primary',
                      key=key + ':continue', on_click=prepare_source_resume, args=(workspace, [row['id']], run),
                      help='Resume from saved progress and scan remaining source sections or startup profiles.')
    if row['deleted']:
        st.caption('Restore this source from Deleted sources to search it again.')
    if coverage.get('pause_reason') and coverage.get('remaining'):
        st.caption(coverage['pause_reason'])
    for reason in row['limits']:
        st.caption(reason)
    st.markdown('**Run history**')
    with st.expander('Filter run history'):
        kind_column, status_column, date_column = st.columns(3)
        kind = kind_column.selectbox('Search type', ['', *search_history.SCOPE_TYPES['sources']], key=key + ':history_type',
                                     format_func=lambda value: value or 'All types')
        status = status_column.selectbox('Status', ['', *STATUSES], key=key + ':history_status',
                                         format_func=lambda value: STATUSES.get(value, 'All statuses'))
        since = date_column.date_input('Searched on or after', value=None, key=key + ':history_since')
    if (signature := (kind, status, since)) != st.session_state.get(key + ':history_filter'):
        st.session_state[key + ':page'] = 0
        st.session_state[key + ':history_filter'] = signature
    start = datetime.combine(since, time.min, SGT).astimezone(timezone.utc).isoformat() if since else ''
    offset = st.session_state.get(key + ':page', 0)
    entries, more = search_history.page(store, workspace, 'sources', team=team, subjects=(row['id'],),
                                        kind=kind, status=status, since=start, offset=offset)
    if entries:
        headings = {name: field for name, field in columns_for(workspace, 'sources', team).items() if field != 'target'}
        render_table([_grid_row(entry, headings) for entry in entries], list(headings.items()),
                     key=key + f':history:{row["id"]}:{offset}', selectable=False, label='Source run history',
                     on_row_open=lambda identifier: _open_entry(key + ':selected', identifier), open_on_click=True)
    else:
        st.info('No run details are available in this view.')
    _pagination(key + ':history', key + ':page', offset, more)


def _open_entry(state_key, identifier):
    st.session_state[state_key] = identifier
    st.rerun()


def _pagination(key, state_key, offset, more):
    if not offset and not more:
        return
    with st.container(horizontal=True, horizontal_alignment='right'):
        st.button('Previous', disabled=offset == 0, key=key + ':prev', on_click=st.session_state.update,
                  args=({state_key: max(0, offset - search_history.PAGE_SIZE)},))
        st.button('Next', disabled=not more, key=key + ':next', on_click=st.session_state.update,
                  args=({state_key: offset + search_history.PAGE_SIZE},))


def _source_log(store, workspace, request, key, principal):
    team = principal.admin and bool(st.session_state.get(key + ':team'))
    if identifier := st.session_state.get(key + ':selected'):
        _details(store, workspace, 'sources', identifier, team, key + ':selected')
        return
    overview = search_history.source_overview(store, workspace, team=team)
    if identifier := st.session_state.get(key + ':source'):
        if row := next((row for row in overview if row['id'] == identifier), None):
            _source_details(store, workspace, row, key, team)
            return
    with st.container(horizontal=True, vertical_alignment='bottom'):
        query = search_input('Search sources', key=key + ':query', placeholder='Source, organisation or URL')
        ready = st.checkbox('Ready to continue', key=key + ':ready')
        selected = request['subjects'] and st.checkbox('Selected sources only', key=key + ':subjects')
        if principal.admin:
            st.checkbox('All users', key=key + ':team')
    if (signature := (query, ready, selected, team)) != st.session_state.get(key + ':filter'):
        st.session_state[key + ':offset'] = 0
        st.session_state[key + ':filter'] = signature
    subjects = set(request['subjects']) if selected else set()
    rows = []
    for row in overview:
        searchable = ' '.join(str(row[field]) for field in ('name', 'organization', 'url')).casefold()
        if (subjects and row['id'] not in subjects or ready and row['status'] != 'Ready to continue'
                or not all(word in searchable for word in query.casefold().split())):
            continue
        scan, recent = row['scan'], row['last_run']
        rows.append({'id': row['id'], 'name': row['name'], 'status': row['status'], 'at': row['at'],
                     'progress': f'{scan["processed"]:,} of {scan["total"]:,} {scan["unit_label"]}' if scan else '—',
                     'remaining': scan.get('remaining', '—'),
                     'organizations': recent.get('organizations'), 'individuals': recent.get('individuals'),
                     '_display': {'at': _when(row['at']), **{field: '—' if recent.get(field) is None else str(recent[field])
                                                           for field in ('organizations', 'individuals')}}})
    if not rows:
        st.info('No sources match this view.')
        return
    headings = {'Seed source': 'name', 'Last searched (SGT)': 'at', 'Current progress': 'progress',
                'Remaining': 'remaining'}
    if workspace == 'founders':
        headings['Organisations in latest run'] = 'organizations'
    headings.update({'Individuals in latest run': 'individuals', 'Status': 'status'})
    offset = st.session_state.get(key + ':offset', 0)
    end = offset + search_history.PAGE_SIZE
    render_table(rows[offset:end], list(headings.items()), key=key + f':sources:{offset}', selectable=False,
                 label='Source search log', on_row_open=lambda identifier: _open_entry(key + ':source', identifier),
                 open_on_click=True)
    st.caption('Click a source to see its progress and run history.')
    _pagination(key, key + ':offset', offset, end < len(rows))


def search_log_dialog(store, request):
    workspace, scope = request['workspace'], request['scope']
    title = 'Source search log' if scope == 'sources' else 'Candidates pool search log'

    @managed_dialog(title, width='large', on_dismiss=dismiss)
    def show():
        principal = current()
        if not principal:
            close()
            return
        key = f"search_log:{workspace}:{scope}:{rendering_epoch()}"
        if scope == 'sources':
            _source_log(store, workspace, request, key, principal)
            return
        state_key = key + ':selected'
        team = principal.admin and bool(st.session_state.get(key + ':team'))
        if identifier := st.session_state.get(state_key):
            _details(store, workspace, scope, identifier, team, state_key)
            return
        with st.container(horizontal=True, vertical_alignment='bottom'):
            query = search_input('Search log', key=key + ':query', placeholder='Name, organisation or URL')
            kind = st.selectbox('Search type', ['', *search_history.SCOPE_TYPES[scope]], key=key + ':type',
                                format_func=lambda value: value or 'All types')
            status = st.selectbox('Status', ['', *STATUSES], key=key + ':status',
                                  format_func=lambda value: STATUSES.get(value, 'All statuses'))
            since = st.date_input('Searched on or after', value=None, key=key + ':since')
        with st.container(horizontal=True, vertical_alignment='center'):
            if principal.admin:
                team = st.checkbox('All users', key=key + ':team')
            if request['subjects']:
                selected = st.checkbox('Show runs for selected rows', key=key + ':subjects')
            else:
                selected = False
            from .ui import request_dialog
            latest = search_history.latest_run(store, workspace, scope)
            st.button('Open latest results', key=key + ':latest', disabled=not latest, icon=':material/history:',
                      on_click=request_dialog, args=('open_results', (workspace, *latest)) if latest else ())
        subjects = request['subjects'] if selected else ()
        signature = (team, query, kind, status, since, subjects)
        if st.session_state.get(key + ':filter') != signature:
            st.session_state[key + ':offset'] = 0
            st.session_state[key + ':filter'] = signature
        offset = st.session_state.get(key + ':offset', 0)
        start = datetime.combine(since, time.min, SGT).astimezone(timezone.utc).isoformat() if since else ''
        entries, more = search_history.page(store, workspace, scope, team=team, query=query,
            kind=kind, status=status, since=start, subjects=subjects, offset=offset)
        if entries:
            headings = columns_for(workspace, scope, team)

            def open_item(entry_id):
                st.session_state[state_key] = entry_id
                st.rerun()

            render_table([_grid_row(entry, headings) for entry in entries], list(headings.items()),
                key=key + ':grid:' + str(offset), selectable=False, label=title,
                on_row_open=open_item, open_on_click=True)
            st.caption('Click a row to open its results. A dash means the count is unavailable or does not apply.')
        else:
            st.info('No search entries match this view.')
        with st.container(horizontal=True, horizontal_alignment='right'):
            st.button('Previous', disabled=offset == 0, key=key + ':prev', on_click=st.session_state.update,
                      args=({key + ':offset': max(0, offset - search_history.PAGE_SIZE)},))
            st.button('Next', disabled=not more, key=key + ':next', on_click=st.session_state.update,
                      args=({key + ':offset': offset + search_history.PAGE_SIZE},))
    show()
