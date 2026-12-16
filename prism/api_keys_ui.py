"""API key management for signed-in PRISM users."""

import streamlit as st

from prism import access, api_keys, user_access


def _approve(engine):
    accounts = api_keys.verified_accounts(engine)
    if not accounts:
        st.info('The user must sign in to PRISM before you can approve access.')
        return
    with st.form('prism:approve_api_key', border=False, enter_to_submit=False):
        with st.container(horizontal=True, vertical_alignment='bottom', gap='small'):
            owner = st.selectbox('User', accounts, index=None, width=240,
                                 placeholder='Choose a signed-in account')
            label = st.text_input('API name', max_chars=100, width=185)
            workspace = st.selectbox('Workspace', tuple(user_access.WORKSPACES), width=120,
                                     format_func=user_access.WORKSPACES.get)
            days = st.selectbox('Expiry', [30, 60, 90], index=2, width=100,
                                format_func=lambda value: f'{value} days')
            submit = st.form_submit_button('Approve API access', type='primary')
        if submit:
            if owner is None:
                st.error('Choose a user before approving API access.')
                return
            try:
                api_keys.approve(engine, owner, label, workspace, days)
                st.success('Access approved. You or the approved user can generate the key from the pending row.')
            except ValueError as exc:
                st.error(str(exc))


def _example(base):
    with st.expander('Use the API key'):
        st.write('Run this cell in Jupyter or VS Code and paste your Judges API key when prompted.')
        st.code(f'''# %%
import json
from getpass import getpass
from urllib.request import Request, urlopen

api_key = getpass("Paste your Judges API key: ").strip()
request = Request(
    "{base}/v1/workspaces/judges/candidate-count?status=accepted",
    headers={{"Authorization": f"Bearer {{api_key}}"}},
)

with urlopen(request, timeout=30) as response:
    count = json.load(response)["count"]

print(f"Accepted judges: {{count}}")''', language='python')
        st.caption('Status counts require Outreach contacts access in the Judges workspace.')


@st.dialog('Copy API key', width='medium', dismissible=False)
def _show_key(token, owner):
    st.write(f'API key for {owner}')
    st.code(token, language=None)
    if st.button('Done', type='primary'):
        st.rerun()


@st.dialog('Save existing API key')
def _save_existing(engine, identifier):
    st.write('Paste the original key from your integration or secret manager to enable Show key.')
    with st.form('prism:save_existing_api_key', clear_on_submit=True, border=False, enter_to_submit=False):
        token = st.text_input('Original key', type='password', max_chars=100)
        if st.form_submit_button('Save key', type='primary'):
            try:
                api_keys.save_existing(engine, identifier, token)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.rerun()


@st.dialog('Delete revoked key record')
def _confirm_delete(engine, identifier, label):
    st.write(f'Permanently delete the revoked key record for {label}? PRISM retains the audit history.')
    with st.container(horizontal=True, gap='small'):
        if st.button('Cancel'):
            st.rerun()
        if st.button('Delete record permanently', type='primary'):
            try:
                api_keys.delete_revoked(engine, identifier)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.rerun()


def _key_actions(engine, row, status, principal):
    identifier = row['id']
    display = None
    if status == 'Pending' and st.button('Generate key', key='prism:generate_api_key:' + identifier, type='primary'):
        display = api_keys.claim
    if status == 'Active':
        if row['can_reveal']:
            if st.button('Show key', key='prism:show_api_key:' + identifier):
                display = api_keys.reveal
        elif st.button('Save existing key', key='prism:save_api_key:' + identifier):
            _save_existing(engine, identifier)
    if display:
        try:
            token = display(engine, identifier)
        except ValueError as exc:
            st.error(str(exc))
        else:
            _show_key(token, row['owner'])
    if status in {'Active', 'Pending'} and st.button('Revoke access', key='prism:revoke_api_key:' + identifier):
        try:
            api_keys.revoke(engine, identifier)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.rerun()
    if status == 'Revoked' and principal.admin and st.button('Delete record', key='prism:delete_api_key:' + identifier):
        _confirm_delete(engine, identifier, row['label'])


def render(engine):
    principal = access.current()
    if principal is None:
        return
    st.title('API access')
    st.caption('API keys allow scripts to read candidates from one PRISM workspace.')
    base = api_keys.api_url()
    st.code(base, language=None)
    _example(base)
    if principal.admin:
        with st.expander('Approve access'):
            _approve(engine)

    records = api_keys.records(engine)
    if not records:
        st.info('There are no API key approvals yet.')
        return
    stamp = api_keys.comparison_time(engine)
    for row in records:
        expired = row['expires_at'] <= stamp or (not row['claimed'] and row['claim_until'] <= stamp)
        if row['revoked_at']:
            status = 'Revoked'
        elif expired:
            status = 'Expired'
        else:
            status = 'Active' if row['claimed'] else 'Pending'
        workspace = user_access.WORKSPACES[row['workspace']]
        last_used = row['last_used_at'].strftime('%Y-%m-%d %H:%M UTC') if row['last_used_at'] else 'Never'
        expiry = row['expires_at'].strftime('%Y-%m-%d %H:%M UTC')
        with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center',
                          gap='small'):
            with st.container(width='content', gap='xxsmall'):
                st.text(f'{row["label"]} · {workspace} · {status}')
                if status == 'Pending':
                    deadline = row['claim_until'].strftime('%Y-%m-%d %H:%M UTC')
                    st.caption(f'{row["owner"]} · Generate by {deadline}')
                else:
                    st.caption(f'{row["owner"]} · Key {row["id"][:8]} · Expires {expiry} · Last used {last_used}')
            if status in {'Active', 'Pending'} or (status == 'Revoked' and principal.admin):
                with st.container(horizontal=True, width='content', gap='small'):
                    _key_actions(engine, row, status, principal)
