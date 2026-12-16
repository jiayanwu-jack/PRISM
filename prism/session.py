"""App-scoped sign-out for Google IAP, without signing out other Google apps."""
import streamlit as st

COOKIE = 'prism_signed_out'
STATE = 'prism:signed_out'
TRANSITION = 'prism:auth_transition'

# This cookie only denies app access. Google IAP remains the authentication
# boundary, and every new sign-in still verifies its signed identity assertion.
TRANSITION_JS = r'''
export default function({data, setTriggerValue}) {
  if (data !== 'out' && data !== 'in') return;
  const secure = location.protocol === 'https:' ? '; Secure' : '';
  document.cookie = 'prism_signed_out=' + (data === 'out' ? '1' : '')
    + '; Path=/; SameSite=Lax; Max-Age=' + (data === 'out' ? '2592000' : '0') + secure;
  if (data === 'out') {
    try { localStorage.setItem('prism:logout_at', String(Date.now())); } catch (_) {}
    try { sessionStorage.removeItem('prism:idle_draft'); } catch (_) {}
  }
  if (data === 'in') {
    window.__prismLeaving = true;
    location.replace(new URL('/', location.origin).href);
    return;
  }
  // Accept IAP's cookie-clearing response without following its automatic
  // redirect into Google sign-in. The existing socket only renders the locked
  // signed-out page; all data callbacks are already denied by Python.
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10000);
  fetch('/?gcp-iap-mode=CLEAR_LOGIN_COOKIE', {
    credentials: 'same-origin', redirect: 'manual', signal: controller.signal
  }).catch(() => {}).finally(() => {
    clearTimeout(timeout);
    setTriggerValue('finished', true);
  });
  return () => { clearTimeout(timeout); controller.abort(); };
}
'''


@st.cache_resource
def _transition_component():
    return st.components.v2.component('prism_session_transition', js=TRANSITION_JS)


@st.cache_resource
def _watcher_component():
    return st.components.v2.component('prism_session_watcher', js='''
export default function({setTriggerValue}) {
  const close = e => {
    if (e.key === 'prism:logout_at' && e.newValue) {
      try { sessionStorage.removeItem('prism:idle_draft'); } catch (_) {}
      setTriggerValue('closed', true);
    }
  };
  window.addEventListener('storage', close);
  return () => window.removeEventListener('storage', close);
}
''')


def _close_browser_state():
    from prism.access import _principal
    st.session_state.clear()
    st.session_state[STATE] = True
    _principal.set(None)


def watch():
    """End other open PRISM tabs when this browser signs out of the app."""
    _watcher_component()(key='prism:session_watcher', height=0,
                         on_closed_change=_close_browser_state)


def is_signed_out():
    return bool(st.session_state.get(STATE)
        or getattr(st.context, 'cookies', {}).get(COOKIE) == '1'
        or st.query_params.get('prism_signed_out') == '1')


def _resume():
    st.session_state.clear()
    st.session_state[TRANSITION] = 'in'


def _finish_sign_out():
    if st.session_state.get(TRANSITION) == 'out':
        st.session_state.pop(TRANSITION, None)


def gate():
    """Run before identity resolution and data loading, including on reload."""
    transition = st.session_state.get(TRANSITION)
    if transition in {'out', 'in'}:
        st.title('Signing out…' if transition == 'out' else 'Signing in…')
        _transition_component()(data=transition, key='prism:auth_navigation', height=0, width='stretch',
                                on_finished_change=_finish_sign_out)
        st.stop()
    if is_signed_out():
        st.session_state[STATE] = True
        st.title('Signed out of PRISM')
        st.write('Sign in with Google to use PRISM again.')
        st.caption('Your Google account remains signed in to other Google services.')
        st.button('Sign in with Google', type='primary', on_click=_resume, key='prism:sign_in_again')
        st.stop()


def sign_out(engine):
    from prism.access import actor, iap_auth
    from prism.collaboration import log
    try:
        email = actor()
        with engine.begin() as connection:
            log(connection, email, 'Signed out', {})
    except Exception:
        # Database availability must never prevent a user from ending a session.
        pass
    finally:
        _close_browser_state()
    if iap_auth():
        st.session_state[TRANSITION] = 'out'
    else:
        st.logout()


def settings_control(engine):
    from prism.access import auth_required, current
    from prism.settings_form import leave
    if not auth_required():
        return
    with st.container(key='settings_session', horizontal=True, horizontal_alignment='right',
                      vertical_alignment='center', width='content', gap='small'):
        principal = current()
        st.text('Signed in as ' + principal.email if principal else 'PRISM session', text_alignment='right')
        st.button('Sign out', icon=':material/logout:', key='prism:settings_sign_out',
                  on_click=leave, args=(sign_out, engine),
                  help='End this PRISM session and clear unsaved drafts and selections. Other Google services stay signed in.')
