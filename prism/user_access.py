"""Cloud workspace and module permissions, stored with other PRISM shared preferences."""
import json

from sqlalchemy import event, func, insert, select, update

from prism.access import Principal, auth_required, cloud_mode, current, emails, require_admin

KEY = 'prism:user_access'
WORKSPACES = {'founders': 'Startups', 'judges': 'Judges'}
TABS = ('Overview', 'Sources', 'Candidates pool', 'Outreach contacts', 'Send emails', 'Track replies')
OUTREACH_TABS = frozenset({'Outreach contacts', 'Send emails', 'Track replies'})
MODULES = ('Matching', 'Deck evaluation')  # Each is granted as a whole, without separate tabs.
COMMON = ('Home', 'Settings', 'Feedback')


def state(conn):
    from sourcing.store import preferences
    query = select(preferences.c.payload).where(preferences.c.id == KEY)
    raw = conn.scalar(query.execution_options(prism_access_lookup=True))
    if raw is None:
        return {'restricted': False, 'users': {}, 'revision': 0}
    policy = json.loads(raw)
    for grant in policy['users'].values():
        grant['tabs'] = {workspace: [tab for tab in tabs if tab in TABS]
                         for workspace, tabs in grant['tabs'].items()}
        grant['modules'] = [module for module in MODULES if module in grant.get('modules', [])]
    return policy


def snapshot(engine):
    if not (cloud_mode() and auth_required()):
        return {'restricted': False, 'users': {}, 'revision': 0}
    with engine.connect() as conn:
        return state(conn)


def has_rights(grant):
    return any(grant['tabs'].values()) or bool(grant.get('modules'))


def admitted(policy, principal):
    if not principal:
        return False
    if principal.admin or not policy['restricted']:
        return True
    user = policy['users'].get(principal.email)
    return bool(user and not user['revoked'] and has_rights(user))


def tabs_for(policy, principal, workspace):
    if not admitted(policy, principal):
        return ()
    if principal.admin or not policy['restricted']:
        return TABS
    return tuple(tab for tab in TABS if tab in policy['users'][principal.email]['tabs'].get(workspace, []))


def modules_for(policy, principal):
    if not admitted(policy, principal):
        return ()
    if principal.admin or not policy['restricted']:
        return MODULES
    return tuple(module for module in MODULES if module in policy['users'][principal.email].get('modules', []))


def allows(policy, principal, workspace, page):
    return admitted(policy, principal) and (page in COMMON or page in modules_for(policy, principal)
                                            or page in tabs_for(policy, principal, workspace))


def has_outreach_access(policy, principal):
    return any(not OUTREACH_TABS.isdisjoint(tabs_for(policy, principal, workspace)) for workspace in WORKSPACES)


def job_allowed(conn, workspace, job):
    if not (cloud_mode() and auth_required()):
        return True
    return allows(state(conn), account(job['actor']), workspace, job_tab(job))


def job_tab(job):
    return 'Candidates pool' if job['kind'] == 'contact' or job.get('discovery') else 'Sources'


def account(email):
    return Principal(email, email in emails('PRISM_ADMIN_EMAILS'))


def save(engine, *, expected, restricted=None, email='', tabs=None, modules=None, revoked=False):
    """Save the access mode, one account's permissions, or both together. Without ``modules`` the saved ones stay."""
    require_admin()
    principal = current()
    if not (cloud_mode() and auth_required()):
        raise ValueError('User management is available in online PRISM.')
    from prism.collaboration import log
    from sourcing.domain import valid_email
    from sourcing.store import locks, preferences
    with engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        previous = state(conn)
        if previous['revision'] != expected:
            raise ValueError('Access settings changed in another session. Reload and try again.')
        updated, changes = {**previous, 'users': dict(previous['users'])}, []
        if restricted is not None:
            if type(restricted) is not bool:
                raise ValueError('Choose a valid access mode.')
            updated['restricted'] = restricted
            changes.append(('User access mode changed', {'before': 'Restricted access' if previous['restricted'] else 'Open access',
                      'after': 'Restricted access' if restricted else 'Open access'}))
        if restricted is None or email or tabs is not None:
            email = email.strip().casefold()
            if not valid_email(email):
                raise ValueError('Enter a valid Google sign-in email address.')
            if email in emails('PRISM_ADMIN_EMAILS'):
                raise ValueError('This account is a configured PRISM administrator.')
            if tabs is None or set(tabs) - set(WORKSPACES) or any(set(items) - set(TABS) for items in tabs.values()):
                raise ValueError('Choose valid workspaces and tabs.')
            if modules is None:
                modules = previous['users'].get(email, {}).get('modules', [])
            if set(modules) - set(MODULES):
                raise ValueError('Choose valid modules.')
            rights = {workspace: [tab for tab in TABS if tab in tabs.get(workspace, [])] for workspace in WORKSPACES}
            grant = {'tabs': rights, 'modules': [module for module in MODULES if module in modules], 'revoked': bool(revoked)}
            if not revoked and not has_rights(grant):
                raise ValueError('Choose at least one tab or module, or select Block access.')
            updated['users'][email] = grant
            changes.append(('User access changed', {'account': email, 'before': previous['users'].get(email), 'after': grant}))
        if updated == previous:
            return
        updated['revision'] += 1
        payload = json.dumps(updated, ensure_ascii=False)
        if previous['revision']:
            conn.execute(update(preferences).where(preferences.c.id == KEY).values(payload=payload))
        else:
            conn.execute(insert(preferences).values(id=KEY, payload=payload))
        for event_name, detail in changes:
            log(conn, principal.email, event_name, detail)


def recent_users(engine):
    require_admin()
    from prism.collaboration import audit
    with engine.connect() as conn:
        return dict(conn.execute(select(audit.c.actor, func.max(audit.c.created_at))
            .where(audit.c.event == 'Session started').group_by(audit.c.actor)).all())


def install_browser_guard(engine):
    if not (cloud_mode() and auth_required()):
        return
    from streamlit.runtime.scriptrunner import get_script_run_ctx

    @event.listens_for(engine, 'before_cursor_execute')
    def guard(conn, _cursor, _statement, _parameters, context, _executemany):
        if context.execution_options.get('prism_access_lookup') or get_script_run_ctx(suppress_warning=True) is None:
            return
        principal = current()
        if principal and principal.admin:
            return
        # A fragment or widget callback can run without rerendering the shell.
        # A fresh transaction checks policy before allowing it to access data.
        transaction = conn.get_transaction()
        cached_transaction, policy = conn.info.get('prism_access_policy', (None, None))
        if policy is None or cached_transaction is not transaction:
            policy = state(conn)
            conn.info['prism_access_policy'] = (transaction, policy)
        import streamlit as st
        if not allows(policy, principal, st.session_state.get('workspace'), st.session_state.get('screen', 'Home')):
            raise ValueError('Your access to this area has changed. Return to the PRISM home page.')
