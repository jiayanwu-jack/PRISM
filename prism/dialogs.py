"""One lifecycle for modal windows, including late cached-fragment events."""
from contextvars import ContextVar
from functools import wraps

import streamlit as st
from streamlit import fragment
from streamlit.delta_generator_singletons import context_dg_stack
from streamlit.elements.lib.dialog import Dialog

_rendering_epoch = ContextVar('prism_dialog_rendering_epoch', default=None)
_close_current = ContextVar('prism_dialog_close_current', default=None)
REQUEST_KEYS = ('open_results', 'open_pending_approval', 'open_usage_notification', 'open_unlimited_usage', 'open_deleted',
    'open_search_setup', 'open_add_source', 'open_discovery', 'open_search_log', 'open_edit_candidate', 'open_source_remark',
    'open_candidate_import', 'open_outreach_confirmation', 'open_template_import',
    'outlook_dialog_request', 'founder_prepare_status_notice', 'judge_prepare_status_notice',
    'founder_template_reset_request', 'judge_template_reset_request', 'prism:test_action', 'prism:reply_dialog')


def epoch():
    return st.session_state.get('dialog_epoch', 0)


def opened():
    st.session_state['dialog_epoch'] = epoch() + 1


def closed():
    opened()
    st.session_state['search_action_revision'] = st.session_state.get('search_action_revision', 0) + 1


def rendering_epoch():
    return _rendering_epoch.get()


def is_open():
    return any(st.session_state.get(key) for key in REQUEST_KEYS)


def clear_requests():
    removed = [st.session_state.pop(key, None) for key in REQUEST_KEYS]
    if any(value is not None for value in removed):
        closed()


def close():
    """Close the current modal from its own fragment, without refreshing the page."""
    _close_current.get()()


def while_open(action):
    """Ignore delayed widget callbacks from a dialog that has already closed."""
    window_epoch = rendering_epoch()

    @wraps(action)
    def guarded(*args, **kwargs):
        if window_epoch == epoch():
            return action(*args, **kwargs)

    return guarded


def managed_dialog(title, *, on_dismiss=None, **options):
    """Retired dialog bodies cannot run again after a table/widget event.

    Streamlit retains a dialog's fragment callable until a full app rerun.
    Check its lifetime before rendering or executing any action, and reject
    late dismissal events rather than letting them close a newer window.
    """
    def decorate(function):
        @wraps(function)
        def show(*args, **kwargs):
            window_epoch = epoch()
            table_generation = st.session_state.get('table_generation', 0)
            refresh_needed = False
            dialog = None

            def dismiss():
                nonlocal refresh_needed
                if window_epoch != epoch():
                    return
                refresh_needed = st.session_state.get('table_generation', 0) != table_generation
                if on_dismiss is not None:
                    on_dismiss()
                if window_epoch == epoch():
                    closed()
                if dialog is not None and not refresh_needed:
                    # Native dismissal hides the window in the browser. Also
                    # retire its open block so a later fragment update cannot restore it.
                    dialog.close()

            def close_block():
                if window_epoch != epoch():
                    return
                dismiss()
                if refresh_needed or dialog is None:
                    st.rerun()

            @wraps(function)
            def guarded():
                nonlocal dialog
                if window_epoch != epoch():
                    return
                # Streamlit exposes no public programmatic close. Capture the
                # native block before the dialog fragment copies it on reruns.
                if dialog is None:
                    dialog = next((dg for dg in reversed(context_dg_stack.get()) if isinstance(dg, Dialog)), None)
                token = _rendering_epoch.set(window_epoch)
                close_token = _close_current.set(close_block)
                try:
                    return function(*args, **kwargs)
                finally:
                    _close_current.reset(close_token)
                    _rendering_epoch.reset(token)

            @fragment
            def mount():
                # Native dismissal is a widget event owned by this fragment.
                if refresh_needed:
                    st.rerun()
                if window_epoch == epoch():
                    st.dialog(title, on_dismiss=dismiss, **options)(guarded)()

            mount()
        return show
    return decorate
