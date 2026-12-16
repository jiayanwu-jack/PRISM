"""Audience-scoped draft and selection state, without mailbox credentials."""
from copy import deepcopy
import streamlit as st

DEFAULT_SENDER_EMAIL = ''
DEFAULT_DELIVERY_METHOD = 'Outlook Classic'
DELIVERY_METHODS = ('Outlook Classic', 'Outlook desktop app')
SENDER_DEFAULT_KEY = 'outreach:default_sender_email'
DEFAULTS = {'active_workspace': 'Founder', 'outlook_sender_email': DEFAULT_SENDER_EMAIL}
for prefix in ('founder', 'judge'):
    DEFAULTS.update({f'{prefix}_selected_contact_ids': [], f'{prefix}_workspace_tab': 'Contacts',
                     f'{prefix}_send_step': 'Recipients',
                     f'{prefix}_delivery_method': DEFAULT_DELIVERY_METHOD})


def initialise_state():
    for key, value in DEFAULTS.items():
        st.session_state.setdefault(key, deepcopy(value))
    for prefix in ('founder', 'judge'):
        if st.session_state[f'{prefix}_delivery_method'] == 'Download draft':
            st.session_state[f'{prefix}_delivery_method'] = 'Outlook desktop app'
        if st.session_state[f'{prefix}_delivery_method'] not in DELIVERY_METHODS:
            st.session_state[f'{prefix}_delivery_method'] = DEFAULT_DELIVERY_METHOD


def default_sender(store):
    return str(store.pref(SENDER_DEFAULT_KEY, DEFAULT_SENDER_EMAIL) or DEFAULT_SENDER_EMAIL).strip()


def sync_sender_default(store):
    """Follow saved defaults while retaining a deliberate session override."""
    saved = default_sender(store)
    previous = st.session_state.get('outlook_sender_default', DEFAULT_SENDER_EMAIL)
    current = st.session_state.get('outlook_sender_email', '')
    if not current or current == previous:
        st.session_state['outlook_sender_email'] = saved
    st.session_state['outlook_sender_default'] = saved


def sender_address(value):
    from .database import EMAIL_PATTERN
    address = value.strip()
    if not EMAIL_PATTERN.fullmatch(address):
        raise ValueError('Enter a valid default sender email address.')
    return address


def save_default_sender(store, value, *, expected=None):
    from prism.access import require_admin
    require_admin()
    address = sender_address(value)
    store.save_pref(SENDER_DEFAULT_KEY, address, expected=expected)
    st.session_state['outlook_sender_default'] = address
    st.session_state['outlook_sender_email'] = address
