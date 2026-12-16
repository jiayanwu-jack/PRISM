"""Renew IAP's short-lived HTTP assertion while retaining the browser's socket."""

import streamlit as st

ASSERTION = 'prism:iap_assertion'
BLOCKED = 'prism:iap_blocked'
PATH = '/prism-auth/refresh'

REFRESH_JS = r'''
export default function({setStateValue}) {
  let closed = false;
  let pending = false;
  let controller;
  const state = window.__prismIapRefresh ??= {checkedAt: 0};
  async function refresh() {
    if (closed || pending || Date.now() - state.checkedAt < 15000) return;
    pending = true;
    controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch('/prism-auth/refresh', {
        credentials: 'same-origin', cache: 'no-store', redirect: 'error',
        headers: {'X-PRISM-Refresh': '1'}, signal: controller.signal
      });
      if (!response.ok) return;
      const result = await response.json();
      if (!closed && typeof result.assertion === 'string' && result.assertion) {
        state.checkedAt = Date.now();
        setStateValue('assertion', result.assertion);
      }
    } catch (_) {
      // Keep retrying. Python still rejects the last assertion at its expiry.
    } finally {
      clearTimeout(timeout);
      pending = false;
    }
  }
  const visible = () => { if (!document.hidden) refresh(); };
  window.addEventListener('focus', refresh);
  document.addEventListener('visibilitychange', visible);
  const timer = setInterval(refresh, 60000);
  refresh();
  return () => {
    closed = true;
    clearInterval(timer);
    controller?.abort();
    window.removeEventListener('focus', refresh);
    document.removeEventListener('visibilitychange', visible);
  };
}
'''


def refresh_route(request):
    """Only return the caller's currently verified IAP assertion; never cache it."""
    from starlette.responses import JSONResponse
    from prism.iap import resolve_assertion
    from prism.session import COOKIE
    headers = {'Cache-Control': 'no-store, private', 'Pragma': 'no-cache',
               'X-Content-Type-Options': 'nosniff'}
    # A custom header prevents cross-origin script requests without a CORS
    # preflight. This route grants no CORS access and writes no browser cookies.
    if (request.headers.get('x-prism-refresh') != '1'
            or request.headers.get('sec-fetch-site') in {'cross-site', 'same-site'}
            or request.cookies.get(COOKIE) == '1'):
        return JSONResponse({'error': 'Sign in again.'}, status_code=403, headers=headers)
    assertion = request.headers.get('x-goog-iap-jwt-assertion', '')
    try:
        resolve_assertion(assertion)
    except (ValueError, TypeError):
        return JSONResponse({'error': 'Sign in again.'}, status_code=401, headers=headers)
    return JSONResponse({'assertion': assertion}, headers=headers)


@st.fragment
def render():
    from prism.iap import browser_identity

    component = st.components.v2.component('prism_iap_refresh', js=REFRESH_JS)
    result = component(key='prism:iap_refresh', height=0, on_assertion_change=lambda: None)
    assertion = result.get('assertion')
    if not assertion or assertion == st.session_state.get(ASSERTION):
        return
    st.session_state[ASSERTION] = assertion
    was_blocked = st.session_state.get(BLOCKED)
    if was_blocked is None:
        return  # The initial page run still has to reach the sign-in gate.
    try:
        browser_identity()
    except (ValueError, TypeError):
        blocked = True
    else:
        blocked = False
    # A normal renewal updates server-side session state in this fragment.
    # Changing access needs the full gate to hide or restore the workspace.
    if blocked != was_blocked:
        st.session_state[BLOCKED] = blocked
        st.rerun()
