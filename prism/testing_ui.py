"""Test-only tools with the same managed-dialog lifecycle as the main app."""
import csv
from io import StringIO

import streamlit as st
from prism.dialogs import managed_dialog, close as close_dialog, opened, closed, clear_requests, epoch
from prism.testing import require_test_store, clear_test_history, reset_test_data


def request(action):
    clear_requests()
    opened()
    st.session_state['prism:test_action'] = action


def dismiss():
    if st.session_state.pop('prism:test_action', None):
        closed()


def sample_csv(workspace):
    from sourcing.candidate_import import template_columns
    output = StringIO()
    writer = csv.DictWriter(output, fieldnames=template_columns(workspace))
    writer.writeheader()
    for index in range(1, 4):
        writer.writerow({'First name': 'Test', 'Last name': f'{"Founder" if workspace == "founders" else "Judge"} {index}',
            'Organisation': f'Example Organisation {index}', 'Source': 'PRISM test sample',
            'Country/region': 'Singapore', 'Sector': 'Education', 'Email': f'{workspace}.{index}@example.org',
            'Source URL': 'https://example.org',
            **({'Student status': 'Current student'} if workspace == 'founders' else {'Judge history': 'New judge'})})
    return output.getvalue().encode('utf-8-sig')


def testing_tools(store, manager, workspace):
    require_test_store(store)
    st.title('Testing tools')
    st.caption('These controls affect only this test app. Research uses configured provider accounts with hard test caps; resetting data keeps usage counters and API keys.')
    from sourcing.store import jobs
    active = [row for w in ('founders', 'judges') for row in store.list(jobs, w) if row['status'] in {'queued', 'running'}]
    st.write('Search limits: 3 current or pending candidates per source, 3 sources per run, and 3 candidates per profile-enrichment run. Email sending is simulated.')
    st.button('Stop test searches', disabled=not active, key='test_stop:' + str(epoch()),
        on_click=request, args=('stop',), help='Stop all queued and running research in both test workspaces; keep completed results.')
    st.button('Clear search and activity history', disabled=bool(active), key='test_history:' + str(epoch()),
        on_click=request, args=('history',), help='Clear test research runs, progress, email history and activity/audit logs. Keep working lists and pending results.')
    st.button('Reset test data to seed sources', disabled=bool(active), key='test_reset:' + str(epoch()),
        on_click=request, args=('reset',), help='Restore the original seed sources and empty candidate/Outreach lists, pending results, history and template edits.')
    st.download_button('Download sample test candidates CSV', sample_csv(workspace),
        file_name=workspace + '-test-candidates.csv', mime='text/csv',
        help='Three fictitious candidates to import through Candidates pool. This does not add records automatically.')
    action = st.session_state.get('prism:test_action')
    if not action:
        return

    @managed_dialog('Confirm test cleanup', width='medium', on_dismiss=dismiss)
    def confirmation():
        require_test_store(store)
        descriptions = {'stop': 'Stop all queued and running searches in both test workspaces. Saved results remain available.',
            'history': 'Clear search, email, activity and audit history in both test workspaces. Sources, candidates, Outreach lists, templates and pending results are kept.',
            'reset': 'Restore the original seed sources in both test workspaces. Candidates, Outreach lists, pending results, history and template edits will be deleted. API keys, settings and usage counters are kept.'}
        st.write(descriptions[action])
        if st.button('Confirm', type='primary', key='test_confirm:' + action):
            try:
                if action == 'history':
                    clear_test_history(store)
                    message = 'Test search and activity history cleared.'
                elif action == 'reset':
                    count = reset_test_data(store)
                    message = f'Test data reset. {count} seed sources restored; candidate and Outreach lists are empty.'
                else:
                    for w in ('founders', 'judges'):
                        for row in store.list(jobs, w):
                            if row['status'] in {'queued', 'running'}:
                                manager.cancel(w, row['id'])
                    message = 'Test searches stopped. Saved results retained.'
            except ValueError as exc:
                st.error(str(exc))
                return
            keep = {'workspace', 'screen', 'active_workspace', 'prism:workspace_picker', 'prism:settings_section', 'prism:identity',
                    'dialog_epoch', 'search_action_revision', 'table_generation'}
            clear_requests()
            for key in list(st.session_state):
                if key not in keep:
                    st.session_state.pop(key, None)
            from sourcing.ui import refresh_tables
            refresh_tables()
            st.session_state.flash = message
            st.rerun()
        if st.button('Cancel', key='test_cancel:' + action):
            close_dialog()
    confirmation()
