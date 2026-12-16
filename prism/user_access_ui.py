"""Administrator controls for online PRISM admission and tab access."""
from datetime import datetime
from zoneinfo import ZoneInfo

import streamlit as st

from prism import user_access
from prism.access import emails, require_admin
from prism.settings_form import Draft, picked, remember

OPEN, RESTRICTED = 'Open access', 'Restricted access'


def render(engine):
    require_admin()
    policy = user_access.snapshot(engine)
    revision = policy['revision']
    administrators = emails('PRISM_ADMIN_EMAILS')
    recent = user_access.recent_users(engine)
    users = policy['users']
    approved = sorted(email for email, grant in users.items() if not grant['revoked'] and user_access.has_rights(grant))
    st.title('User management')
    if policy['restricted']:
        st.caption('Restricted access is active. Approved users can use their assigned tabs and modules.')
    else:
        st.caption('Open access is active. Any verified Google account can use PRISM with standard permissions.')

    manage = 'prism:manage_user'
    selected = st.session_state.get(manage) or ''
    if selected in administrators:  # They became an administrator, whose access is not managed here.
        selected = st.session_state[manage] = ''
    grant = users.get(selected, {'tabs': {}, 'modules': [], 'revoked': False})
    draft = Draft('prism:settings:users:' + selected, {
        'mode': RESTRICTED if policy['restricted'] else OPEN, 'email': selected, 'revoked': grant['revoked'],
        'tabs': {workspace: {tab: tab in grant['tabs'].get(workspace, []) for tab in user_access.TABS}
                 for workspace in user_access.WORKSPACES},
        'modules': {module: module in grant['modules'] for module in user_access.MODULES}})
    with st.container(border=True, gap='small'):
        draft.field(st, 'segmented_control', 'Access mode', 'mode', (OPEN, RESTRICTED), required=True)
        st.caption('Restricted access will admit administrators and the following approved users.')
        st.text(', '.join(approved) if approved else 'No additional users approved.')

    st.subheader('Accounts')
    query = st.text_input('Find an account', placeholder='Search by Google email', key='prism:find_user')
    accounts = sorted(email for email in users.keys() | recent.keys() | administrators
                      if query.strip().casefold() in email)
    if accounts:
        rows = []
        for email in accounts:
            grant = users.get(email)
            status = ('Administrator' if email in administrators else 'Blocked' if grant and grant['revoked']
                      else 'Approved' if email in approved else 'No saved permissions')
            stamp = recent.get(email)
            allowed = [label for workspace, label in user_access.WORKSPACES.items()
                       if email in administrators or grant and grant['tabs'].get(workspace)]
            allowed += [module for module in user_access.MODULES if email in administrators or grant and module in grant['modules']]
            rows.append({'Google email': email, 'Saved access': status, 'Workspaces and modules': ', '.join(allowed),
                         'Last sign-in (SGT)': datetime.fromisoformat(stamp).astimezone(ZoneInfo('Asia/Singapore'))
                         .strftime('%d %b %Y, %H:%M') if stamp else ''})
        st.dataframe(rows, hide_index=True, width='stretch')
    editable = [email for email in accounts if email not in administrators]
    st.selectbox('Account to manage', list(dict.fromkeys(['', *([selected] if selected else []), *editable])), key=manage,
                 format_func=lambda value: value or 'Add a Google account', on_change=picked, args=(manage,))
    remember(manage)
    with st.container(border=True, gap='small'):
        draft.field(st, 'text_input', 'Google sign-in email', 'email', disabled=bool(selected), undo=False)
        for column, (workspace, label) in zip(st.columns(2), user_access.WORKSPACES.items()):
            with column:
                st.markdown(f'**{label}**')
                for tab in user_access.TABS:
                    draft.field(st, 'checkbox', tab, f'tabs.{workspace}.{tab}', report=f'{label}: {tab}')
        st.markdown('**Judging & evaluation**')
        for column, module in zip(st.columns(2), user_access.MODULES):
            draft.field(column, 'checkbox', module, f'modules.{module}', help=f'All pages of {module}, including its settings.')
        draft.field(st, 'checkbox', ':red[Block access]', 'revoked', report='Block access',
                    help='Applies when Restricted access is active.')

    def save(values):
        tabs = {workspace: [tab for tab, allowed in row.items() if allowed] for workspace, row in values['tabs'].items()}
        modules = [module for module, allowed in values['modules'].items() if allowed]
        account = {'email': values['email'], 'tabs': tabs, 'modules': modules, 'revoked': values['revoked']}
        if all(values[name] == draft.saved[name] for name in ('email', 'tabs', 'modules', 'revoked')):
            account = {}
        elif not selected and values['email'].casefold() in users:
            raise ValueError('This account already has saved permissions. Choose it in Account to manage to change them.')
        mode = values['mode'] == RESTRICTED if values['mode'] != draft.saved['mode'] else None
        user_access.save(engine, expected=revision, restricted=mode, **account)
        return values

    draft.finish(f'User management: {selected}' if selected else 'User management', save, typed=True,
                 effect='Applies the next time each person opens a page.',
                 note=lambda before, after: 'Only administrators and approved users can now open PRISM.'
                 if after['mode'] == RESTRICTED != before['mode'] else '')
