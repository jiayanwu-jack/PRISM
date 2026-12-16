"""Local helper setup, state and conservative matching review."""
from datetime import datetime, timedelta, timezone
import json

import streamlit as st
from sqlalchemy import select
from prism import access, helper_relay, outlook_messages, user_access
from prism import outlook_tracking as tracking
from prism.access import actor, cloud_mode
from prism.testing import is_test_instance

CLASSIC_URL = 'https://support.microsoft.com/en-us/outlook/install-or-reinstall-classic-outlook-on-a-windows-pc'
DOTNET_URL = 'https://dotnet.microsoft.com/en-us/download/dotnet-framework/net48'
CONNECT_JS = r'''export default function({parentElement,data}) {
  const button=parentElement.querySelector('button'), status=parentElement.querySelector('p');
  const openHelper=()=>{
    if (!data.uri.startsWith('prism-outlook://track/?data=')) return;
    const link=document.createElement('a');
    link.href=data.uri;
    parentElement.appendChild(link);
    try {
      link.click();
      status.textContent='Allow the browser to open PRISM Outlook Helper, then choose the Outlook mailboxes to monitor.';
    } catch (_) {
      status.textContent='The helper could not open. Check the Windows helper installation and try again.';
    } finally {
      link.remove();
    }
  };
  button.onclick=openHelper;
  if (data.auto_open && button.prismAutoRequest !== data.uri) {
    button.prismAutoRequest=data.uri;
    if (navigator.userActivation?.isActive) openHelper();
  }
  return ()=>{button.onclick=null;};
}'''
SYNC_JS = r'''export default function({parentElement, data, setTriggerValue}) {
  if (data.poll) {
    const timer = setInterval(() => setTriggerValue('tick', Date.now()), 2000);
    return () => clearInterval(timer);
  }
  const inputs = [...parentElement.querySelectorAll('input[type="radio"]')];
  const start = parentElement.querySelector('[data-action="start"]');
  const reselect = parentElement.querySelector('[data-action="reselect"]');
  const select = parentElement.querySelector('select');
  const field = select.closest('label');
  const folderLabel = parentElement.querySelector('[data-label="folder"]');
  const folderOption = () => data.folders?.[select.value];
  const scope = () => inputs.find(input => input.checked)?.value;
  const folderUri = () => data.folders ? folderOption()?.uri : data.links.folder;
  const scanUri = () => scope() === 'folder' ? folderUri() || data.links.sent : data.links[scope()];
  // Streamlit can redraw the component while the same dialog is open.
  const selection = window.__prismScanSelection;
  const initialScope = selection && selection.key === data.selectionKey ? selection.scope : data.folders ? 'folder' : undefined;
  inputs.forEach(input => { input.checked = input.value === initialScope; });
  const previous = select.options.length > 1 ? select.value : null;
  select.replaceChildren(new Option('No folder selected (Sent folder only)', ''));
  data.folders?.forEach((folder, index) => select.add(new Option(folder.label, String(index))));
  const saved = data.folders?.findIndex(folder => folder.saved) ?? -1;
  select.value = previous === '' || data.folders?.[previous] ? previous : saved >= 0 ? String(saved) : '';
  reselect.textContent = data.folderName ? 'Reselect folder' : 'Select folder';
  inputs.forEach(input => { input.disabled = false; });
  select.disabled = false;

  const refresh = () => {
    const scanningFolder = scope() === 'folder';
    field.hidden = !scanningFolder || !data.folders;
    reselect.disabled = !scanningFolder || !data.links.list;
    const name = data.folders ? folderOption()?.path : folderUri() && data.folderName;
    folderLabel.textContent = name ? 'Scan selected folder + sent folder: ' + name : 'Scan selected folder + sent folder';
    start.disabled = !scanUri();
  };
  const launch = (uri, selectedScope, choice) => {
    const windows = navigator.userAgentData?.platform === 'Windows' || navigator.platform.startsWith('Win');
    let result = windows ? 'blocked' : 'other-device';
    if (windows && /^(?:prism-outlook:\/\/sync\/\?device=[0-9a-f-]{36}&scope=(?:inbox|sent)|prism-outlook:\/\/folder-action\/\?data=[A-Za-z0-9_-]+)$/.test(uri)) {
      const link = document.createElement('a');
      link.href = uri;
      parentElement.appendChild(link);
      try {
        link.click();
        result = 'requested';
        [...inputs, start, reselect, select].forEach(control => { control.disabled = true; });
      } catch (_) {
        result = 'blocked';
      } finally {
        link.remove();
      }
    }
    const action = {result, scope: selectedScope};
    if (choice) action.choice = choice;
    setTriggerValue('sync', action);
  };
  inputs.forEach(input => {
    input.onchange = () => {
      window.__prismScanSelection = {key: data.selectionKey, scope: scope()};
      refresh();
    };
  });
  select.onchange = refresh;
  start.onclick = () => {
    const selectedScope = scope() === 'folder' && !folderUri() ? 'sent' : scope();
    launch(scanUri(), selectedScope, selectedScope === 'folder' ? folderOption()?.choice : undefined);
  };
  reselect.onclick = () => launch(data.links.list, 'folders');
  refresh();
  return () => {
    inputs.forEach(input => { input.onchange = null; });
    select.onchange = null;
    start.onclick = reselect.onclick = null;
  };
}'''
SCAN_HTML = '''<div class="scan-options">
  <fieldset><legend>Scan scope</legend>
    <label class="scope-option"><input type="radio" name="scan-scope" value="inbox" disabled>Scan full inbox + sent folder</label>
    <label class="scope-option"><input type="radio" name="scan-scope" value="folder" disabled><span data-label="folder">Scan selected folder + sent folder</span></label>
  </fieldset>
  <label hidden>Outlook folder<select aria-label="Outlook folder"></select></label>
  <div class="scan-actions"><button type="button" data-action="reselect" disabled>Select folder</button>
    <button type="button" data-action="start" disabled>Start scan</button></div>
</div>'''
OPEN_MESSAGE_JS = r'''export default function({parentElement, data, setTriggerValue}) {
  const button = parentElement.querySelector('button');
  if (!(navigator.userAgentData?.platform === 'Windows' || navigator.platform.startsWith('Win'))) {
    button.disabled = true;
    button.title = 'Use the Windows PC paired with Outlook Classic.';
    return;
  }
  button.onclick = () => {
    if (!/^prism-outlook:\/\/message\/\?data=[A-Za-z0-9_-]+$/.test(data.uri)) return;
    const link = document.createElement('a');
    link.href = data.uri;
    parentElement.appendChild(link);
    try {
      link.click();
      if (data.notify) setTriggerValue('open', true);
    } finally { link.remove(); }
  };
  return () => { button.onclick = null; };
}'''
BUTTON_CSS = '''button{font:inherit;border:1px solid var(--st-widget-border-color);border-radius:var(--st-button-radius);
  padding:.5rem .85rem;color:var(--st-text-color);background:var(--st-background-color);cursor:pointer}
  button:focus-visible{outline:2px solid var(--st-primary-color)}p{font:inherit;font-size:.85rem}p:empty{display:none}'''
SCAN_BUTTON_CSS = BUTTON_CSS + '''
  .scan-options{display:grid;gap:.65rem;padding:2px}
  .scan-options fieldset{border:0;padding:0;margin:0;display:grid;gap:.55rem;min-width:0}
  .scan-options legend{font-size:.875rem;margin-bottom:.4rem}
  .scan-options .scope-option{display:flex;align-items:center;gap:.65rem;min-height:2.75rem;padding:.55rem .75rem;
    border:1px solid var(--st-widget-border-color);border-radius:var(--st-button-radius);cursor:pointer;overflow-wrap:anywhere}
  .scope-option:has(input:checked){border-color:var(--st-primary-color)}
  .scope-option input{accent-color:var(--st-primary-color);margin:0;flex:none}
  .scan-options label{font-size:.875rem}
  .scan-options select{display:block;width:100%;margin-top:.35rem;font:inherit;color:var(--st-text-color);
    background:var(--st-secondary-background-color);border:1px solid var(--st-widget-border-color);
    border-radius:var(--st-button-radius);padding:.65rem}
  .scan-options select:focus-visible{outline:2px solid var(--st-primary-color)}
  .scan-actions{display:flex;justify-content:space-between;gap:.65rem;flex-wrap:wrap}
  .scan-actions [data-action="start"]{margin-left:auto}
  .scan-actions button{min-height:2.5rem;font-weight:600;overflow-wrap:anywhere}
  .scan-options button:hover:not(:disabled){color:var(--st-primary-color);border-color:var(--st-primary-color)}
  .scan-options button:disabled{opacity:.6;cursor:default}'''
def _connect_link(uri, *, auto_open=False):
    component = st.components.v2.component('prism_outlook_tracking_connect',
        html='<button type="button">Open Windows helper</button><p role="status" aria-live="polite"></p>',
        js=CONNECT_JS,
        css=BUTTON_CSS)
    component(data={'uri': uri, 'auto_open': auto_open}, key='outlook_tracking_connect', width='content')


def outlook_scan_controls(*, key, links=None, folder_name='', folders=None, poll=False):
    name = 'prism_outlook_request_sync_poll' if poll else 'prism_outlook_request_sync_choices'
    component = st.components.v2.component(name, html='<span hidden></span>' if poll else SCAN_HTML, js=SYNC_JS, css=SCAN_BUTTON_CSS)
    data = {'links': links, 'folderName': folder_name, 'folders': folders, 'poll': poll, 'selectionKey': key}
    return component(data=data, key=key, on_sync_change=lambda: None, on_tick_change=lambda: None).get('sync')


def open_message_button(engine, target, *, key, unavailable='Select one correspondence record linked to an Outlook email.',
                        on_open=None):
    if not target:
        st.button('Open in Outlook', key=key, disabled=True, help=unavailable)
        return
    if target.kind == 'classic':
        uri = outlook_messages.classic_uri(engine, target)
        if not uri:
            st.button('Open in Outlook', key=key, disabled=True, help='Reconnect the Windows helper in Reply tracking settings.')
            return
        helper_message_button(uri, key=key, on_open=on_open)
        return
    if target.kind == 'web':
        st.link_button('Open in Outlook', target.location, key=key, on_click=on_open or 'ignore')
        return



def helper_message_button(uri, *, key, on_open=None, preview=False):
    label = 'Load reply from Outlook' if preview else 'Open in Outlook'
    version = '2.6.15' if preview else '2.4'
    component = st.components.v2.component('prism_outlook_reply_preview' if preview else 'prism_outlook_open_message',
        html=f'<button type="button" title="Requires PRISM Outlook Helper {version}">{label}</button>',
        js=OPEN_MESSAGE_JS, css=BUTTON_CSS)
    component(data={'uri': uri, 'notify': on_open is not None}, key=key, width='content',
              **({'on_open_change': on_open} if on_open else {}))


def render(engine, *, show_track_replies=True):
    online = cloud_mode()
    if online and is_test_instance():
        st.info('Use Track replies → Load sample replies to test matching and follow-up.' if show_track_replies
                else 'Mailbox setup is available in the main PRISM app.')
        return
    relay = helper_relay.enabled_url() if online else ''
    owner = actor()
    _windows_setup(engine, owner, online, can_connect=not online or bool(relay))
    if online:
        st.caption('The current Outlook helper saves text for matched correspondence. Anyone with Track replies access in the workspace can read it.')
    if show_track_replies:
        from prism.shell import navigate
        st.button('Open Track replies', key='tracking:open_replies', on_click=navigate, args=('Track replies',))


def _windows_devices(engine, owner, online):
    devices = tracking.devices.c
    versions = tracking.helper_versions.c
    query = select(devices.id, devices.last_seen, devices.status, versions.version).select_from(
        tracking.devices.outerjoin(tracking.helper_versions, versions.device_id == devices.id)).where(
            devices.owner == owner, devices.active.is_(True), devices.secret != '')
    if online:
        query = query.join(helper_relay.pairings, helper_relay.pairings.c.device_id == devices.id)
    with engine.connect() as conn:
        return conn.execute(query.order_by(devices.created_at.desc()).limit(3)).mappings().all()


def helper_update_reminder(device):
    """Describe the update in Settings, beside the permanent download button."""
    from outreach.desktop_helper import helper_update_message

    if device and (message := helper_update_message(device)):
        st.warning(message)


def _helper_ready(device):
    return bool(device['last_seen']) or device['status'] == tracking.HELPER_READY_STATUS


@st.fragment(run_every='3s')
def _wait_for_helper_setup(engine, owner, online):
    principal = access.current()
    if (not principal or principal.email != owner or st.session_state.get('screen') != 'Settings'
            or st.session_state.get('prism:settings_section') != 'Reply tracking'):
        st.rerun()
    if not principal.admin and not user_access.has_outreach_access(user_access.snapshot(engine), principal):
        st.rerun()
    devices = _windows_devices(engine, owner, online)
    if not devices or any(_helper_ready(device) for device in devices):
        st.rerun()
    st.info('Waiting for the Windows helper to confirm your Outlook mailbox settings.')


def _windows_setup(engine, owner, online, *, can_connect):
    from outreach.helper_download import render_helper_download

    devices = _windows_devices(engine, owner, online)
    with st.container(border=True):
        st.markdown('#### Step 1 · Install on your Windows PC')
        st.write('Download and run the Windows helper on the PC that receives the replies. Install Outlook Classic if needed.')
        helper_update_reminder(next(iter(devices), None))
        render_helper_download(key='tracking_helper_download')
        with st.container(horizontal=True):
            st.link_button('Install Outlook Classic (if needed)', CLASSIC_URL)
            st.link_button('Install .NET Framework 4.8 (if prompted)', DOTNET_URL)
        st.caption('If you’re updating the helper, exit the PRISM reply tracker from the Windows tray before running the installer.')

    if not can_connect:
        st.info('Windows helper pairing is currently unavailable for this PRISM instance.')
        return
    with st.container(border=True, key='tracking_connection_step'):
        st.markdown('#### Step 2 · Connect Outlook Classic')
        connected = any(_helper_ready(device) for device in devices)
        if connected:
            st.success('Connected. Sync replies is ready to use.')
        else:
            st.write('Allow your browser to open the Windows helper and confirm the connection. Sign in to Outlook Classic if prompted, '
                     'then select the mailbox that receives candidate replies and choose **Save scan settings**.')
            if devices:
                _wait_for_helper_setup(engine, owner, online)
        request = st.session_state.get('tracking:pair_request')
        pending = request if devices and not connected and request and request['owner'] == owner else None
        if pending:
            st.caption('If your browser hasn’t opened the helper, choose **Open Windows helper**.')
            _connect_link(pending['uri'], auto_open=pending.pop('auto_open', False))
        label = 'Restart connection setup' if pending else 'Reconnect Outlook Classic' if devices else 'Connect Outlook Classic'
        if st.button(label, key='tracking:pair', type='tertiary' if pending or connected else 'primary',
                     help='Creates a new connection link and replaces the previous pairing.' if devices else None):
            uri = helper_relay.create_pairing(engine) if online else tracking.connect(engine)
            st.session_state['tracking:pair_request'] = {'owner': owner, 'uri': uri, 'auto_open': True}
            st.rerun()
        for device in devices:
            if device['last_seen']:
                last_check = datetime.fromisoformat(device['last_seen']).astimezone(timezone(timedelta(hours=8)))
                st.text(device['status'])
                st.caption('Last helper check · ' + last_check.strftime('%d %b %Y, %H:%M SGT'))
            if st.button('Disconnect Windows helper', key='tracking:disconnect:' + device['id']):
                disconnect = helper_relay.disconnect if online else tracking.disconnect
                disconnect(engine, device['id'])
                st.session_state.pop('tracking:pair_request', None)
                st.rerun()


def review_items(engine, audience, *, sent=False):
    from outreach.database import contacts
    from prism import responses
    from sourcing.outreach_sync import QUEUES
    with engine.connect() as conn:
        statement = select(tracking.inbox, tracking.devices.c.owner.label('mailbox_owner'),
            tracking.devices.c.active.label('mailbox_active')).join(
                tracking.devices, tracking.devices.c.id == tracking.inbox.c.device_id).where(
                tracking.inbox.c.state == ('sent_review' if sent else 'review'))
        if sent:
            statement = statement.where(tracking.devices.c.owner == actor())
        review = [dict(row) for row in conn.execute(statement.order_by(tracking.inbox.c.created_at.desc())).mappings()]
        if not review:
            return []
        invitations = responses.invitations
        workspace = 'founders' if audience == 'Founder' else 'judges'
        choices = {row['id']: dict(row) for row in conn.execute(select(invitations.c.id, invitations.c.name,
            invitations.c.subject, invitations.c.created_at, invitations.c.contact_type, invitations.c.recipient_email,
            invitations.c.contact_id,
            invitations.c.organization, invitations.c.sent_at).join(
                contacts, contacts.c.contact_id == invitations.c.contact_id).where(invitations.c.contact_type == audience,
                contacts.c.contact_type == audience, contacts.c.active.is_(True), contacts.c.source_queue == QUEUES[workspace],
                contacts.c.email == invitations.c.recipient_email)).mappings()}
    result = []
    for item in review:
        matches = {identifier: choices[identifier] for identifier in json.loads(item['suggestions']) if identifier in choices}
        if matches:
            result.append((item, matches))
    return result
