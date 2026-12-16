"""Verified OIDC identities and explicit application roles; no mailbox access."""
from contextvars import ContextVar
from dataclasses import dataclass
import os
import time


def cloud_mode():
    return os.getenv('PRISM_ENV', '').lower() == 'cloud' or bool(os.getenv('K_SERVICE') or os.getenv('CLOUD_RUN_JOB'))


def auth_required():
    return not public_access() and (cloud_mode() or os.getenv('PRISM_REQUIRE_AUTH', '').lower() == 'true')


def public_access():
    """Public web access must be explicitly selected by the deployment."""
    return os.getenv('PRISM_AUTH_MODE', '').lower() == 'public'


def iap_auth():
    return os.getenv('PRISM_AUTH_MODE', 'oidc') == 'iap'


def allow_any_google_account():
    """Admission and administrator privileges are separate decisions."""
    return os.getenv('PRISM_ALLOW_ANY_GOOGLE_ACCOUNT', '').strip().lower() == 'true'


def browser_identity():
    if iap_auth():
        from prism.iap import browser_identity as iap_identity
        return iap_identity()
    import streamlit as st
    if not st.user.is_logged_in:
        raise ValueError('Sign in before using PRISM.')
    return resolve_identity(st.user.to_dict())


@dataclass(frozen=True)
class Principal:
    email: str
    admin: bool = False


_principal = ContextVar('prism_principal', default=None)


def emails(name):
    return {value.strip().casefold() for value in os.getenv(name, '').split(',') if value.strip()}


def resolve_identity(claims):
    email = str(claims.get('email') or '').strip().casefold()
    admins = emails('PRISM_ADMIN_EMAILS')
    members = emails('PRISM_MEMBER_EMAILS') | admins
    if not email or claims.get('email_verified') is not True:
        raise ValueError('Sign in using a verified Google email address.')
    if claims.get('exp') is not None and float(claims['exp']) <= time.time():
        raise ValueError('Your sign-in has expired. Sign out and sign in again.')
    if not allow_any_google_account() and email not in members:
        raise ValueError('This account does not have access to PRISM. Contact the administrator.')
    return Principal(email, email in admins)


def current():
    if public_access():
        return Principal('public', False)
    if auth_required():
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        if get_script_run_ctx(suppress_warning=True) is not None:
            try:
                from prism.session import is_signed_out
                if is_signed_out():
                    return None
                principal = browser_identity()
                # A callback executes before sign_in_gate. Never apply a previous
                # account's selections/drafts after the browser changes identity.
                import streamlit as st
                previous = st.session_state.get('prism:identity')
                if previous and previous != principal.email:
                    return None
                return principal
            except (ValueError, TypeError):
                return None
    principal = _principal.get()
    if principal is None and not auth_required():
        return Principal('local', True)
    return principal


def actor():
    principal = current()
    if principal is None:
        raise ValueError('Sign in before using PRISM.')
    return principal.email


def is_admin():
    return bool(current() and current().admin)


def require_admin():
    if not is_admin():
        raise ValueError('Only an administrator can change shared settings or templates and create backups.')


def protect_browser_connection(engine):
    """Callbacks run before the page's sign-in gate; recheck their access too."""
    if not auth_required():
        return
    from sqlalchemy import event
    from streamlit.runtime.scriptrunner import get_script_run_ctx
    @event.listens_for(engine, 'before_cursor_execute')
    def check_access(*_):
        if get_script_run_ctx(suppress_warning=True) is not None:
            actor()


def sign_in_gate():
    """Run before data loading and on every Streamlit rerun, including callbacks."""
    import streamlit as st
    _principal.set(None)
    if not auth_required():
        return current()
    from prism.session import gate
    gate()
    if iap_auth():
        from prism.iap_refresh import BLOCKED, render
        # Render before identity resolution so a suspended tab can recover even
        # if its old handshake assertion expired while the browser was asleep.
        render()
    if not emails('PRISM_ADMIN_EMAILS'):
        st.error('PRISM access is not configured. Ask the administrator to configure the approved accounts.')
        st.stop()
    if not iap_auth() and not st.user.is_logged_in:
        st.title('PRISM')
        st.caption('Platform for Recruitment, Intelligence, Scouting & Matching')
        st.write('Sign in with your Google account to use PRISM.' if allow_any_google_account()
                 else 'Sign in with your approved Google account.')
        st.caption('Your Google account is recorded with your app activity and feedback.')
        if st.button('Sign in with Google', type='primary'):
            st.login()
        st.stop()
    try:
        principal = browser_identity()
    except (ValueError, TypeError):
        if iap_auth():
            st.session_state[BLOCKED] = True
        st.error('Your Google sign-in could not be verified or has expired. Reopen PRISM and sign in again.'
                 if allow_any_google_account() else
                 'This account is not approved or its sign-in has expired. Contact the administrator or sign in again.')
        if not iap_auth():
            st.button('Sign out', on_click=st.logout)
        st.stop()
    _principal.set(principal)
    # A session must never retain another account's drafts or selections.
    previous = st.session_state.get('prism:identity')
    if previous and previous != principal.email:
        st.session_state.clear()
    st.session_state['prism:identity'] = principal.email
    if iap_auth():
        from prism.session import watch
        st.session_state[BLOCKED] = False
        watch()
    if not iap_auth():
        with st.sidebar:
            st.button('Sign out', on_click=st.logout, key='prism:logout')
    return principal
