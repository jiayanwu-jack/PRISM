"""One way to edit, save and leave every PRISM settings page.

A ``Draft`` keeps unsaved values for one page. Nothing is saved until Save changes, which then lists what changed.
Every control that leaves a page goes through ``leave`` or ``picked``, so unsaved changes are never dropped without asking.
"""
from copy import deepcopy
import re

import streamlit as st

from prism.dialogs import is_open

ACTIVE, LEAVING, NEXT = 'prism:settings_active', 'prism:settings_leaving', 'prism:settings_next'
NOTICE, PICKED = 'prism:settings_notice', 'prism:settings_picked'
UNLOAD_JS = """
export default function ({data, parentElement}) {
  parentElement.prismUnload?.();
  const warn = event => { if (!window.__prismLeaving) event.preventDefault(); };
  const stop = () => window.removeEventListener('beforeunload', warn);
  if (data.changed) window.addEventListener('beforeunload', warn);
  parentElement.prismUnload = stop;
  return stop;
}
"""


def plural(count, noun):
    return f'{count:,} {noun}' + ('' if count == 1 else 's')


def shown(value):
    """A setting's value as people read it."""
    if isinstance(value, bool):
        return 'On' if value else 'Off'
    if isinstance(value, (list, tuple)):
        return ', '.join(map(str, value)) or 'None'
    if isinstance(value, (int, float)):
        return f'{value:,}'
    return 'Blank' if value is None or value == '' else str(value)


def plain(text):
    """Text that is shown as typed, because tables and captions read Markdown."""
    return re.sub(r'([\\`*_\[\]<>$~]|:(?=\w))', r'\\\1', str(text))


def around_change(old, new, limit=120, margin=30):
    """Both texts, or only the part around the first difference when they are long."""
    flat = ' '.join(old.split()), ' '.join(new.split())
    if flat[0] == flat[1]:
        return 'Earlier formatting', 'New formatting'
    if max(len(old), len(new)) <= limit:
        return old, new
    first = next((index for index, pair in enumerate(zip(*flat)) if pair[0] != pair[1]), min(map(len, flat)))
    start = max(0, first - margin)

    def part(text):
        end = start + limit
        return ('…' if start else '') + text[start:end].strip() + ('…' if end < len(text) else '')
    return part(flat[0]), part(flat[1])


def get(values, name):
    for part in name.split('.'):
        values = values[part]
    return values


def put(values, name, value):
    *parents, last = name.split('.')
    for part in parents:
        values = values[part]
    values[last] = value


def merge(base, mine, theirs):
    """Their saved values, with every value changed here since ``base`` kept."""
    if all(isinstance(value, dict) for value in (base, mine, theirs)):
        return {key: merge(base.get(key), mine.get(key), theirs.get(key)) for key in {**theirs, **mine}}
    return deepcopy(theirs if mine == base else mine)


def _widgets(prefix):
    return {key: st.session_state[key] for key in st.session_state if str(key).startswith(prefix)}


def _edited(key):
    """Whether a page has unsaved changes, including an edit that arrived together with the current click."""
    state = st.session_state.get(key) or {}
    now = _widgets(f'{key}:{state.get("round", 0)}:')
    return bool(state.get('changed')) or any(name in now and now[name] != value
                                             for name, value in state.get('widgets', {}).items())


def _forget(key):
    """Drop the unsaved values. A new round gives every field a new widget."""
    st.session_state[key] = {'round': st.session_state.get(key, {}).get('round', 0) + 1}


class Draft:
    """Unsaved values for the page ``key``. ``saved`` is what is stored now; names use dots for nested values."""

    def __init__(self, key, saved, *, secrets=()):
        state = st.session_state.setdefault(key, {'round': 0})
        if 'saved' not in state or state['saved'] != saved and not _edited(key):
            first = 'saved' not in state
            state.update(round=state['round'] + (not first), saved=deepcopy(saved), values=deepcopy(saved), changed=False,
                         widgets={}, initial={})
        self.key, self.state, self.latest = key, state, saved
        state['secrets'] = list(secrets)
        self.prefix = f'{key}:{state["round"]}:'
        self.saved, self.values = state['saved'], deepcopy(state['values'])
        self.stale = self.saved != saved  # Someone else saved while there were edits here.
        self.fields, self.marked = {}, []

    def start(self, name, value, widget=None):
        """What a field began with. It must not change while its widget is on the page."""
        initial = self.state['initial']
        if (widget or self.prefix + name) not in st.session_state or name not in initial:
            initial[name] = deepcopy(value)
        return initial[name]

    def describe(self, name, label, show=shown):
        """List changes to ``name`` under ``label``."""
        self.fields[name] = (label, show)

    def field(self, where, kind, label, name, options=None, *, report='', show=shown, clearable=False, undo=True, **kwargs):
        key = self.prefix + name
        start = self.start(name, get(self.values, name))
        if options is not None:
            choices = list(options)
            if kind in ('selectbox', 'radio'):
                kwargs['index'] = choices.index(start)
            else:
                kwargs['default'] = start
            value = getattr(where, kind)(label, choices, key=key, **kwargs)
        elif clearable:
            # As the widget's own value, it would come back whenever the box is cleared.
            st.session_state.setdefault(key, start)
            value = getattr(where, kind)(label, key=key, value=None, **kwargs)
        else:
            value = getattr(where, kind)(label, key=key, value=start, **kwargs)
        if isinstance(value, str) and options is None and value != start:
            value = value.strip()
        elif isinstance(value, (list, tuple)) and options is not None and kind in ('pills', 'segmented_control'):
            value = [option for option in choices if option in value]
        put(self.values, name, value)
        self.describe(name, report or label, show)
        if undo:
            self.undo(where, name, show=show)
        return value

    def undo(self, where, *names, show=shown, text=None):
        """A button under a changed field with its saved value."""
        if all(get(self.values, name) == get(self.saved, name) for name in names):
            return
        self.marked.append(self.prefix + names[0])
        where.button(f'Undo · saved value: {plain(text or show(get(self.saved, names[0])))}', type='tertiary', icon=':material/undo:',
                     key=f'{self.key}:undo:{names[0]}', on_click=self._revert, args=(names,))

    def _revert(self, names):
        values = deepcopy(self.state['values'])
        for name in names:
            put(values, name, deepcopy(get(self.saved, name)))
        self.restart(values)

    def restart(self, values):
        """Show ``values`` as unsaved changes."""
        self.state.update(round=self.state['round'] + 1, values=deepcopy(values), changed=values != self.state['saved'],
                          widgets={}, initial={})

    def rows(self, before, after, names=None):
        rows = []
        for name in self.fields if names is None else names:
            label, show = self.fields[name]
            old, new = get(before, name), get(after, name)
            if old != new:
                rows.append((label, *around_change(show(old), show(new))))
        return rows

    def finish(self, title, save, *, effect='', note=None, problem='', status='All changes saved.', unsaved='', defaults=None,
               defaults_help='Fills in the default settings. Nothing changes until you save.', locked=False, typed=False,
               compare=None, extra=None, actions=(), save_label='Save changes'):
        """Show the save bar and the pop-ups.

        ``save`` takes the values and returns them as stored, or None when it asks for confirmation first. ``compare`` returns
        the changes made here and the ones that follow from them. ``typed`` keeps Save available while a text box has focus,
        because its text only arrives with the click.
        """
        self.title, self.effect, self.note, self.actions = title, effect, note, actions
        self.compare = compare or (lambda before, after: (self.rows(before, after), []))
        rows, _ = self.compare(self.saved, self.values)
        self.state.update(values=deepcopy(self.values), changed=bool(rows), widgets=_widgets(self.prefix))
        st.session_state[ACTIVE] = {'key': self.key, 'title': title, 'rows': rows}
        if self.marked:
            selectors = ','.join(f'.st-key-{_css(key)} :is([data-testid="stNumberInput"],[data-testid="stTextInput"],'
                                 '[data-testid="stSelectbox"]) div:has(> input)' for key in self.marked)
            st.html(f'<style>{selectors}{{background:color-mix(in srgb,var(--st-orange-color) 12%,var(--st-background-color))}}</style>')
        _unload_warning(bool(rows))
        with st.bottom.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
            st.caption(f':red[{problem}]' if problem else
                       f':orange[**{plural(len(rows), "unsaved change")}.**]' + (f' {unsaved}' if unsaved else '') if rows else status,
                       width='stretch')
            with st.container(horizontal=True, horizontal_alignment='right', vertical_alignment='center', gap='xsmall', width='content'):
                if extra:
                    extra()
                if defaults is not None:
                    st.button('Restore defaults', icon=':material/restart_alt:', key=self.key + ':defaults', on_click=self.restart,
                              args=(defaults,), disabled=locked or self.values == defaults, help=defaults_help)
                if rows or problem:
                    st.button('Discard changes', key=self.key + ':discard', on_click=_forget, args=(self.key,), disabled=locked)
                clicked = st.button(save_label, type='primary', icon=':material/save:', key=self.key + ':save',
                                    disabled=locked or not typed and (bool(problem) or not rows))
        if clicked:
            self._save(rows, save)
        self._windows(bool(rows))

    def _save(self, rows, save):
        if not rows:
            st.toast('There are no changes to save.')
            return
        if self.stale:
            theirs = sum(self.compare(self.saved, self.latest), [])
            merged = merge(self.saved, self.values, self.latest)
            self.state['saved'] = deepcopy(self.latest)
            self.restart(merged)
            st.session_state[NOTICE] = {'kind': 'conflict', 'title': self.title, 'rows': theirs}
            st.rerun()
        try:
            stored = save(deepcopy(self.values))
        except ValueError as exc:
            st.error(str(exc))
            return
        if stored is not None:
            self.complete(stored)
            st.rerun()

    def complete(self, stored):
        """Record a save and list its changes once the page is shown again."""
        rows, also = self.compare(self.saved, stored)
        st.session_state[NOTICE] = {'kind': 'saved', 'title': self.title, 'rows': rows, 'also': also, 'effect': self.effect,
                                    'note': self.note(self.saved, stored) if self.note else '', 'actions': self.actions}
        _forget(self.key)

    @staticmethod
    def _windows(changed):
        if LEAVING in st.session_state:
            if changed:
                _leave_window()
            else:
                st.session_state[NEXT] = st.session_state.pop(LEAVING)
                st.rerun()
        elif NOTICE in st.session_state and not is_open():
            _notice_window(st.session_state[NOTICE])


def _css(key):
    return re.sub(r'[^a-zA-Z0-9_-]', '-', key)


def _unload_warning(changed):
    # Browsers show their own message when a tab is closed or reloaded, and accept no custom window there.
    st.components.v2.component('prism_settings_unload', js=UNLOAD_JS)(key='prism:settings_unload', height=0,
                                                                      data={'changed': changed})


# Leaving a page

def begin():
    """Start a full run: finish a confirmed move before any widget exists, and wait for the page to register itself."""
    if action := st.session_state.pop(NEXT, None):
        st.session_state.pop(ACTIVE, None)
        action()
        st.rerun()
    st.session_state.pop(ACTIVE, None)


def _blocked():
    active = st.session_state.get(ACTIVE)
    if active and _edited(active['key']):
        return True
    st.session_state.pop(LEAVING, None)
    st.session_state.pop(NOTICE, None)
    return False


def leave(action, *args):
    """A button callback that runs ``action`` now, or after asking when there are unsaved changes."""
    if _blocked():
        st.session_state[LEAVING] = lambda: action(*args)
    else:
        action(*args)


def picked(key, action=None):
    """The same for a menu or tab. It goes back to its previous choice while asking."""
    chosen = st.session_state[key]

    def move():
        st.session_state[key] = chosen
        if action:
            action()

    if _blocked():
        st.session_state[key] = st.session_state[PICKED][key]
        st.session_state[LEAVING] = move
    elif action:
        action()


def remember(key):
    """Note a menu's choice, after showing it, so ``picked`` can return to it."""
    st.session_state.setdefault(PICKED, {})[key] = st.session_state[key]


def _leave_now():
    action = st.session_state.pop(LEAVING, None)
    if active := st.session_state.pop(ACTIVE, None):
        _forget(active['key'])
    if action:
        action()


def _stay():
    st.session_state.pop(LEAVING, None)


def _table(rows, *heads):
    st.table([dict(zip(heads, map(plain, row))) for row in rows], hide_index=True, width='stretch',
             height='content' if len(rows) <= 8 else 320)


@st.dialog('Leave without saving?', on_dismiss=_stay)
def _leave_window():
    active = st.session_state.get(ACTIVE) or {'title': 'this page', 'rows': []}
    one = len(active['rows']) == 1
    st.markdown(f'{plural(len(active["rows"]), "setting")} on **{plain(active["title"])}** {"has" if one else "have"} changed. '
                f'If you leave now, {"this change" if one else "these changes"} will be lost.')
    _table(active['rows'], 'Setting', 'Saved value', 'Your change')
    with st.container(horizontal=True, horizontal_alignment='right', gap='xsmall'):
        left = st.button('Leave without saving', key='prism:settings_leave', on_click=_leave_now)
        stayed = st.button('Stay on this page', type='primary', key='prism:settings_stay', on_click=_stay)
    if left or stayed:
        st.rerun()


def _close_notice():
    st.session_state.pop(NOTICE, None)


def _notice_window(notice):
    conflict = notice['kind'] == 'conflict'

    @st.dialog('Settings changed by someone else' if conflict else 'Settings saved', on_dismiss=_close_notice)
    def show():
        closed = False
        if conflict:
            st.markdown(f'Another administrator saved **{plain(notice["title"])}** while you were editing. Nothing of yours has been saved yet, '
                        'and your changes are still here.')
            _table(notice['rows'], 'Setting', 'Before', 'Their change')
            st.caption('Where you both changed a setting, yours is shown. Check the page, then save again.')
        else:
            st.markdown(f'{plural(len(notice["rows"]), "change")} saved on **{plain(notice["title"])}**. {notice["effect"]}')
            _table(notice['rows'], 'Setting', 'Before', 'Now')
            if notice['also']:
                st.markdown('**Also updated by these choices**')
                _table(notice['also'], 'Setting', 'Before', 'Now')
            if notice['note']:
                st.info(notice['note'])
        with st.container(horizontal=True, horizontal_alignment='right', gap='xsmall'):
            for label, action in notice.get('actions', ()):
                closed |= st.button(label, key='prism:settings_next_step:' + label, on_click=leave, args=(action,))
            closed |= st.button('Back to settings' if conflict else 'Done', type='primary', key='prism:settings_done',
                                on_click=_close_notice)
        if closed:
            st.rerun()

    show()


# Keeping unsaved changes when an idle online tab is disconnected

def unsaved(state):
    """The current page's unsaved values, without any API key typed into it."""
    active = state.get(ACTIVE)
    page = state.get(active['key']) if active else None
    if not page or not page.get('changed'):
        return {}
    values = deepcopy(page['values'])
    for name in page['secrets']:
        put(values, name, '')
    return {active['key']: {'round': 0, 'saved': page['saved'], 'values': values, 'changed': values != page['saved'],
                            'widgets': {}, 'initial': {}, 'secrets': page['secrets']}}
