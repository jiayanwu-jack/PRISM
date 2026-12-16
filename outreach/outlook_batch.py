"""Outlook bulk actions and per-candidate draft buttons (click-only CCv2 UI)."""

from __future__ import annotations

import streamlit as st


OUTLOOK_ACTIONS_JS = r"""
export default function (component) {
  const { parentElement, data, setStateValue, setTriggerValue } = component;
  const root = parentElement.querySelector('.outlook-actions');
  if (!root) return;
  const desktop = data?.desktop === true;
  const simulated = data?.simulated === true;
  const formatted = data?.formatted === true;
  const showRows = data?.surface !== 'bulk';
  const showBulk = data?.surface !== 'rows';
  const helper = formatted && !simulated && data?.desktop_helper === true;
  const validHelper = value => typeof value === 'string' && value.length <= 24000
    && /^prism-outlook:\/\/compose\/\?data=[A-Za-z0-9_-]+$/.test(value);
  function validUrl(value) {
    if (simulated) return value === 'prism-test-draft';
    if (!desktop || typeof value !== 'string') return false;
    try {
      const url = new URL(value);
      const recipient = decodeURIComponent(url.pathname);
      return url.protocol === 'mailto:' && !url.hash
        && /^[^\s@<>,;]+@[^\s@<>,;]+\.[^\s@<>,;]+$/.test(recipient)
        && [...url.searchParams.keys()].every(key => key === 'subject' || key === 'body');
    } catch (_) { return false; }
  }
  const rows = (data?.rows ?? []).filter(row => typeof row.id === 'string'
    && (helper ? typeof row.email === 'string' && typeof row.name === 'string' : validUrl(row.url)));
  const scope = data?.scope || '';
  if (root._outlookScope !== scope) {
    root._outlookScope = scope;
    root._outlookOpened = new Set();
  }
  const opened = root._outlookOpened;
  for (const id of data?.opened_ids ?? []) if (rows.some(row => row.id === id)) opened.add(id);
  const unsent = rows.filter(row => !row.sent);
  const unopened = unsent.filter(row => !opened.has(row.id));
  const pending = unopened.length ? unopened : unsent;
  root.replaceChildren();
  const listeners = [];
  const draftStates = [];
  const markButtons = [];
  const directLinks = desktop && !simulated;
  let desktopBulk = null;
  let markAll = null;

  function button(label, className, handler, disabled = false) {
    const element = document.createElement('button');
    element.type = 'button'; element.textContent = label;
    element.className = className; element.disabled = disabled;
    element.onclick = handler; listeners.push(element);
    return element;
  }
  function emitOpened() { setStateValue('opened_ids', [...opened]); }
  function emitAction(kind, ids) {
    // Include the current state in the action, even if its earlier state update
    // has not reached Python yet. Python rechecks recipients and prior sends.
    setTriggerValue('action', {kind, ids, opened_ids: [...opened]});
  }
  function outlookLink(label, row, bulk = false) {
    const element = document.createElement('a');
    element.textContent = label; element.className = 'primary outlook-link';
    element.target = '_blank'; element.rel = 'noopener noreferrer';
    if (row && !row.sent) element.href = row.url;
    else { element.setAttribute('aria-disabled', 'true'); element.tabIndex = -1; }
    element.onclick = event => {
      if (event.defaultPrevented) return;
      if (!row || row.sent || element.getAttribute('aria-disabled') === 'true') {
        event.preventDefault(); return;
      }
      // Let the browser follow the real link. Do not rerender/remove it until
      // after the link's default navigation has started.
      opened.add(row.id); refreshDraftStates();
      status.textContent = `Outlook launch requested for ${row.name}. Review and send the draft in Outlook.`;
      if (bulk) { element.setAttribute('aria-disabled', 'true'); element.style.pointerEvents = 'none'; }
      setTimeout(() => { refreshDesktopBulk(); emitOpened(); }, 0);
    };
    listeners.push(element);
    return element;
  }
  function refreshDesktopBulk() {
    if (!desktopBulk) return;
    const remaining = unsent.filter(row => !opened.has(row.id));
    const next = remaining[0];
    const replacement = outlookLink(next ? `Open next draft in Outlook (${remaining.length} remaining)` : 'All selected drafts requested', next, true);
    replacement.setAttribute('data-action', 'open-all');
    replacement.title = next ? 'Open the next message in your default desktop mail application.' : 'Use the individual email links to reopen a draft.';
    desktopBulk.replaceWith(replacement); desktopBulk = replacement;
  }
  function openDraft(row) {
    if (simulated) { opened.add(row.id); return true; }
    if (helper) {
      const success = requestHelper(row.helper_uri);
      if (success) opened.add(row.id);
      return success;
    }
    return false; // Desktop compose uses native mailto links.
  }
  function requestHelper(uri) {
    if (!validHelper(uri)) return false;
    const anchor = document.createElement('a');
    try {
      anchor.href = uri;
      root.appendChild(anchor); anchor.click();
      return true; // A launch request, not confirmation that Outlook opened or sent.
    } catch (_) { return false; }
    finally { anchor.remove(); }
  }

  const bulk = document.createElement('div'); bulk.className = 'bulk-controls';
  const status = document.createElement('p'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
  status.className = 'status';
  if (showBulk) {
    const countDrafts = count => `${count} draft${count === 1 ? '' : 's'}`;
    const openAll = directLinks ? outlookLink('', null) : button(
      simulated ? `Simulate opening ${countDrafts(pending.length)}` : `Open ${countDrafts(unsent.length)} in Outlook`,
      'primary', () => {
        if (helper && !requestHelper(data?.helper_batch_uri)) {
          status.textContent = 'Open drafts individually or choose Outlook desktop app.';
          return;
        }
        for (const row of helper ? unsent : pending) opened.add(row.id);
        status.textContent = simulated
          ? `Simulated opening ${countDrafts(pending.length)}.`
          : 'Open request sent to the PRISM Outlook Helper. Allow the browser to open it if prompted.';
        refreshDraftStates(); emitOpened();
      }, !unsent.length || (helper && !validHelper(data?.helper_batch_uri)));
    openAll.setAttribute('data-action', 'open-all');
    if (helper && !validHelper(data?.helper_batch_uri))
      openAll.title = 'Direct opening supports up to 20 emails per request. Open drafts individually or choose Outlook desktop app.';
    bulk.appendChild(openAll);
    if (directLinks) desktopBulk = openAll;
    markAll = button('Mark all as sent', 'secondary', () => emitAction('mark_all', unsent.map(row => row.id)));
    markAll.setAttribute('data-action', 'mark-all');
    markAll.title = 'Available once all remaining drafts have been opened.';
    bulk.appendChild(markAll);
    root.appendChild(bulk);
    if (desktopBulk) refreshDesktopBulk();
  }
  root.appendChild(status);
  if (showRows) {
    const note = document.createElement('p'); note.className = 'note';
    note.textContent = `${rows.length - unsent.length} of ${rows.length} sends recorded.`;
    root.appendChild(note);
    const shell = document.createElement('div'); shell.className = 'table-shell';
    const table = document.createElement('table');
    const thead = document.createElement('thead'); const head = document.createElement('tr');
    const headings = ['Recipient', 'Email', 'Status', 'Preview', 'Outlook draft', 'Record send'];
    for (const title of headings) {
      const th = document.createElement('th'); th.scope = 'col'; th.textContent = title; head.appendChild(th);
    }
    thead.appendChild(head); table.appendChild(thead);
    const tbody = document.createElement('tbody');
    for (const row of rows) {
      const tr = document.createElement('tr');
      tr.setAttribute('data-id', row.id);
      for (const value of [row.name, row.email]) {
        const cell = document.createElement('td'); cell.textContent = value; tr.appendChild(cell);
      }
      const stateCell = document.createElement('td');
      const stateBadge = document.createElement('span');
      stateBadge.className = 'draft-state';
      draftStates.push({row, badge: stateBadge});
      stateCell.appendChild(stateBadge); tr.appendChild(stateCell);
      const actionCell = document.createElement('td');
      const view = button('View draft', 'secondary', () => emitAction('view', [row.id]));
      view.setAttribute('aria-label', `View draft for ${row.name}`);
      actionCell.appendChild(view); tr.appendChild(actionCell);
      const sendCell = document.createElement('td');
      const send = directLinks ? outlookLink('Open draft in Outlook', row) : button(simulated ? 'Simulate opening draft' : 'Open draft in Outlook', 'primary', () => {
        const success = openDraft(row);
        status.textContent = simulated ? `Simulated opening the draft for ${row.name}.` : success
          ? `Open request sent for ${row.name}. Allow the browser to open the helper if prompted.`
          : 'The draft could not be opened directly. Check the helper setup or choose Outlook desktop app.';
        if (success) { refreshDraftStates(); emitOpened(); }
      }, row.sent || (helper && !validHelper(row.helper_uri)));
      send.title = helper && !validHelper(row.helper_uri) ? 'Message too large for direct opening. Choose Outlook desktop app.' : '';
      send.setAttribute('aria-label', `${simulated ? 'Simulate opening draft for' : 'Open Outlook draft for'} ${row.name}`);
      sendCell.appendChild(send); tr.appendChild(sendCell);
      const recordCell = document.createElement('td');
      if (!row.sent) {
        const mark = button('Mark as sent', 'secondary', () => emitAction('mark', [row.id]));
        mark.setAttribute('aria-label', `Mark email to ${row.name} as sent`);
        mark.title = 'Record the send after opening the draft and sending it in Outlook.';
        recordCell.appendChild(mark); markButtons.push({row, mark});
      }
      tr.appendChild(recordCell);
      tbody.appendChild(tr);
    }
    table.appendChild(tbody); shell.appendChild(table); root.appendChild(shell);
  }
  function refreshDraftStates() {
    for (const {row, badge} of draftStates) {
      badge.classList.toggle('recorded', row.sent);
      badge.textContent = row.sent ? 'Send recorded' : opened.has(row.id)
        ? simulated ? 'Draft opened' : 'Open requested'
        : 'Draft ready';
    }
    for (const {row, mark} of markButtons) mark.disabled = !opened.has(row.id);
    if (markAll) markAll.disabled = !unsent.length || !unsent.every(row => opened.has(row.id));
  }
  refreshDraftStates();
  return () => { for (const element of listeners) element.onclick = null; };
}
"""


def render_outlook_actions(rows: list[dict], *, opened_ids: list[str], key: str, formatted: bool = False,
                           desktop_helper: bool = False, desktop: bool = False, surface: str = 'all'):
    from prism.testing import is_test_instance
    """Render the action table; Python validates actions before recording sends."""
    simulated = is_test_instance()
    if formatted and not simulated and not desktop_helper:
        raise ValueError('Outlook Classic requires the Windows helper. Select Outlook desktop app for plain-text drafts.')
    helper_batch_uri = None
    if desktop_helper and formatted and not simulated:
        from .desktop_helper import helper_uri
        if surface != 'bulk':
            rows = [{**row, 'helper_uri': helper_uri([row])} for row in rows]
        if surface != 'rows':
            helper_batch_uri = helper_uri([row for row in rows if not row.get('sent')])
    # Re-register the stable definition for recreated AppTest registries.
    component = st.components.v2.component(
        "outreach_outlook_actions",
        html='''<div class="outlook-actions"></div>''',
        css='''
        .outlook-actions { font: inherit; color: var(--st-text-color); }
        .bulk-controls { display: flex; flex-wrap: wrap; gap: .6rem; align-items: center; }
        button, a.outlook-link { font: inherit; font-size: .88rem; font-weight: 600; border: 1px solid var(--st-widget-border-color);
          border-radius: var(--st-button-radius); padding: .5rem .85rem; cursor: pointer; white-space: nowrap; }
        a.outlook-link { display: inline-block; text-decoration: none; }
        button.primary, a.outlook-link.primary { background: var(--st-primary-color); color: var(--st-background-color); border-color: var(--st-primary-color); }
        button.secondary { background: var(--st-background-color); color: var(--st-text-color); }
        button:hover:not(:disabled) { filter: brightness(.94); }
        button.secondary:hover:not(:disabled) { border-color: var(--st-primary-color); color: var(--st-primary-color); }
        button:focus-visible, a.outlook-link:focus-visible { outline: 2px solid var(--st-primary-color); outline-offset: 3px; }
        button:disabled, a.outlook-link[aria-disabled="true"] { opacity: .45; cursor: not-allowed; }
        .note, .status { font-size: .85rem; line-height: 1.5; margin: .55rem 0; }
        .status:empty { display: none; }
        .draft-state { display: inline-block; padding: .2rem .55rem; border-radius: 1rem;
          background: var(--st-secondary-background-color); }
        .draft-state.recorded { color: var(--st-green-text-color);
          background: color-mix(in srgb, var(--st-green-color) 16%, var(--st-background-color)); }
        .table-shell { overflow: auto; max-height: 560px; border: 1px solid var(--st-dataframe-border-color); border-radius: var(--st-base-radius); }
        table { width: 100%; min-width: 760px; border-collapse: separate; border-spacing: 0; }
        th { text-align: left; position: sticky; top: 0; background: var(--st-dataframe-header-background-color); padding: .75rem; font-size: .85rem; z-index: 1; }
        td { padding: .7rem .75rem; border-top: 1px solid var(--st-border-color-light); font-size: .88rem; }
        td:first-child { font-weight: 600; min-width: 140px; }
        tr:hover td { background: var(--st-secondary-background-color); }
        ''',
        js=OUTLOOK_ACTIONS_JS,
    )
    return component(
        data={"rows": rows, "opened_ids": opened_ids, "scope": key, "simulated": simulated, "formatted": formatted,
              "desktop_helper": desktop_helper, "helper_batch_uri": helper_batch_uri, "desktop": desktop,
              "surface": surface}, key=key,
        on_opened_ids_change=lambda: None, on_action_change=lambda: None,
    )
