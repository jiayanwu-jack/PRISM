"""Run-level research history and statistics."""
from zoneinfo import ZoneInfo

import streamlit as st

from prism.activity_controls import PAGE_SIZE, display_controls, table_footer
from prism.table_controls import table_view_state
from .config import WORKSPACES
from .filters import matching_rows
from .readiness import timestamp
from .store import jobs
from .table import readonly_table, render_table
from .usage_alerts import event_id, limit_events


SGT = ZoneInfo('Asia/Singapore')
COLUMNS = {'Started (SGT)': 'at', 'Research': 'research', 'Status': 'status', 'Processed': 'completed',
           'Results': 'results', 'Search attempts': 'searches', 'Page-read attempts': 'reads',
           'Duration': 'duration', 'Errors': 'error_count', 'User': 'actor'}


def run_summary(run):
    from .ui import search_duration

    if run.get('source_stage') == 'inspect':
        research = 'Source inspection'
    elif run.get('kind') == 'contact':
        research = 'Profile enrichment'
    elif run.get('discovery'):
        research = 'Candidate discovery'
    else:
        research = 'Seed source search'
    status = run.get('status', '')
    date = timestamp(run.get('created_at'))
    date = date.astimezone(SGT) if date else None
    completed, total = run.get('completed'), run.get('total')
    errors = list(dict.fromkeys(run.get('errors') or []))
    return {'id': run['id'], 'at': run.get('created_at') or '', 'date': date.date().isoformat() if date else '',
            'research': research, 'status': 'Stopped' if status == 'cancelled' else status.capitalize(),
            'completed': completed, 'total': total, 'results': run.get('results'),
            'searches': len(run['search_attempts']) if run.get('search_attempts') is not None else None,
            'reads': len(run['crawl_attempts']) if run.get('crawl_attempts') is not None else None,
            'duration': search_duration(run) or '', 'error_count': len(errors), 'errors': errors,
            'actor': run.get('actor') or '', 'operation': run.get('operation') or '',
            'message': run.get('message') or '', 'limits': limit_events({**run, 'errors': errors}),
            '_display': {'at': date.strftime('%d %b %Y, %H:%M:%S') if date else '',
                         'completed': f'{completed:,} of {total:,}' if completed is not None and total is not None else None}}


def render(store, workspace, *, download):
    from .ui import usage_limit_notice

    st.title('Research history')
    st.caption('Showing research runs for ' + WORKSPACES[workspace] + '.')
    runs = store.list(jobs, workspace)
    summaries = sorted((run_summary(run) for run in runs), key=lambda row: row['at'], reverse=True)
    key = 'research_history:' + workspace
    selected_key = key + ':selected'
    keys = {name: f'{key}:filter:{name}' for name in ('user', 'query', 'research', 'status', 'dates')}
    reset = {keys['user']: '', keys['query']: '', keys['research']: [], keys['status']: [], keys['dates']: ()}

    with st.container(key='activity_filter_bar', horizontal=True, vertical_alignment='bottom', gap='small'):
        user = st.text_input('User', type='search', key=keys['user'], placeholder='Signed-in account', width='stretch')
        query = st.text_input('Keyword search', type='search', key=keys['query'], placeholder='Research or result', width='stretch')
        with st.popover('Filters', icon=':material/filter_list:', key=key + ':filter_menu'):
            types = sorted({row['research'] for row in summaries})
            states = sorted({row['status'] for row in summaries if row['status']})
            research = st.multiselect('Research type', types, key=keys['research'], placeholder='All research types')
            status = st.multiselect('Status', states, key=keys['status'], placeholder='All statuses')
            dates = st.date_input('Date range (SGT)', value=(), key=keys['dates'], format='DD/MM/YYYY')
        columns = display_controls(store, COLUMNS, key=key, preference='research_history_columns', reset=reset)

    fields = {field for _, field in columns}
    sort = table_view_state(key).get('sort') or {}
    sort_field = sort.get('key') if sort.get('key') in fields else None
    signature = (user, query, research, status, dates, sort_field, sort.get('desc'))
    if st.session_state.get(key + ':filters') != signature:
        st.session_state.update({key + ':filters': signature, key + ':offset': 0, selected_key: ''})
    offset = st.session_state.get(key + ':offset', 0)
    visible = matching_rows(summaries, query, ('research', 'status', 'actor', 'operation', 'message', 'errors', 'date'),
                            [('research', research), ('status', status)])
    if user.strip():
        visible = [row for row in visible if user.strip().casefold() in row['actor'].casefold()]
    if dates:
        first, last = dates[0].isoformat(), dates[-1].isoformat() if len(dates) == 2 else None
        visible = [row for row in visible if row['date'] >= first and (last is None or row['date'] <= last)]
    if sort_field:
        def order(row):
            value = row.get(sort_field)
            return value is not None, value.casefold() if isinstance(value, str) else value

        visible.sort(key=order, reverse=bool(sort.get('desc')))
    total = len(visible)
    if offset >= total and offset:
        st.session_state.update({key + ':offset': 0, selected_key: ''})
        st.rerun()
    shown = visible[offset:offset + PAGE_SIZE]

    def open_run(identifier):
        st.session_state[selected_key] = identifier
        st.rerun()

    if shown:
        rows = [{**{field: row.get(field) for field in fields}, 'id': row['id'],
                 '_display': {field: value for field, value in row['_display'].items() if field in fields}}
                for row in shown]
        render_table(rows, columns, key=key, selectable=False, label='Research runs',
                     on_row_open=open_run, open_on_click=True)
    else:
        st.info('No research runs match these filters.' if summaries else 'No research runs to display.')
    results = sum(row['results'] or 0 for row in visible)
    table_footer(key=key, offset=offset, shown=len(shown), total=total, download=download,
                 noun='run' if total == 1 else 'runs', summary=f'{results:,} results recorded')
    selected = st.session_state.get(selected_key)
    job = next((job for job in runs if job['id'] == selected), None)
    summary = next((row for row in shown if row['id'] == selected), None)
    if job is None or summary is None:
        return
    st.subheader(summary['research'] + ' details')
    if job.get('kind') == 'contact' and summary['operation']:
        st.caption(summary['operation'])
    if summary['message']:
        st.text(summary['message'])
    if coverage := job.get('coverage'):
        readonly_table(list(coverage.values()), {'Source': 'source_name', 'Units': 'unit_label',
                       'Processed in this run': 'processed_this_run', 'Processed overall': 'processed',
                       'Available': 'total', 'Remaining': 'remaining'},
                       key=key + ':coverage:' + selected, label='Source coverage')
    for error in summary['errors']:
        st.warning(error)
    for event in summary['limits']:
        usage_limit_notice(event, workspace, key=key + ':limit:' + selected + ':' + event_id(event), show_settings=False)
