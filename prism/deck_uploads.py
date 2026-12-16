"""Upload pitch decks from the browser straight to the deck bucket, for online PRISM.

Cloud Run refuses requests over 32 MB, and an upload through it can reach a web instance that does not know the page.
Here the browser sends each file to a one-time Cloud Storage address made for that file, and PRISM reads it from the bucket.
A file that is uploaded but never evaluated is removed by the bucket's own expiry rule.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from uuid import uuid4

import streamlit as st

CSS = """
:host, section { font: inherit; color: var(--st-text-color); }
.zone { display: flex; align-items: center; gap: .85rem; padding: .75rem; border: 1px solid var(--st-border-color);
  border-radius: var(--st-base-radius); background: var(--st-secondary-background-color); }
.zone.over { border-color: var(--st-primary-color); }
button { font: inherit; cursor: pointer; color: var(--st-text-color); background: var(--st-background-color);
  border: 1px solid var(--st-border-color); border-radius: var(--st-button-radius); padding: .4rem .85rem; }
button:hover { border-color: var(--st-primary-color); color: var(--st-primary-color); }
button:focus-visible { outline: 2px solid var(--st-primary-color); outline-offset: 2px; }
.hint, .state { opacity: .72; font-size: .9em; }
ul { list-style: none; margin: .5rem 0 0; padding: 0; max-height: 19rem; overflow-y: auto; }
li { display: grid; grid-template-columns: minmax(0, 1fr) auto auto auto; align-items: center; gap: .75rem; padding: .4rem .25rem; }
.name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
progress { width: 7rem; height: .4rem; accent-color: var(--st-primary-color); }
.failed .state { opacity: 1; color: var(--st-red-color, #bd252b); }
[role=alert] { margin: .5rem 0 0; color: var(--st-red-color, #bd252b); }
[role=alert]:empty { display: none; }
"""
HTML = """<section><div class="zone"><button type="button" class="pick" aria-label="Upload pitch decks">Upload</button><span class="hint"></span></div>
<input type="file" accept=".pdf,application/pdf" multiple hidden><p role="alert"></p><ul></ul></section>"""
JS = """
const pages = new WeakMap();
const megabytes = size => (size / 1048576).toFixed(1) + ' MB';

function start(root) {
  const page = {files: new Map(), data: {}, report: null, opened: false};
  const list = root.querySelector('ul'), problem = root.querySelector('[role=alert]');
  const input = root.querySelector('input'), zone = root.querySelector('.zone');

  page.tell = () => page.report('files', [...page.files.values()].map(({id, name, size, state}) =>
    ({id, name, size, state: state === 'done' || state === 'failed' ? state : 'new'})));
  page.draw = () => {
    list.replaceChildren(...[...page.files.values()].map(entry => {
      const row = document.createElement('li');
      row.className = entry.state;
      const name = document.createElement('span'), state = document.createElement('span');
      name.className = 'name'; name.textContent = name.title = entry.name;
      state.className = 'state';
      state.textContent = entry.state === 'failed' ? entry.error : entry.state === 'done' ? megabytes(entry.size) : 'Uploading';
      const bar = document.createElement(entry.state === 'new' || entry.state === 'sending' ? 'progress' : 'span');
      if (bar.tagName === 'PROGRESS') { bar.max = 1; bar.value = entry.sent || 0; bar.setAttribute('aria-label', 'Upload progress'); }
      entry.bar = bar;
      const remove = document.createElement('button');
      remove.type = 'button'; remove.textContent = 'Remove'; remove.setAttribute('aria-label', 'Remove ' + entry.name);
      remove.onclick = () => { entry.request?.abort(); page.files.delete(entry.id); page.draw(); page.tell(); page.next(); };
      row.append(name, bar, state, remove);
      return row;
    }));
  };
  const fail = (entry, error) => { entry.state = 'failed'; entry.error = error; };
  page.next = () => {
    const waiting = [...page.files.values()];
    for (const entry of waiting.filter(item => item.state === 'new' && item.url && item.file)) {
      if (waiting.filter(item => item.state === 'sending').length >= 3) break;
      entry.state = 'sending';
      const request = entry.request = new XMLHttpRequest();
      const finish = error => {
        if (!page.files.has(entry.id)) return;
        if (error) fail(entry, error); else entry.state = 'done';
        entry.request = entry.file = null;
        page.draw(); page.tell(); page.next();
      };
      request.open('PUT', entry.url);
      request.setRequestHeader('Content-Type', 'application/pdf');
      request.upload.onprogress = event => { entry.sent = event.loaded / entry.size; entry.bar.value = entry.sent; };
      request.onload = () => finish(request.status < 300 ? '' : 'Upload failed. Remove it and add it again.');
      request.onerror = () => finish('Upload failed. Remove it and add it again.');
      request.send(entry.file);
    }
  };
  const add = chosen => {
    const refused = [];
    for (const file of chosen) {
      if (!/\\.pdf$/i.test(file.name)) refused.push(file.name + ' is not a PDF.');
      else if (!file.size) refused.push(file.name + ' is empty.');
      else if (file.size > page.data.megabytes * 1048576) refused.push(`${file.name} is larger than ${page.data.megabytes} MB.`);
      else if (page.files.size >= page.data.most) { refused.push(`Only ${page.data.most} decks can be added at a time.`); break; }
      else {
        const id = crypto.randomUUID();
        page.files.set(id, {id, name: file.name, size: file.size, file, state: 'new'});
      }
    }
    problem.textContent = refused.join(' ');
    page.draw(); page.tell();
  };
  root.querySelector('.pick').onclick = () => input.click();
  input.onchange = () => { add([...input.files]); input.value = ''; };
  zone.ondragover = event => { event.preventDefault(); zone.classList.add('over'); };
  zone.ondragleave = () => zone.classList.remove('over');
  zone.ondrop = event => { event.preventDefault(); zone.classList.remove('over'); add([...event.dataTransfer.files]); };

  page.update = (data, report) => {
    page.data = data; page.report = report;
    root.querySelector('.hint').textContent = `${data.megabytes} MB per file • PDF`;
    let changed = false;
    for (const saved of data.files) {
      let entry = page.files.get(saved.id);
      if (!entry) {
        if (page.opened) continue;  // Removed here a moment ago.
        // The page was left and opened again, which ends an unfinished upload.
        entry = {id: saved.id, name: saved.name, size: saved.size, state: saved.done ? 'done' : 'failed',
                 error: saved.error || 'Upload was interrupted. Remove it and add it again.'};
        page.files.set(saved.id, entry);
        changed ||= !saved.done && !saved.error;
      }
      entry.url = saved.url;
      if (saved.error && entry.state !== 'failed') { entry.request?.abort(); fail(entry, saved.error); }
    }
    page.opened = true;
    page.draw(); page.next();
    if (changed) page.tell();
  };
  return page;
}

export default function ({parentElement, data, setStateValue}) {
  const root = parentElement.querySelector('section');
  if (!pages.has(root)) pages.set(root, start(root));
  pages.get(root).update(data, setStateValue);
  return () => setTimeout(() => {
    if (!root.isConnected) for (const entry of pages.get(root).files.values()) entry.request?.abort();
  });
}
"""


@dataclass(frozen=True)
class StoredDeck:
    """A deck that is already in the bucket, named like a Streamlit upload."""
    name: str
    key: str


def _origin():
    """The address of the page, which is the only site allowed to use the upload address."""
    return st.context.headers.get('Origin')


def reconcile(saved, reported, files, *, most, limit, origin):
    """Bring ``saved`` uploads in line with the list the browser reports, whose values are checked here."""
    reported = {item['id']: item for item in reported or ()
                if isinstance(item, dict) and isinstance(item.get('id'), str) and isinstance(item.get('name'), str)
                and type(item.get('size')) is int}
    for gone in [key for key in saved if key not in reported]:
        files.delete(saved.pop(gone)['key'])
    added = []
    for key, item in reported.items():
        if key not in saved:
            name = item['name'].replace('\\', '/').rsplit('/', 1)[-1]
            entry = saved[key] = {'key': uuid4().hex, 'name': name, 'size': item['size'], 'url': '', 'done': False, 'error': ''}
            if item.get('state') != 'new':
                entry['error'] = 'Upload failed. Remove it and add it again.'
            elif len(saved) > most:
                entry['error'] = f'Only {most} decks can be added at a time.'
            elif not name.casefold().endswith('.pdf') or not 0 < item['size'] <= limit:
                entry['error'] = 'This file cannot be uploaded.'
            else:
                added.append(entry)
        elif not saved[key]['done'] and not saved[key]['error']:
            entry = saved[key]
            if item.get('state') == 'done' and files.size(entry['key']) == entry['size']:
                entry.update(done=True, url='')
            elif item.get('state') in ('done', 'failed'):
                entry.update(error='Upload failed. Remove it and add it again.', url='')

    def address(entry):
        try:
            entry['url'] = files.upload_url(entry['key'], entry['size'], origin)
        except ValueError as exc:
            entry['error'] = str(exc)
    if added:
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(address, added))


def uploader(files, *, key, most, megabytes):
    """Show the uploader. Returns the decks ready to evaluate and how many are still uploading."""
    state = key + ':saved'  # Kept apart from the component's own state, which ends when the page is left.
    saved = st.session_state.setdefault(state, {})

    def changed():
        reconcile(saved, st.session_state[key].get('files'), files, most=most, limit=megabytes * 1024 * 1024, origin=_origin())

    component = st.components.v2.component('prism_deck_uploader', html=HTML, css=CSS, js=JS)
    component(key=key, on_files_change=changed, data={'most': most, 'megabytes': megabytes, 'files': [
        {'id': item, **{field: entry[field] for field in ('name', 'size', 'url', 'done', 'error')}} for item, entry in saved.items()]})
    waiting = sum(not entry['done'] and not entry['error'] for entry in saved.values())
    return [StoredDeck(entry['name'], entry['key']) for entry in saved.values() if entry['done']], waiting


def forget(key):
    """Once submitted, the files belong to their evaluations."""
    st.session_state.pop(key + ':saved', None)
