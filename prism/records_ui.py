"""Records, exports, and backups in one Settings section."""

from pathlib import Path

import pandas as pd
import streamlit as st

from prism import activity, feedback_ui
from prism.access import cloud_mode, is_admin, require_admin
from prism.downloads import prepare_download
from prism.runtime import RUNTIME_DIR
from sourcing.config import WORKSPACES
from sourcing.store import candidates


SECTION = 'Records & backups'
USER_ACTIVITY = 'User activity'
RESEARCH_HISTORY = 'Research history'
FEEDBACK = 'Feedback records'
EXPORTS = 'Exports & backups'


def view_key(workspace):
    return 'prism:records_view:' + workspace


def render(store, engine, workspace, actor):
    view = RESEARCH_HISTORY
    if is_admin():
        views = [USER_ACTIVITY, RESEARCH_HISTORY, FEEDBACK, EXPORTS]
        key = view_key(workspace)
        if key not in st.session_state:
            st.session_state[key] = st.session_state.get('prism:activity_view:' + workspace, USER_ACTIVITY)
        if st.session_state[key] not in views:
            st.session_state[key] = USER_ACTIVITY
        view = st.segmented_control('Records & backups view', views, required=True, key=key, persist_state='session',
                                    width='content', label_visibility='collapsed')
    if view == FEEDBACK:
        feedback_ui.review(engine)
    elif view == EXPORTS:
        _exports_and_backups(store, engine, workspace, actor)
    else:
        activity.render(store, engine, workspace, view=view)


def _exports_and_backups(store, engine, workspace, actor):
    require_admin()
    st.title(EXPORTS)
    st.subheader('Download candidates')
    st.caption('Export the current Candidates pool for ' + WORKSPACES[workspace] + '.')
    prepare_download('Download candidates CSV',
        lambda: pd.DataFrame(store.list(candidates, workspace)).drop(columns=['_revision'], errors='ignore')
            .to_csv(index=False).encode('utf-8-sig'),
        file_name=f'{workspace}-candidates.csv', mime='text/csv', key='prism:download_candidates:' + workspace,
        help='Download all current candidates in this workspace, including their saved profile and research fields.')

    st.subheader('PRISM backups')
    st.caption('Backups cover both workspaces in this PRISM instance.')
    if cloud_mode():
        st.caption('Shared records are stored in Cloud SQL. Portable exports are saved in the private backup bucket. The credential encryption key stays in Secret Manager.')
        st.caption('Cloud SQL automated backups and point-in-time recovery must also be enabled by the administrator.')
        if st.button('Create cloud export', icon=':material/backup:', type='primary'):
            from prism.cloud_storage import create_cloud_backup
            try:
                with st.spinner('Saving cloud export…'):
                    uri = create_cloud_backup(engine)
                store.log(workspace, 'Cloud export created', uri, actor)
                st.success('Cloud export saved to ' + uri)
            except Exception:
                st.error('The cloud export could not be saved. Ask the administrator to check the bucket configuration and access permissions.')
        return

    from prism.backups import create_backup
    st.caption('PRISM keeps its live data on this computer. Backups include the shared database and the research credential key.')
    st.code(str(RUNTIME_DIR), language=None)
    if st.button('Create backup', icon=':material/backup:', type='primary'):
        backup = create_backup()
        store.log(workspace, 'Backup created', backup.name, actor)
        st.success('Backup created.')
        st.session_state['prism:last_backup'] = str(backup)
    if saved := st.session_state.get('prism:last_backup'):
        path = Path(saved)
        if path.is_file():
            prepare_download('Download backup', path.read_bytes, file_name=path.name,
                             mime='application/zip', key='prism:download_backup')
