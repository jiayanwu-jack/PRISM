"""Pause idle cloud tabs and recover encrypted outreach drafts on resume."""
import base64
import hashlib
import hmac
import json
import os

import streamlit as st
from cryptography.fernet import Fernet, InvalidToken

from prism.settings_form import unsaved as unsaved_settings


KEY = 'prism:idle_draft'
RESUME_QUERY = 'resume_prism'
PAUSED_PATH = '/prism-auth/paused'
MAX_DRAFT_BYTES = 512 * 1024
DRAFT_TTL = 24 * 60 * 60
OUTREACH_FIELDS = ('campaign_draft', 'message_overrides', 'selected_contact_ids', 'send_recipient_ids',
                   'send_step', 'delivery_method', 'template')
SETTINGS_PLACE = ('prism:settings_section', 'settings_page', 'prism:email_settings_view', 'prism:settings_template_audience',
                  'founder_manage_template', 'judge_manage_template', 'prism:manage_user', 'prism:email_view:founders',
                  'prism:email_view:judges')
MODULE_VIEWS = ('prism:matching:view', 'prism:deck:view')
PAUSE_JS = """
export default function({parentElement, data, setTriggerValue}) {
  const state = window.__prismIdle ??= {lastAction: Date.now(), warned: false, resumeSent: false, paused: false};
  const warning = parentElement.querySelector('aside');
  const stay = warning.querySelector('button');
  const storage = 'prism:idle_draft';
  if (data.resume && !state.resumeSent) {
    state.resumeSent = true;
    let draft = '';
    try {
      // Kept until the next draft replaces it, so reloading during a slow start still recovers it.
      draft = sessionStorage.getItem(storage) || '';
    } catch (_) {}
    setTriggerValue('draft', draft);
  } else if (typeof data.draft === 'string') {
    try { sessionStorage.setItem(storage, data.draft); } catch (_) {}
  }
  function activity(event) {
    if (event?.composedPath().includes(stay)) return;
    state.lastAction = Date.now();
    state.warned = false;
    warning.hidden = true;
  }
  function pause() {
    if (state.paused) return;
    state.paused = true;
    window.__prismLeaving = true;  // The unsaved settings are in the draft, so the browser need not warn.
    // A real page, because a browser cannot reload or restore a blob: page once it has discarded the idle tab.
    location.replace('/prism-auth/paused');
  }
  function check() {
    const idle = Date.now() - state.lastAction;
    if (idle >= data.pauseAfter) { pause(); return; }
    warning.hidden = idle < data.warnAfter;
    if (!warning.hidden && !state.warned) {
      state.warned = true;
      setTriggerValue('checkpoint', true);
    }
  }
  const events = ['pointerdown', 'keydown', 'wheel', 'touchstart'];
  for (const event of events) window.addEventListener(event, activity, {capture: true, passive: true});
  stay.onclick = () => activity();
  window.addEventListener('focus', check);
  const timer = setInterval(check, 1000);
  check();
  return () => {
    clearInterval(timer);
    for (const event of events) window.removeEventListener(event, activity, true);
    window.removeEventListener('focus', check);
    stay.onclick = null;
  };
}
"""


PAUSED_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PRISM is paused</title>
<style>body{font:16px system-ui;margin:12vh auto;padding:0 24px;max-width:520px;color:#172b45}a{color:#2459bb}</style>
</head>
<body>
<h1>PRISM is paused</h1>
<p>This tab disconnected after 10 minutes of inactivity.</p>
<a href="/?resume_prism=1">Resume PRISM</a>
<p role="status"></p>
<script>
const status = document.querySelector('[role=status]');
document.querySelector('a').addEventListener('click', event => {
  if (event.ctrlKey || event.metaKey || event.shiftKey) return;
  status.textContent = 'Opening PRISM. This can take up to 30 seconds.';
});
window.addEventListener('pageshow', () => { status.textContent = ''; });
</script>
</body>
</html>
"""


def paused_route(request):
    """The page an idle tab waits on. It holds no data and opens no connection, so the server can shut down."""
    from starlette.responses import HTMLResponse
    return HTMLResponse(PAUSED_PAGE, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


def _cipher():
    key = os.getenv('SOURCING_SECRET_KEY', '').encode()
    if not key:
        return None
    digest = hmac.new(key, b'PRISM browser draft recovery v1', hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def draft_state(state):
    saved = {key: state[key] for key in ('workspace', 'screen', 'prism:workspace_picker', *MODULE_VIEWS) if key in state}
    if drafts := unsaved_settings(state):
        saved |= drafts | {key: state[key] for key in SETTINGS_PLACE if key in state}
    dialog = state.get('outlook_dialog_request') or {}
    for prefix in ('founder', 'judge'):
        for name in OUTREACH_FIELDS:
            key = f'{prefix}_{name}'
            if key in state:
                saved[key] = state[key]
        step = f'{prefix}_send_step'
        if saved.get(step) in {'Message', 'Review & send', 'Record sends'}:
            saved[step] = 'Recipients'
        overrides_key = f'{prefix}_message_overrides'
        if dialog.get('kind') != 'edit' or dialog.get('prefix') != prefix:
            continue
        overrides = dict(saved.get(overrides_key, {}))
        contact = dialog.get('id')
        source = state.get(f'{prefix}_preview_source_{contact}')
        if source:
            subject = state.get(f'{prefix}_preview_subject_{contact}', source[2])
            body = state.get(f'{prefix}_preview_body_{contact}', source[3])
            revision = state.get(f'{prefix}_preview_editor_revision_{contact}')
            editor = state.get(f'{prefix}_preview_link_editor:{contact}:{revision}', {})
            body = editor.get('body', body)
            if (subject, body) != tuple(source[2:]) and isinstance(subject, str) and isinstance(body, str):
                overrides[contact] = {'subject': subject, 'body': body}
        if overrides:
            saved[overrides_key] = overrides
    return saved


def seal_draft(owner, state):
    cipher = _cipher()
    if cipher is None:
        return None
    raw = json.dumps({'owner': owner, 'state': draft_state(state)}, ensure_ascii=False).encode()
    if len(raw) <= MAX_DRAFT_BYTES:
        return cipher.encrypt(raw).decode()
    return None


def recover_draft(token, owner):
    cipher = _cipher()
    if not cipher or not isinstance(token, str) or not token or len(token) > MAX_DRAFT_BYTES * 2:
        return {}
    try:
        data = json.loads(cipher.decrypt(token.encode(), ttl=DRAFT_TTL))
    except (InvalidToken, ValueError):
        return {}
    return data['state'] if data['owner'] == owner else {}


def render_idle(*, resume):
    from prism.access import current
    principal = current()
    draft = seal_draft(principal.email, st.session_state) if principal and not resume else None
    component = st.components.v2.component('prism_idle_connection', js=PAUSE_JS,
        html='<aside hidden><span role="status">PRISM will pause at 10 minutes of inactivity.</span>'
             '<button type="button">Stay connected</button></aside>',
        css='aside{position:fixed;bottom:1.25rem;right:1.25rem;z-index:10000;padding:1rem;'
            'background:var(--st-background-color);color:var(--st-text-color);border:1px solid var(--st-border-color);'
            'border-radius:var(--st-base-radius);box-shadow:0 3px 14px #0002}'
            'button{font:inherit;margin-left:.75rem;border-radius:var(--st-button-radius);cursor:pointer}')
    return component(key='prism:idle_connection', height=0,
        data={'resume': resume, 'draft': draft, 'warnAfter': 480_000, 'pauseAfter': 600_000},
        on_draft_change=lambda: None, on_checkpoint_change=lambda: None).get('draft')
