"""Local workspace for scoring pitch decks and reading the saved results."""
from datetime import datetime, timezone
import subprocess
import sys
from uuid import uuid4

import streamlit as st

from prism import deck_analytics as analytics, deck_uploads
from prism.access import cloud_mode
from prism.deck_evaluation import CATEGORIES, FROM_MATCHING, DeckEvaluations, folder_decks, model_choices, model_clients
from prism.deck_reader import MAX_FILE_MB, MAX_SLIDES
from prism.deck_rubric import DIMENSIONS, MAX_LEVEL, MAX_TOTAL, RUBRIC
from prism.deck_scores import CURRENCY, file_key, money, money_display, score_heading
from prism.deck_startups import Startups
from prism.matching_ui import count_label, escape, local, nav_label  # noqa: F401 - the sidebar reads nav_label from here
from prism.research_voice import follow
from prism.runtime import RUNTIME_DIR
from sourcing.table import readonly_table, render_table, table_rows
from sourcing.ui import page_header

VIEWS = {'Evaluate': 'upload_file', 'Results': 'fact_check', 'Analytics': 'analytics', 'Settings': 'settings'}
KEY = 'prism:deck:'
OPEN = KEY + 'open'
ORIGIN = KEY + 'origin'
SCROLL = KEY + 'scroll'  # Where the page just opened should start.
# The Analytics sections that open results. Leaving a result returns to the one it was opened from.
SECTION = KEY + 'section'
TOP_LISTS, DISAGREEMENTS, DETAILS = 'prism_deck_top_lists', 'prism_deck_disagreements', 'prism_deck_details'
DETAILS_OPEN = KEY + 'details_open'
BATCH = KEY + 'batch'  # The latest upload in this session.
BATCH_TIMED = KEY + 'batch_timed'
UPLOADS = KEY + 'uploads'
CONFIRM = KEY + 'confirm_existing'
SELECTED = KEY + 'selected'
SCORES = KEY + 'scores_window'  # 'enter' or 'import' while that window is open.
FOLDER = KEY + 'folder'
RESULTS_MODEL, ALL_MODELS = KEY + 'results_model', 'All models'
MAX_DECKS = 10
MAX_ONLINE_DECKS = 20  # Online, files are the only way to add decks.
STATUS = {'queued': ('gray', 'Waiting'), 'paused': ('orange', 'Paused'), 'running': ('blue', 'Scoring'), 'failed': ('red', 'Failed'),
          'completed': ('green', 'Scored')}
SCORE_HELP = ('The average and total summarise the six levels for comparison. The rubric reads each dimension separately, '
              'and a dimension with no evidence in the deck counts as level 1.')


@st.cache_resource
def repository(_engine, _settings, url):
    providers = model_clients(_settings)
    if cloud_mode():
        from prism.cloud_work import CloudDecks, deck_files
        return follow('decks', url, CloudDecks(_engine, providers, deck_files()))
    return follow('decks', url, DeckEvaluations(_engine, providers, RUNTIME_DIR / 'decks'))


@st.cache_resource(max_entries=1, show_spinner=False)
def _startups(_store, url, revisions):
    return Startups([row for roster in _store.rosters() for row in roster['data']['startups']])


def matching_startups(engine):
    """The startups in Matching, read again only when its lists change."""
    from sqlalchemy import select
    from prism import matching_store, matching_ui
    store, table = matching_ui.repository(engine, str(engine.url)), matching_store.cohorts.c
    with engine.connect() as conn:
        revisions = tuple(sorted(tuple(row) for row in conn.execute(select(table.id, table.revision))))
    return _startups(store, str(engine.url), revisions) if revisions else Startups()


# Streamlit keeps the scroll position when the page content changes. Charts above the target load late and move it, so
# the position is held for a moment, unless the reader scrolls. Each request is followed once.
# At every click in Analytics the browser notes where that section and its tables are scrolled to, so that leaving a
# result can show the same row in the same place.
SCROLL_JS = """
const page = () => document.querySelector('[data-testid="stMain"]');
const find = section => section && document.querySelector('.st-key-' + section);
const offset = node => node.getBoundingClientRect().top - page().getBoundingClientRect().top;
function tables(node, found = []) {
  for (const item of node.querySelectorAll('*')) {
    if (item.matches('.contact-grid')) found.push(item);
    if (item.shadowRoot) tables(item.shadowRoot, found);
  }
  return found;
}
function remember(event) {
  const node = event.composedPath().find(item => /st-key-prism_deck_(top_lists|disagreements|details)/.test(item.className));
  if (!node || !page()) return;
  window.prismDeckPlace = {
    section: node.className.match(/st-key-(prism_deck_\w+)/)[1], top: offset(node),
    tables: tables(node).map(table => [table.getAttribute('aria-label'), table.scrollTop, table.scrollLeft]),
  };
}
export default function ({data}) {
  if (!window.prismDeckWatching) {
    window.prismDeckWatching = true;
    for (const name of ['pointerdown', 'keydown']) window.addEventListener(name, remember, true);
  }
  if (!data.id || window.prismDeckScroll === data.id || !page()) return;
  window.prismDeckScroll = data.id;
  const left = data.exact && window.prismDeckPlace?.section === data.section ? window.prismDeckPlace : {top: 16, tables: []};
  const until = Date.now() + 2500, events = ['wheel', 'touchstart', 'pointerdown', 'keydown'];
  const stop = () => {
    clearInterval(timer);
    for (const name of events) window.removeEventListener(name, stop, true);
  };
  const place = () => {
    if (window.prismDeckScroll !== data.id || Date.now() > until || !page()) return stop();
    const section = find(data.section);
    const move = section ? offset(section) - left.top : -page().scrollTop;
    if (Math.abs(move) > 1) page().scrollTop += move;
    if (!section || !left.tables.length) return;
    for (const table of tables(section)) {
      const saved = left.tables.find(([label]) => label === table.getAttribute('aria-label'));
      if (saved) [, table.scrollTop, table.scrollLeft] = saved;
    }
  };
  const timer = setInterval(place, 50);
  for (const name of events) window.addEventListener(name, stop, true);
  place();
}
"""


def start_page_at(section='', exact=False):
    """Start the next page at its top or at the container with this key; ``exact`` returns to the last click in it."""
    st.session_state[SCROLL] = {'id': uuid4().hex, 'section': section, 'exact': exact}


def apply_scroll():
    st.components.v2.component('prism_deck_scroll', js=SCROLL_JS)(
        data=st.session_state.get(SCROLL, {}), key=KEY + 'scroll_to', height=0)


def leave_result(origin):
    select_view(origin)
    if origin == 'Analytics':
        section = st.session_state.get(SECTION, '')
        if section == DETAILS:
            st.session_state[DETAILS_OPEN] = True  # Streamlit forgets it while the result is shown.
        start_page_at(section, exact=True)


def select_view(view):
    st.session_state[KEY + 'view'] = view
    st.session_state.pop(OPEN, None)


def open_result(key, origin='Results', section=''):
    """Show one result; ``origin`` and ``section`` are the page and the part of it that its back button returns to."""
    select_view('Results')
    st.session_state[OPEN] = key
    st.session_state[ORIGIN], st.session_state[SECTION] = origin, section
    start_page_at()


def nav_status(store):
    unfinished = store.unfinished()
    active = len(active_decks(unfinished))
    status = {}
    if active:
        status['Evaluate'] = ('blue', f'{active} in progress')
    elif unfinished:
        status['Evaluate'] = ('orange', f'! {len(unfinished)}')
    return status


def render(store, settings, actor, view):
    if message := st.session_state.pop(KEY + 'flash', ''):
        st.toast(message, icon=':material/check_circle:')
    startups = matching_startups(store.engine)
    if view in ('Results', 'Analytics') and startups:
        store.link(startups)
    if view == 'Analytics':
        from prism import deck_compare_ui
        deck_compare_ui.compare(store)
        apply_scroll()
        return
    if view == 'Settings':
        from prism import deck_settings_ui
        deck_settings_ui.settings_page(store, settings, actor)
        return
    if view != 'Results':
        evaluate(store, settings, actor, startups)
        return
    row = store.get(st.session_state[OPEN]) if st.session_state.get(OPEN) else None
    if row and row['status'] == 'completed':
        result_page(store, row, startups)
        apply_scroll()
    else:
        results(store, actor, startups)


def local_time(value):
    return f'{local(value):%d %b %Y, %H:%M}'


def duration(start, end=''):
    """Time between two saved timestamps, or until now; blank when the start was not recorded."""
    if not start:
        return ''
    finish = datetime.fromisoformat(end) if end else datetime.now(timezone.utc)
    return time_label((finish - datetime.fromisoformat(start)).total_seconds())


def time_label(seconds):
    minutes, seconds = divmod(max(0, round(seconds)), 60)
    if minutes >= 60:
        return f'{minutes // 60} h {minutes % 60:02d} min'
    return f'{minutes} min {seconds:02d} s' if minutes else f'{seconds} s'


def model_label(choice):
    return ' · '.join(choice)


def category_label(row):
    return row['category'] or 'No category'


def name_bullets(names, limit=10):
    lines = [f'- {escape(name)}' for name in names[:limit]]
    if len(names) > limit:
        lines.append(f'- and {len(names) - limit} more')
    st.markdown('\n'.join(lines))


def evaluate(store, settings, actor, startups):
    page_header('Evaluate', 'Upload pitch decks for the AI to score on six readiness dimensions, with a reason for each score.')
    if not store.accepts_uploads:
        st.warning('Deck uploads are not set up for online PRISM yet. Contact the administrator. Saved results are in Results.')
    elif choices := model_choices(settings, settings.load(), store.settings.load()['model']):
        upload_form(store, choices, actor, startups)
    else:
        st.warning('No language model is ready. Add an API key in Shared settings → Research tools → Language models.')
    progress(store)


def choose_folder():
    """Open the Windows folder window. PRISM runs on this computer, so the path can be read directly."""
    script = ('import sys, tkinter; from tkinter import filedialog; root = tkinter.Tk(); root.withdraw(); '
              'root.attributes("-topmost", True); '
              'sys.stdout.buffer.write(filedialog.askdirectory(title="Choose the folder with pitch decks", mustexist=True).encode())')
    try:
        chosen = subprocess.run([sys.executable, '-c', script], capture_output=True, timeout=300,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=True).stdout.decode().strip()
    except (OSError, subprocess.SubprocessError):
        st.session_state[KEY + 'flash'] = 'The folder window could not be opened. Paste the folder path instead.'
        return
    if chosen:
        st.session_state[FOLDER] = chosen.replace('/', '\\') if sys.platform == 'win32' else chosen


def upload_form(store, choices, actor, startups):
    generation = st.session_state.setdefault(UPLOADS, 0)
    online = cloud_mode()  # The server cannot read a folder on the organiser's computer.
    most, uploading = MAX_ONLINE_DECKS if online else MAX_DECKS, 0
    from_folder = not online and st.segmented_control(
        'Add decks from', ('Files', 'Folder'), default='Files', required=True, key=KEY + 'add_from',
        help=f'Files takes up to {MAX_DECKS} decks at a time. Use Folder for more.') == 'Folder'
    files = []
    if from_folder:
        with st.container(horizontal=True, vertical_alignment='bottom', gap='small'):
            folder = st.text_input('Folder with pitch decks', key=FOLDER, placeholder='D:\\Pitch decks 2027', width=560,
                                   help='Every PDF in this folder and its subfolders is included. The files stay where they are.')
            st.button('Browse', icon=':material/folder_open:', key=KEY + 'browse', on_click=choose_folder)
    elif online:
        st.markdown('Pitch decks (PDF)', help=f'Up to {most} decks at a time, each up to {MAX_SLIDES} slides.')
        files, uploading = deck_uploads.uploader(store.files, key=f'{UPLOADS}:{generation}', most=most, megabytes=MAX_FILE_MB)
    else:
        files = st.file_uploader('Pitch decks (PDF)', type='pdf', accept_multiple_files=True, max_upload_size=MAX_FILE_MB,
                                 key=f'{UPLOADS}:{generation}',
                                 help=f'Up to {most} decks at a time, each up to {MAX_SLIDES} slides.')
    # The key changes with each upload, so a category is never carried over to the next decks unnoticed.
    category = st.segmented_control('Category (required)', (*CATEGORIES, *([FROM_MATCHING] if startups else [])),
                                    key=f'{KEY}category:{generation}',
                                    help='Applies to every deck in this upload.' + (
                                        f' {FROM_MATCHING} uses the category of the startup named in each file name.' if startups else ''))
    choice = st.selectbox('Model', choices, format_func=model_label, key=KEY + 'model', width=325,
                          help='Models with an API key in Shared settings that can read slide images.')
    st.caption(f'Slide text and images are sent to {choice[0]}. Each deck uses one model request, or more if an answer needs '
               'correcting or a request has to be repeated. '
               + ('PRISM reads the files where they are and does not change them.' if from_folder
                  else 'PRISM deletes the file once the deck is scored.'))
    decks = folder_selection(store, folder, choice, startups) if from_folder else [
        (file, startups.find(file.name)) for file in files]
    unlinked = sum(not startup_id for _, startup_id in decks)
    if too_many := len(files) > most:
        st.error(f'Select up to {most} decks at a time' + ('.' if online else ', or choose Folder above.'))
    if uploading:
        st.caption(f'{count_label(uploading, "deck")} still uploading. Keep this page open.')
    if decks and not category:
        st.caption(':orange[Choose a category to continue.]' if startups else ':orange[Choose Beta or Infinity to continue.]')
    elif unlinked and category == FROM_MATCHING:
        st.caption(f':orange[{count_label(unlinked, "deck")} will have no category until linked to a startup in Results.]')
    if st.button(f'Evaluate {count_label(len(decks), "deck")}' if decks else 'Evaluate decks', type='primary',
                 icon=':material/play_arrow:', key=KEY + 'submit', disabled=not decks or too_many or bool(uploading) or not category):
        if from_folder:
            batch = start_batch()
            count = store.submit_folder(decks, choice, category, actor, startups=startups, batch=batch)
            st.session_state[KEY + 'flash'] = f'{count_label(count, "deck")} added.'
            st.session_state[KEY + 'problems'] = []
            st.rerun()
        elif existing_results(store, files):
            st.session_state[CONFIRM] = True
        else:
            submit_decks(store, decks, choice, category, actor, startups)
    # Saved in the session because the page reruns, which would close the window, whenever a deck finishes scoring.
    if st.session_state.get(CONFIRM) and (existing := existing_results(store, files)):
        st.dialog('Evaluate again?', on_dismiss=close_confirmation)(confirm_body)(
            store, decks, existing, choice, category, actor, startups)
    for name, problem in st.session_state.get(KEY + 'problems', ()):
        st.error(f'**{escape(name)}** was not added. {escape(problem)}')


def folder_selection(store, folder, choice, startups):
    """The folder's decks to score, each with its startup ID when one is recognised."""
    if not folder:
        return []
    try:
        paths = folder_decks(folder)
    except ValueError as exc:
        st.error(escape(exc))
        return []
    if not paths:
        st.info('This folder has no PDF files.')
        return []
    sources, names = store.known(choice)
    known = {path for path in paths if str(path).casefold() in sources or file_key(path.name) in names}
    note = f'**{count_label(len(paths), "pitch deck")} found.**'
    if known and st.checkbox(f'Skip the {len(known):,} already scored or waiting with this model', value=True, key=KEY + 'skip_known'):
        paths = [path for path in paths if path not in known]
    root = paths[0].parents if paths else ()
    top = next((parent for parent in root if str(parent).casefold() == folder.strip().strip('"').rstrip('\\/').casefold()), None)
    decks = [(path, startups.find(path.name, folder='' if path.parent == top else path.parent.name)) for path in paths]
    missing = [path.name for path, startup_id in decks if not startup_id]
    if startups and decks:
        note += f' {len(decks) - len(missing):,} of {len(decks):,} to score match a startup in Matching.'
    st.markdown(note)
    if startups and missing:
        with st.expander(f'{count_label(len(missing), "deck")} without a startup'):
            st.caption('Start the file name, or its folder name, with the startup ID. You can also score these decks now and '
                       'link each one on its page in Results.')
            name_bullets(missing, 30)
    return decks


def start_batch():
    st.session_state[BATCH], st.session_state[BATCH_TIMED] = uuid4().hex, True
    st.session_state[UPLOADS] += 1  # A new key clears the uploader and the category.
    return st.session_state[BATCH]


def existing_results(store, files):
    """Uploaded file names that already have a result, matched like human scores: capitals are ignored."""
    saved = {file_key(row['file_name']) for row in store.completed()}
    return [file.name for file in files if file_key(file.name) in saved]


def close_confirmation():
    st.session_state.pop(CONFIRM, None)


def confirm_body(store, decks, existing, choice, category, actor, startups):
    count = len(existing)
    st.write('The following file already has results:' if count == 1 else f'The following {count} files already have results:')
    name_bullets(existing)
    st.caption('Earlier results are kept, and the new results are added to the table.')
    with st.container(horizontal=True, gap='small'):
        if st.button(f'Evaluate {count_label(len(decks), "deck")}', type='primary', key=CONFIRM + ':yes'):
            close_confirmation()
            submit_decks(store, decks, choice, category, actor, startups)
        if st.button('Cancel', key=CONFIRM + ':no'):
            close_confirmation()
            st.rerun()


def submit_decks(store, decks, choice, category, actor, startups):
    uploads = f'{UPLOADS}:{st.session_state[UPLOADS]}'
    problems, batch = [], start_batch()
    with st.spinner('Checking files…'):
        try:
            for file, startup_id in decks:
                options = {'startup_id': startup_id, 'startups': startups, 'batch': batch, 'start': False}
                try:
                    if isinstance(file, deck_uploads.StoredDeck):
                        store.submit_stored(file.name, file.key, choice, category, actor, **options)
                    else:
                        store.submit(file.name, file.getvalue(), choice, category, actor, **options)
                except ValueError as exc:
                    problems.append((file.name, str(exc)))
        finally:
            deck_uploads.forget(uploads)
            store.start_waiting(len(decks) - len(problems))
    st.session_state[KEY + 'problems'] = problems
    st.rerun()


def progress_rows(store):
    """Everything unfinished, plus the scored decks of the upload being followed."""
    batch = st.session_state.get(BATCH)
    if not batch:  # After PRISM was closed, follow the upload that is still being scored.
        batch = next((row['batch'] for row in reversed(store.progress()) if row['status'] != 'failed'), '')
    return store.progress(batch)


def active_decks(rows):
    return {row['id'] for row in rows if row['status'] in ('queued', 'running')}


def progress(store):
    store.tend()
    rows = progress_rows(store)
    if not rows:
        return
    st.subheader('Progress', anchor=False)
    active, large = active_decks(rows), len(rows) > MAX_DECKS

    def body():
        store.tend()
        current = progress_rows(store)
        queue_actions(store, current)
        if large:
            large_progress(store, current)
        else:
            batch_time([row for row in current if row['batch'] and row['batch'] == st.session_state.get(BATCH)])
            for row in current:
                progress_row(store, (store.get(row['id']) or row) if row['status'] == 'completed' else row)
        # Refresh the sidebar counts, and stop polling when the last deck finishes. A large upload refreshes less often.
        # This comes last: refreshing before the buttons are drawn would lose a click made meanwhile.
        finished = len(active) - len(active_decks(current))
        if finished and (not large or finished >= 25 or not active_decks(current)):
            st.rerun()

    st.fragment(run_every=('2s' if large else '1s') if active else None)(body)()


def queue_actions(store, rows):
    """Stop, continue and retry for the whole queue."""
    counts = {status: sum(row['status'] == status for row in rows) for status in STATUS}

    def run(action, message):
        count = action()
        st.session_state.pop(BATCH_TIMED, None)  # The total time would include the wait.
        st.session_state[KEY + 'flash'] = message.format(count_label(count, 'deck'))
        st.rerun()

    if counts['paused']:
        reason = next((row['error'] for row in rows if row['status'] == 'paused' and row['error']), '')
        text = f'{count_label(counts["paused"], "deck")} paused.'
        (st.warning if reason else st.info)(text + (f' {escape(reason)} Continue when this is solved.' if reason else ''))
    if not (counts['queued'] or counts['paused'] or counts['failed'] > 1):
        return
    with st.container(horizontal=True, gap='small'):
        if counts['queued'] and st.button('Pause', icon=':material/pause:', key=KEY + 'pause',
                                          help='Decks being scored now still finish.'):
            run(store.pause, '{} paused.')
        if counts['paused'] and st.button('Continue', type='primary', icon=':material/play_arrow:', key=KEY + 'continue'):
            run(store.resume, 'Scoring continues for {}.')
        if counts['failed'] > 1 and st.button(f'Retry all failed ({counts["failed"]:,})', icon=':material/refresh:',
                                              key=KEY + 'retry_all'):
            run(store.retry_all, 'Retrying {}.')
        for status, label in (('failed', 'Remove all failed'), ('paused', 'Remove all paused')):
            if counts[status] > 1:
                with st.popover(label, icon=':material/delete:', key=f'{KEY}remove_{status}'):
                    st.write(f'Take {count_label(counts[status], "deck")} off this list? Files in your own folder are not deleted.')
                    if st.button(label, type='primary', key=f'{KEY}remove_{status}_confirm'):
                        run(lambda status=status: store.remove_unfinished(status), '{} removed.')


def time_left(rows, workers):
    """An estimate from the decks already scored; blank until a few have finished."""
    taken = [(datetime.fromisoformat(row['finished_at']) - datetime.fromisoformat(row['started_at'])).total_seconds()
             for row in rows if row['status'] == 'completed' and row['started_at']]
    waiting = len(active_decks(rows))
    if len(taken) < 5 or not waiting:
        return ''
    recent = taken[-50:]
    return time_label(max(60, sum(recent) / len(recent) * waiting / min(waiting, workers)))


def large_progress(store, rows):
    """Totals instead of one line for each deck, then the decks that need attention."""
    counts = {status: sum(row['status'] == status for row in rows) for status in STATUS}
    batch_time([row for row in rows if row['batch'] and row['batch'] == st.session_state.get(BATCH)], finished=False)
    st.progress((counts['completed'] + counts['failed']) / len(rows),
                f'**{counts["completed"]:,} of {len(rows):,} decks scored**')
    facts = [f'{counts[status]:,} {STATUS[status][1].lower()}' for status in ('running', 'queued', 'paused', 'failed') if counts[status]]
    if left := time_left(rows, store.settings.load()['workers']):
        facts.append(f'about {left} left')
    st.caption(' · '.join(facts))
    # Many decks may share a name such as "Pitch Deck.pdf".
    if scoring := [' · '.join(filter(None, (row['startup_id'], row['file_name']))) for row in rows if row['status'] == 'running']:
        st.caption('Scoring now: ' + escape(', '.join(scoring)))
    if failed := [row for row in rows if row['status'] == 'failed']:
        st.markdown('**Failed decks**')
        readonly_table(failed, {'Deck': 'file_name', 'Reason': 'error'}, key=KEY + 'failed', label='Failed decks', column_width=300)


def batch_time(rows, finished=True):
    """Time for a whole upload of several decks, from upload until the last one finishes."""
    if len(rows) < 2 or not st.session_state.get(BATCH_TIMED):
        return
    start, waiting = min(row['created_at'] for row in rows), len(active_decks(rows))
    if waiting:
        st.markdown(f'**Elapsed: {duration(start)}**' + (f' · {len(rows) - waiting} of {len(rows)} decks finished' if finished else ''))
    else:
        st.markdown(f'**Total time: {duration(start, max(row["finished_at"] for row in rows))}** for {len(rows):,} decks')


def progress_row(store, row):
    color, label = STATUS[row['status']]
    with st.container(border=True, horizontal=True, vertical_alignment='center', horizontal_alignment='distribute',
                      key=KEY + 'row:' + row['id']):
        with st.container(width='stretch', gap=None):
            st.markdown(f'**{escape(row["file_name"])}** :{color}-badge[{label}]')
            slides = [count_label(row['slide_count'], 'slide')] if row['slide_count'] else []  # Counted when a folder's deck is read.
            detail = ' · '.join([category_label(row), *slides, escape(row['model'])])
            if row['status'] == 'completed':
                detail += f' · average {row["result"]["average"]:.2f} · total {row["result"]["total"]} / {MAX_TOTAL}'
            if row['status'] == 'running':
                detail += f' · elapsed {duration(row["started_at"])}'
            elif row['status'] == 'completed' and row['started_at']:
                detail += f' · time taken {duration(row["started_at"], row["finished_at"])}'
            st.caption(detail)
            if row['error']:
                st.caption(f':red[{escape(row["error"])}]')
        if row['status'] == 'completed':
            if st.button('View result', key=KEY + 'view_result:' + row['id']):
                open_result(row['id'])
                st.rerun()
        if row['status'] == 'failed':
            row_action(retry_deck(store), 'Retry', 'refresh', row['id'])
        if row['status'] in ('failed', 'queued', 'paused'):
            row_action(store.remove, 'Remove', 'delete', row['id'])


def retry_deck(store):
    def retry(key):
        store.retry(key)
        st.session_state.pop(BATCH_TIMED, None)  # The upload's total would include the wait before the retry.
    return retry


def row_action(action, label, icon, key):
    if st.button(label, icon=f':material/{icon}:', key=f'{KEY}{label}:{key}'):
        try:
            action(key)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.rerun()


def manual_score(scores, row):
    return scores.get(analytics.deck_key(row), {}).get('score')


def result_record(row, scores, currency):
    result, manual = row['result'], manual_score(scores, row)
    # Sorted by the full time; the result page and the export also show the year.
    evaluated = f'{local(row["finished_at"]):%d %b, %H:%M}'
    # A fixed two decimals keeps the shared grid's numeric-aware text sort correct.
    return {'id': row['id'], 'name': row['file_name'], 'startup': result['venture_name'], 'category': row['category'],
            'startup_id': analytics.startup_id(row),
            'average': f'{result["average"]:.2f}',
            'total': result['total'], 'manual': manual,
            '_display': {**money_display('manual', manual, currency)['_display'], 'evaluated': evaluated},
            **{code: result['scores'][code]['level'] for code in DIMENSIONS},
            'model': row['model'], 'evaluated': row['finished_at']}


RESULT_COLUMNS = {'Deck': 'name', 'Startup': 'startup', 'Category': 'category', 'Average': 'average', 'Total': 'total',
                  'Human': 'manual',
                  **{code: code for code in DIMENSIONS}, 'Model': 'model', 'Evaluated': 'evaluated'}


def export(rows, scores, currency=CURRENCY):
    """One row per deck and dimension, so every reason stays next to its score."""
    from prism.downloads import table_xlsx
    records = [{'deck': row['file_name'], 'startup': row['result']['venture_name'], 'category': row['category'],
                'average': row['result']['average'],
                'total': row['result']['total'], 'manual': manual_score(scores, row),
                'dimension': f'{code} · {RUBRIC[code]["name"]}',
                'level': score['level'], 'reason': score['reason'], 'slides': ', '.join(map(str, score['slides'])),
                'gap': score['gap'], 'evidence': 'No evidence in the deck' if score['no_evidence'] else 'Evidence cited',
                'model': model_label((row['provider'], row['model'])), 'rubric': row['rubric_version'],
                'evaluated': local_time(row['finished_at']), 'taken': duration(row['started_at'], row['finished_at']),
                'actor': row['actor'], 'startup_id': analytics.startup_id(row)}
               for row in rows for code, score in row['result']['scores'].items()]
    headings = [('Deck', 'deck'), ('Startup', 'startup'), ('Category', 'category'),
                ('Average', 'average'), (f'Total (of {MAX_TOTAL})', 'total'),
                (score_heading(currency), 'manual'), ('Dimension', 'dimension'), ('Level (1-9)', 'level'),
                ('Reason', 'reason'), ('Slides', 'slides'),
                ('Missing for next level', 'gap'), ('Evidence', 'evidence'), ('Model', 'model'), ('Rubric', 'rubric'),
                ('Evaluated', 'evaluated'), ('Time taken', 'taken'), ('Evaluated by', 'actor'),
                ('Startup ID', 'startup_id')]
    return table_xlsx(records, headings, sheet_name='AI scores')


def open_scores(window):
    st.session_state[SCORES] = window


def add_scores(category):
    """From Analytics: show this category's decks in Results, ready for their human scores."""
    select_view('Results')
    st.session_state[KEY + 'results_category'], st.session_state[KEY + 'search'] = category, ''
    st.session_state[RESULTS_MODEL] = ALL_MODELS
    open_scores('enter')


def results(store, actor, startups):
    from prism import deck_compare_ui
    actions = page_header('Results', 'AI and human scores. Select a deck to read the reasons, or tick decks to enter scores or delete them.',
                          column_widths=(1, 1))
    rows = store.completed()
    grouped, scores, _ = deck_compare_ui.linked_scores(store, rows)
    shown = results_table(store, rows, scores, startups)
    decks = deck_compare_ui.score_rows(grouped, scores)
    selected = [row for row in shown if row['id'] in st.session_state.get(SELECTED, ())]
    in_view = {analytics.deck_key(row) for row in selected or shown}
    to_enter = [deck for deck in decks if deck['key'] in in_view or deck['status'] == deck_compare_ui.NO_DECK and not selected]
    with actions:
        st.button('Import scores', icon=':material/upload:', key=KEY + 'import_scores', on_click=open_scores, args=('import',),
                  help='Add human scores from a CSV or Excel file.')
        if shown:
            st.download_button('Download Excel', lambda: export(shown, scores, store.settings.load()['currency']), file_name='PRISM_AI_scores.xlsx', on_click='ignore',
                               icon=':material/download:', key=KEY + 'download', help='Scores and reasons for the decks shown.')
    if decks:
        results_footer(store, len(shown), len(rows), selected, to_enter)
    # Saved in the session so that the window stays open when the page refreshes behind it.
    if st.session_state.get(SCORES) == 'enter':
        deck_compare_ui.enter_window(store, to_enter, actor)
    elif st.session_state.get(SCORES) == 'import':
        deck_compare_ui.import_window(store, decks, actor)


def results_footer(store, shown, total, selected, to_enter):
    """The bar fixed below the table, laid out like the ones in Sourcing."""
    with st.bottom.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
        st.caption(f'{shown:,} of {count_label(total, "result")} · {len(selected):,} selected', help=SCORE_HELP)
        with st.container(horizontal=True, horizontal_alignment='right', gap='xsmall', width='content'):
            st.button('Enter scores', icon=':material/edit_note:', type='primary', key=KEY + 'enter_scores', on_click=open_scores,
                      args=('enter',), disabled=not to_enter,
                      help='Type human scores for the selected decks, or for every deck shown if none is selected.')
            with st.container(width='content', key='remove_deck_results'):  # PRISM's red style for deleting.
                delete = st.button('Delete', icon=':material/delete:', key=KEY + 'delete_selected', disabled=not selected,
                                   help='Delete the selected results. Human scores are kept.')
    if delete:
        st.dialog(f'Delete {count_label(len(selected), "result")}?')(delete_body)(store, selected)


def results_table(store, rows, scores, startups):
    """The filters and the table; returns the results shown."""
    if not rows:
        st.info('No decks have been scored yet. You can already import human scores; PRISM links them by file name later.')
        st.button('Evaluate decks', type='primary', key=KEY + 'to_evaluate', on_click=select_view, args=('Evaluate',))
        return []
    models = [ALL_MODELS, *dict.fromkeys(sorted(model_label((row['provider'], row['model'])) for row in rows))]
    if st.session_state.get(RESULTS_MODEL) not in models:
        st.session_state[RESULTS_MODEL] = ALL_MODELS
    model = st.session_state[RESULTS_MODEL]  # Read before its list is drawn, so the category counts follow it.
    rows = [row for row in rows if model in (ALL_MODELS, model_label((row['provider'], row['model'])))]
    labels = [category_label(row) for row in rows]
    counts = {'All categories': len(rows), **{name: labels.count(name) for name in CATEGORIES}}
    if 'No category' in labels:
        counts['No category'] = labels.count('No category')
    unlinked = {row['id'] for row in rows if not analytics.startup_id(row)} if startups else set()
    if unlinked:
        counts['Not linked'] = len(unlinked)
    category_key = KEY + 'results_category'
    if st.session_state.get(category_key) not in counts:
        st.session_state[category_key] = 'All categories'
    with st.container(horizontal=True, vertical_alignment='center', gap='small', key='filters-deck-results'):
        chosen = st.pills('Category', list(counts), required=True, key=category_key, persist_state='session',
                          format_func=lambda name: f'{name} ({counts[name]:,})', label_visibility='collapsed')
        st.selectbox('Model', models, key=RESULTS_MODEL, width=230, label_visibility='collapsed', persist_state='session')
        query = st.text_input('Search results', type='search', key=KEY + 'search', placeholder='Search deck, startup, ID or model',
                              icon=':material/search:', width=260, label_visibility='collapsed',
                              persist_state='session').strip().casefold()
        shown = [row for row in rows if (row['id'] in unlinked if chosen == 'Not linked' else
                                         chosen in ('All categories', category_label(row)))
                 and query in ' '.join((row['file_name'], row['result']['venture_name'], row['startup_id'], row['model'])).casefold()]
        # Only decks in view stay ticked, so Delete never removes one that the filter hides.
        ticked = set(st.session_state.get(SELECTED, ()))
        selected = st.session_state[SELECTED] = [row['id'] for row in shown if row['id'] in ticked]
    if not shown:
        st.info('No results match this view.')
        return []

    def open_row(key):
        open_result(key)
        st.rerun()

    if chosen == 'Not linked':
        st.caption('These decks match no startup in Matching. Select a deck to link it.')
    currency = store.settings.load()['currency']
    records = [result_record(row, scores, currency) for row in shown]
    columns = RESULT_COLUMNS
    if startups and len(unlinked) < len(rows):
        columns = {'Deck': 'name', 'Startup ID': 'startup_id', **RESULT_COLUMNS}
    cells = [{**cell, '_display': record['_display']} for cell, record in zip(table_rows(records, columns), records)]
    render_table(cells, list(columns.items()), key=KEY + 'results', label='Deck results', selected=selected,
                 on_selection=lambda keys: st.session_state.update({SELECTED: keys}), on_row_open=open_row,
                 open_on_click=True, column_width=72)
    return shown


def delete_body(store, rows):
    name_bullets([row['file_name'] for row in rows])
    st.caption('This cannot be undone. Human scores are kept.')
    with st.container(horizontal=True, gap='small'):
        with st.container(width='content', key='remove_deck_results_confirm'):
            confirmed = st.button(f'Delete {count_label(len(rows), "result")}', type='primary', key=SELECTED + ':delete')
        if confirmed:
            removed = store.remove_results([row['id'] for row in rows])
            st.session_state[SELECTED] = []
            st.session_state[KEY + 'flash'] = f'{count_label(removed, "result")} deleted.'
            st.rerun()
        if st.button('Cancel', key=SELECTED + ':cancel'):
            st.rerun()


def result_page(store, row, startups):
    result, taken = row['result'], duration(row['started_at'], row['finished_at'])
    origin = st.session_state.get(ORIGIN, 'Results')
    # The bar holding this button stays at the top of the window while the page scrolls.
    with st.container(key='prism_deck_back'):
        st.button('Back to all results' if origin == 'Results' else f'Back to {origin}', icon=':material/arrow_back:',
                  type='primary', key=KEY + 'back', on_click=leave_result, args=(origin,))
    actions = page_header(escape(result['venture_name'] or row['file_name']),
                          f'{escape(row["file_name"])} · {category_label(row)} · {count_label(row["slide_count"], "slide")} · '
                          f'{escape(model_label((row["provider"], row["model"])))} · {local_time(row["finished_at"])} · '
                          + (f'time taken {taken} · ' if taken else '') + escape(row['actor']))
    with actions:
        with st.popover('Delete', icon=':material/delete:', key=KEY + 'delete'):
            st.write('Delete this result? This cannot be undone.')
            if st.button('Delete result', type='primary', key=KEY + 'delete_confirm'):
                store.remove(row['id'])
                st.session_state[KEY + 'flash'] = 'Result deleted.'
                select_view('Results')
                st.rerun()
    if startups:
        link_startup(store, row, startups)
    with st.container(horizontal=True, gap='large'):
        st.metric('Average score', f'{result["average"]:.2f} / {MAX_LEVEL}', width='content', help=SCORE_HELP)
        st.metric('Total score', f'{result["total"]} / {MAX_TOTAL}', width='content')
        from prism.deck_compare_ui import linked_scores
        if (score := manual_score(linked_scores(store)[1], row)) is not None:
            st.metric('Human score', money(score, store.settings.load()['currency']), width='content')
    for code, score in result['scores'].items():
        dimension_card(code, score)
    st.caption('Scores reflect what this deck shows. Its claims have not been verified.')


def link_startup(store, row, startups):
    key, linked = KEY + 'startup:' + row['id'], analytics.startup_id(row)

    def change():
        chosen = st.session_state[key] or ''
        store.set_startup(row['id'], chosen, startups)
        st.session_state[KEY + 'flash'] = f'Linked to {startups.label(chosen)}.' if chosen else 'Link removed.'

    st.session_state[key] = linked or None
    options = sorted(startups.by_id) if linked in startups.by_id or not linked else [linked, *sorted(startups.by_id)]
    st.selectbox('Startup in Matching', options, key=key, format_func=startups.label, placeholder='Not linked', on_change=change,
                 width=420, help='Linking uses the category from Matching and applies to every result for this file. '
                                 'Scores can then be imported by startup ID.')


def dimension_card(code, score):
    with st.container(border=True, key=KEY + 'dimension:' + code):
        level, detail = st.columns([1, 4], gap='medium')
        with level:
            st.metric(code, f'{score["level"]} / {MAX_LEVEL}')
            st.progress(score['level'] / MAX_LEVEL)
            if score['no_evidence']:
                st.badge('No evidence in deck', color='orange')
        with detail:
            st.subheader(RUBRIC[code]['name'], anchor=False)
            st.caption(f'Level {score["level"]}: {RUBRIC[code]["levels"][score["level"]]}')
            st.markdown(f'**Reason:** {escape(score["reason"])}')
            if score['slides']:
                st.markdown('**Slides:** ' + ', '.join(map(str, score['slides'])))
            if score['gap']:
                st.markdown(f'**Missing for the next level:** {escape(score["gap"])}')
