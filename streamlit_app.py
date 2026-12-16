"""Single PRISM entry point: sourcing, reviewed contacts and manual outreach."""
from prism.runtime import configure, prepare_runtime

configure()

import streamlit as st
import os
from pathlib import Path

from prism.testing import is_test_instance
has_response_token = 'respond' in st.query_params
preview_response = not has_response_token and st.query_params.get('preview-response') == '1'
public_response = has_response_token or os.getenv('PRISM_RESPONSES_ONLY', '').lower() == 'true'
response_page = public_response or preview_response
st.set_page_config(page_title='LKYGBPC invitation response' if response_page else 'PRISM TEST' if is_test_instance() else 'PRISM',
                   page_icon=Path(__file__).parent / 'assets/prism-icon-small.svg', layout='centered' if response_page else 'wide',
                   initial_sidebar_state='collapsed' if response_page else 'auto')
if preview_response:
    from prism.responses_ui import render_preview
    render_preview()
    st.stop()
if public_response:
    # A narrow bearer-link page, with no authenticated PRISM navigation.
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from prism.runtime import active_database_url
    from prism.responses_ui import render_public
    @st.cache_resource
    def response_engine(url):
        options = ({'connect_args': {'check_same_thread': False, 'timeout': 30}}
                   if make_url(url).get_backend_name() == 'sqlite' else
                   {'pool_size': 2, 'max_overflow': 1, 'pool_recycle': 1800})
        return create_engine(url, pool_pre_ping=True, **options)
    tokens = st.query_params.get_all('respond')
    render_public(response_engine(active_database_url()), tokens[0] if len(tokens) == 1 else '')
    st.stop()
from prism.access import cloud_mode, iap_auth, sign_in_gate
if cloud_mode() and iap_auth():
    from prism.idle import RESUME_QUERY, recover_draft, render_idle
    resuming = st.query_params.get(RESUME_QUERY) == '1'
    saved_draft = render_idle(resume=resuming)
    principal = sign_in_gate()
    if resuming:
        if saved_draft is None:
            st.stop()
        st.session_state.update(recover_draft(saved_draft, principal.email))
        del st.query_params[RESUME_QUERY]
else:
    sign_in_gate()
prepare_runtime()
from prism.shell import run
run()
