"""Activity views and scoped downloads, separate from shared settings."""
import json
from datetime import datetime, time, timedelta, timezone
from io import BytesIO
from itertools import islice
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
from sqlalchemy import and_, func, or_, select

from prism import activity_details
from prism.access import require_admin
from prism.activity_controls import PAGE_SIZE, display_controls, table_footer
from prism.candidate_audit import ACTIONS
from prism.collaboration import audit
from prism.outlook_tracking import SYNC_ACTIVITY
from sourcing.config import WORKSPACES, validate_workspace
from sourcing.store import jobs


SGT = ZoneInfo('Asia/Singapore')
XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
AUDIT_COLUMNS = {'Time (SGT)': 'at', 'User': 'actor', 'Workspace': 'workspace', 'Action': 'event',
                 'Candidate(s)': 'candidate', 'Details': 'details', 'Workflow': 'origin', 'Applied by': 'applied_by'}
SYNC_COUNTS = {'invitations': 'Invitations matched', 'replies': 'Replies recorded',
               'follow_ups': 'Sent follow-ups recorded', 'sent_review': 'Sent invitations to review',
               'reply_review': 'Replies to review', 'accepted': 'Replies marked accepted',
               'declined': 'Replies marked declined', 'decision_review': 'Reply decisions to review'}


def _activity_action(entry, now):
    event = entry['event']
    if event != SYNC_ACTIVITY:
        count = len(activity_details.saved_ids(entry['payload']))
        return f'{event} · {count:,} records' if count > 1 else event
    payload = entry['payload']
    state = payload.get('state')
    counts = payload.get('counts', {})
    if state == 'complete' and counts and not any(counts.values()):
        result = 'Nothing new found'
    elif state:
        result = {'complete': 'Completed', 'partial': 'Incomplete', 'failed': 'Failed',
                  'cancelled': 'Cancelled'}.get(state, 'Result unavailable')
    elif (deadline := payload.get('deadline')) and now >= datetime.fromisoformat(deadline):
        result = 'Timed out waiting for Outlook'
    else:
        result = 'In progress'
    return f'{event} · {result}'


def _audit_payload(engine):
    return activity_details.json_column(audit.c.detail, engine)


def _recorded_actions(engine):
    require_admin()
    with engine.connect() as conn:
        return sorted(conn.scalars(select(audit.c.event).distinct()), key=str.casefold)


def _workflows(engine):
    require_admin()
    label = _audit_payload(engine)['origin'].as_string()
    with engine.connect() as conn:
        return sorted(filter(None, conn.scalars(select(label).distinct())), key=str.casefold)


def _audit_entries(engine, *, user='', candidate='', action='', workflow='', workspace='', dates=(), applied_by='',
                   hide_sign_ins=False, offset=0, limit=None, include_total=False, all_names=False):
    require_admin()
    query = select(audit).order_by(audit.c.created_at.desc(), audit.c.id.desc())
    if user.strip():
        query = query.where(func.lower(audit.c.actor).contains(user.strip().lower(), autoescape=True))
    if action == 'Other activity':
        query = query.where(audit.c.event.not_in(ACTIONS))
    elif action:
        query = query.where(audit.c.event == action)
    if workflow:
        query = query.where(_audit_payload(engine)['origin'].as_string() == workflow)
    if dates:
        start = datetime.combine(dates[0], time.min, SGT).astimezone(timezone.utc)
        query = query.where(audit.c.created_at >= start.isoformat())
        if len(dates) == 2:
            end = datetime.combine(dates[1] + timedelta(days=1), time.min, SGT).astimezone(timezone.utc)
            query = query.where(audit.c.created_at < end.isoformat())
    if applied_by:
        recorded = func.coalesce(_audit_payload(engine)['applied_by'].as_string(), '')
        matches = recorded == applied_by
        if applied_by == 'User':
            matches = or_(matches, and_(recorded == '', audit.c.event.in_(activity_details.USER_EVENTS)))
        query = query.where(matches)
    if hide_sign_ins:
        query = query.where(audit.c.event.not_in(activity_details.SIGN_IN_EVENTS))
    needle = candidate.strip().casefold()
    now = datetime.now(timezone.utc)
    with engine.connect() as conn:
        if workspace:
            query = query.where(activity_details.workspace_filter(conn, _audit_payload(engine), workspace))
        matches_person = activity_details.person_matcher(conn, needle) if needle else None

        def matching(statement):
            for raw in conn.execute(statement).mappings():
                entry = dict(raw)
                detail = json.loads(entry['detail'])
                entry['payload'] = detail if isinstance(detail, dict) else {}
                entry['action_label'] = _activity_action(entry, now)
                if not needle or matches_person(entry['payload']):
                    yield entry

        if needle:
            results = matching(query)
            end = offset + limit if limit is not None else None
            if not include_total:
                return activity_details.enrich(conn, list(islice(results, offset, end)), all_names=all_names)
            entries, count = [], 0
            for position, entry in enumerate(results):
                count += 1
                if position >= offset and (end is None or position < end):
                    entries.append(entry)
            return activity_details.enrich(conn, entries, all_names=all_names), count
        page = query.offset(offset)
        if limit is not None:
            page = page.limit(limit)
        entries = activity_details.enrich(conn, list(matching(page)), all_names=all_names)
        if include_total:
            total = conn.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
            return entries, total
        return entries


def _audit_time(value):
    return datetime.fromisoformat(value).astimezone(SGT).strftime('%d %b %Y, %H:%M:%S')


def activity_csv(store, engine, workspace, view, *, filters=None):
    """Export retained log fields only; never export job inputs or credentials."""
    validate_workspace(workspace)
    if view == 'Research history':
        from sourcing.research_activity import run_summary
        columns = ['Time', 'Type', 'Workspace', 'User', 'Activity', 'Status', 'Detail', 'Record ID',
                   'Processed', 'Targets', 'Results', 'Search attempts', 'Page-read attempts', 'Duration', 'Errors']
        rows = []
        for r in store.list(jobs, workspace):
            run = run_summary(r)
            detail = '\n'.join(filter(None, [run['operation'] if r.get('kind') == 'contact' else '',
                                              run['message'], *run['errors']]))
            rows.append(dict(zip(columns, [run['at'], 'Research run', workspace, run['actor'], run['research'],
                run['status'], detail, run['id'], run['completed'], run['total'], run['results'], run['searches'],
                run['reads'], run['duration'], run['error_count']])))
    elif view == 'Email history':
        from outreach.database import OUTLOOK_SYNC_BATCH_PREFIX, recent_activity
        from prism.testing import is_test_instance
        frame = recent_activity(engine, 'Founder' if workspace == 'founders' else 'Judge', limit=None)
        columns = ['Time', 'Workspace', 'Name', 'Email', 'From', 'Recorded by', 'Method', 'Result', 'Subject', 'Error']
        rows = []
        for r in frame.to_dict('records'):
            sent_at = pd.Timestamp(r['sent_at'])
            sent_at = sent_at.tz_localize('UTC') if sent_at.tzinfo is None else sent_at.tz_convert('UTC')
            method = 'Simulated send' if is_test_instance() else {
                'graph': 'Historical in-app send', 'outlook': 'Outlook desktop (user confirmed)',
                'outlook_classic': 'Outlook Classic (user confirmed)',
                'outlook_draft': 'Downloaded draft (user confirmed)',
                'outlook_web': 'Outlook web (user confirmed)'}.get(r['mode'], r['mode'])
            if not is_test_instance() and r['campaign_ref'].startswith(OUTLOOK_SYNC_BATCH_PREFIX):
                method = 'Outlook Classic (Sent Items)'
            rows.append(dict(zip(columns, [sent_at.isoformat(), workspace, r['name'], r['recipient_email'],
                r['sender_email'], r['recorded_by'], method, r['status'], r['subject'], r['error_message']])))
    elif view == 'User activity':
        columns = ['Time', 'Time (SGT)', 'Workspace', 'User', 'Activity', 'Origin', 'Applied by',
                   'Candidates', 'Details', 'Stored details', 'Record ID']
        rows = [dict(zip(columns, [r['created_at'], _audit_time(r['created_at']),
            WORKSPACES.get(r['workspace'], ''), r['actor'], r['action_label'],
            r['payload'].get('origin', ''), r['applied_by'],
            ' · '.join(f"{p['name']} ({p['id']})" for p in r['people']), r['details'], r['detail'], r['id']]))
                for r in _audit_entries(engine, **(filters or {}), all_names=True)]
    else:
        raise ValueError('Unknown activity view.')
    frame = pd.DataFrame(rows, columns=columns).sort_values('Time', ascending=False, kind='stable')
    # CSV quoting does not prevent spreadsheet formula execution in log text.
    def text(value):
        value = '' if value is None else str(value)
        return "'" + value if value.lstrip().startswith(('=', '+', '-', '@')) or value.startswith(('\t', '\r', '\n')) else value
    return frame.map(text).to_csv(index=False).encode('utf-8-sig')


def activity_xlsx(engine, *, filters=None):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    entries = _audit_entries(engine, **(filters or {}), all_names=True)
    workbook = Workbook(write_only=True)

    def add_sheet(title, headings, widths, rows):
        sheet = workbook.create_sheet(title)
        sheet.freeze_panes = 'A2'
        for index, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(index)].width = width
        header = [WriteOnlyCell(sheet, value=heading) for heading in headings]
        for cell in header:
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = PatternFill('solid', fgColor='2459BB')
        sheet.append(header)
        last_row = 1
        for values in rows:
            cells = []
            for value in values:
                if isinstance(value, datetime):
                    cell = WriteOnlyCell(sheet, value=value)
                    cell.number_format = 'dd mmm yyyy hh:mm:ss'
                else:
                    cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub('', str(value or '')))
                    cell.data_type = 's'
                cells.append(cell)
            sheet.append(cells)
            last_row += 1
        sheet.auto_filter.ref = f'A1:{get_column_letter(len(headings))}{last_row}'

    add_sheet('User activity', ('Time (SGT)', 'User', 'Workspace', 'Action', 'Workflow', 'Applied by',
                               'Candidates', 'Details', 'Record ID', 'Stored details'),
              (25, 34, 21, 34, 29, 16, 35, 60, 39, 42),
              ((datetime.fromisoformat(row['created_at']).astimezone(SGT).replace(tzinfo=None), row['actor'],
                WORKSPACES.get(row['workspace'], ''), row['action_label'], row['payload'].get('origin', ''),
                row['applied_by'], ', '.join(person['name'] for person in row['people']), row['details'], row['id'],
                '' if row['payload'].get('candidates') else row['detail']) for row in entries))
    add_sheet('Candidate details', ('Record ID', 'Candidate', 'Candidate ID', 'Source', 'Field', 'Before', 'After'),
              (39, 29, 30, 35, 25, 37, 37),
              ((row['id'], person['name'], person['id'], person.get('source'), field.get('field'), field.get('before'),
                field.get('after')) for row in entries for person in row['people'] for field in person.get('fields') or [{}]))
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _render_user_activity(store, engine, key):
    from prism.downloads import prepare_download
    from sourcing.table import readonly_table, render_table

    st.title('User activity')
    st.caption('User activity across both workspaces.')
    filter_keys = {name: f'{key}:filter:{name}' for name in (
        'user', 'candidate', 'action', 'workflow', 'workspace', 'applied_by', 'dates', 'hide_sign_ins')}
    reset = {widget: {'dates': (), 'hide_sign_ins': False}.get(name, '') for name, widget in filter_keys.items()}
    with st.container(key='activity_filter_bar', horizontal=True, vertical_alignment='bottom', gap='small'):
        user = st.text_input('User', type='search', key=filter_keys['user'], placeholder='Signed-in account', width='stretch')
        candidate = st.text_input('Candidate', type='search', key=filter_keys['candidate'],
                                  placeholder='Name or candidate ID', width='stretch')
        with st.popover('Filters', icon=':material/filter_list:', key=key + ':filter_menu'):
            action = st.selectbox('Action', ['', *_recorded_actions(engine)], key=filter_keys['action'],
                                  format_func=lambda value: value or 'All actions')
            workflow = st.selectbox('Workflow', ['', *_workflows(engine)], key=filter_keys['workflow'],
                                    format_func=lambda value: value or 'All workflows')
            area = st.selectbox('Workspace', ['', *WORKSPACES], key=filter_keys['workspace'],
                                format_func=lambda value: WORKSPACES.get(value, 'All workspaces'))
            applied = st.selectbox('Applied by', ['', 'User', 'PRISM'], key=filter_keys['applied_by'],
                                   format_func=lambda value: value or 'User or PRISM',
                                   help='PRISM marks automatic changes. Some entries do not record this.')
            dates = st.date_input('Date range (SGT)', key=filter_keys['dates'], value=(), format='DD/MM/YYYY')
            hide_sign_ins = st.toggle('Hide sign-ins and sign-outs', key=filter_keys['hide_sign_ins'])
        columns = display_controls(store, AUDIT_COLUMNS, key=key, preference='user_activity_columns', reset=reset)
    filters = dict(user=user, candidate=candidate, action=action, workflow=workflow, workspace=area,
                   applied_by=applied, dates=dates, hide_sign_ins=hide_sign_ins)

    if st.session_state.get(key + ':filters') != filters:
        st.session_state.update({key + ':filters': filters, key + ':offset': 0, key + ':selected': ''})
    offset = st.session_state.get(key + ':offset', 0)
    shown, total = _audit_entries(engine, **filters, offset=offset, limit=PAGE_SIZE, include_total=True)
    if offset >= total and offset:
        st.session_state.update({key + ':offset': 0, key + ':selected': ''})
        st.rerun()
    if shown:
        rows = [{'id': r['id'], 'at': r['created_at'], '_display': {'at': _audit_time(r['created_at'])},
                 'actor': r['actor'], 'event': r['action_label'], 'workspace': WORKSPACES.get(r['workspace'], ''),
                 'candidate': r['people'][0]['name'] if len(r['people']) == 1 else (
                     f"{r['people_count']:,} candidates" if r['people_count'] else ''),
                 'details': r['details'], 'origin': r['payload'].get('origin', ''),
                 'applied_by': r['applied_by']} for r in shown]

        def open_entry(identifier):
            st.session_state[key + ':selected'] = identifier
            st.rerun()

        render_table(rows, columns, key=f'{key}:grid:{offset}', selectable=False, label='User activity logs',
                     on_row_open=open_entry, open_on_click=True)
    else:
        st.info('No user activity matches these filters.')
    def download():
        prepare_download('Download activity log Excel', lambda: activity_xlsx(engine, filters=filters),
                         file_name='prism-user-activity.xlsx', mime=XLSX_MIME, key=key + ':export',
                         help='Download all retained activity that matches these filters.')

    table_footer(key=key, offset=offset, shown=len(shown), total=total, download=download)
    selected = st.session_state.get(key + ':selected')
    entry = next((r for r in shown if r['id'] == selected), None)
    if entry:
        st.subheader(entry['action_label'])
        if run_id := entry['payload'].get('run_id'):
            st.caption('Research run ' + run_id)
        if entry['payload'].get('candidates'):
            rows = [{'candidate': person['name'], 'candidate_id': person['id'], 'source': person.get('source', ''), **field}
                    for person in entry['people'] for field in person.get('fields') or [{}]]
            headings = {'Candidate': 'candidate', 'Candidate ID': 'candidate_id', 'Source': 'source'}
            if any('field' in row for row in rows):
                headings.update({'Field': 'field', 'Before': 'before', 'After': 'after'})
            readonly_table(rows, headings, key=key + ':detail:' + entry['id'], label='Activity details')
        elif entry['event'] == SYNC_ACTIVITY:
            if warning := entry['payload'].get('warning'):
                st.text(warning)
            counts = entry['payload'].get('counts', {})
            for kind, label in SYNC_COUNTS.items():
                if count := counts.get(kind):
                    st.text(f'{label} · {count:,}')
        elif records := activity_details.saved_records(entry['payload']):
            changes = entry['payload'].get('changes') or []
            readonly_table([{'before': '', 'after': '', **change, 'count': f"{change['count']:,}"} for change in changes],
                           {'Change': 'field', 'Before': 'before', 'After': 'after', 'Records': 'count'},
                           key=key + ':changes:' + entry['id'], label='Changes')
            with engine.connect() as conn:
                names = activity_details.saved_names(conn, entry['payload'])
            rows = [{'record_name': names.get((table, identifier)) or 'No longer available',
                     'list': activity_details.SAVED_LISTS.get(table, table), 'record': identifier}
                    for table, identifiers in records.items() for identifier in identifiers]
            readonly_table(rows, {'Name': 'record_name', 'List': 'list', 'Record ID': 'record'},
                           key=key + ':detail:' + entry['id'], label='Saved records')
        else:
            if entry['people']:
                st.text(entry['people'][0]['name'])
            if entry['details']:
                st.text(entry['details'])
            readonly_table(activity_details.stored_fields(entry['payload']), {'Field': 'field', 'Value': 'value'},
                           key=key + ':detail:' + entry['id'], label='Activity details')


def render(store, engine, workspace, *, view):
    if view == 'User activity':
        require_admin()
        _render_user_activity(store, engine, 'prism:user_activity')
        return
    from prism.downloads import prepare_download
    from sourcing.research_activity import render as render_research_history

    def download():
        prepare_download('Download activity log CSV', lambda: activity_csv(store, engine, workspace, 'Research history'),
                         file_name=f'{workspace}-research-history.csv', mime='text/csv',
                         key='prism:download_activity:' + workspace + ':Research history',
                         help=f'Download all retained research runs for {WORKSPACES[workspace]}.')

    render_research_history(store, workspace, download=download)
