"""Lightweight cloud-only notices; large tables refresh only on user action."""
import streamlit as st
from sqlalchemy import select

from prism.access import actor
from prism.collaboration import audit


def latest_shared_change(engine):
    with engine.connect() as conn:
        return conn.scalar(select(audit.c.id).where(audit.c.actor != actor())
                           .order_by(audit.c.created_at.desc(), audit.c.id.desc()).limit(1))


def acknowledge_changes(engine):
    st.session_state['prism:shared_data_seen'] = latest_shared_change(engine)


@st.fragment(run_every=60)
def shared_data_notice(engine):
    try:
        latest = latest_shared_change(engine)
    except ValueError:
        st.rerun(scope='app')  # Re-enter the sign-in gate if access expired.
    baseline = st.session_state.setdefault('prism:shared_data_seen', latest)
    if baseline != latest:
        st.info('Shared records changed in another session. Refresh to load the latest information.')
        from prism.settings_form import leave
        if st.button('Refresh shared data', key='prism:refresh_shared_data', on_click=leave, args=(_refresh, latest),
                     help='Reload shared records and close open windows. Unsaved edits will be discarded.'):
            st.rerun(scope='app')


def _refresh(latest):
    from prism.dialogs import clear_requests
    from sourcing.ui import refresh_tables
    clear_requests()
    refresh_tables()
    for prefix in ('founder', 'judge'):
        st.session_state.pop(prefix + ':status_versions', None)
    st.session_state['prism:shared_data_seen'] = latest
