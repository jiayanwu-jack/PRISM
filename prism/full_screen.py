"""Full-screen view for a table in a pop-up window, where Streamlit offers no full-screen icon."""
from contextlib import contextmanager

import streamlit as st

from prism.dialogs import rendering_epoch, while_open

# Escape normally closes the window, which would discard the import. In full screen it only leaves full screen.
ESCAPE_JS = """
export default function ({parentElement}) {
  const dialog = (parentElement.host || parentElement).closest('[role="dialog"]');
  if (!dialog) return;
  const leave = event => {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    event.stopImmediatePropagation();
    dialog.querySelector('.st-key-prism_full_screen_bar button')?.click();
  };
  window.addEventListener('keydown', leave, true);
  return () => window.removeEventListener('keydown', leave, true);
}
"""


def is_full(key):
    return st.session_state.get(key + ':full_screen', False)


def reset(key):
    """Start the next preview at its normal size."""
    st.session_state.pop(key + ':full_screen', None)


@contextmanager
def full_screen_table(key, summary):
    """Draw the summary and the Full screen button, then hold one table; yields the height for a Streamlit table.

    The window itself grows. style.css hides whatever the window shows above the summary, and keeps what follows the table.
    """
    full = is_full(key)
    toggle = st.session_state.update
    if rendering_epoch() is not None:
        toggle = while_open(toggle)
    with st.container(horizontal=True, vertical_alignment='center', key='prism_full_screen_bar'):
        st.caption(summary, width='stretch')
        st.button('Exit full screen' if full else 'Full screen', key=key + ':toggle_full_screen',
                  icon=':material/fullscreen_exit:' if full else ':material/fullscreen:',
                  on_click=toggle, args=({key + ':full_screen': not full},))
    with st.container(key='prism_full_screen_table' if full else 'prism_normal_size_table'):
        yield 'stretch' if full else 'auto'
    if full:
        st.components.v2.component('prism_full_screen_escape', js=ESCAPE_JS)(key='prism_full_screen_escape', height=0)
