"""Change tabs cleanly: the previous page leaves whole, instead of being overwritten piece by piece.

Streamlit matches a new page to the old one by position, so for a moment the old page's widgets stay on screen under the
new heading. Each area here has two slots. A new page always takes the empty one, and the other is cleared before any of
the new page's content is sent. Reruns of the same page keep their slot, so inputs and tables stay as they are.
"""
import streamlit as st

PAGE = 'prism_page'

# Shows the chosen tab as selected at once, and fades the page being left, while the server prepares the new one.
JS = r'''
const root = document.documentElement;
const app = () => document.querySelector('[data-testid="stApp"]');
const MARKS = ['data-prism-chosen', 'data-prism-left', 'data-prism-leaving'];
function finish() {
  clearTimeout(window.__prismSwitch.timer);
  root.removeAttribute('data-prism-switching');
  for (const mark of MARKS) for (const node of document.querySelectorAll(`[${mark}]`)) node.removeAttribute(mark);
}
function follow() {
  clearTimeout(window.__prismSwitch.timer);
  window.__prismSwitch.timer = setTimeout(finish, 15000);  // In case the connection drops.
}
function chosen(event) {
  const button = event.target instanceof Element && event.target.closest('.st-key-sidebar_navigation button');
  if (!button || button.disabled || button.getAttribute('kind') === 'primary') return;
  finish();
  button.setAttribute('data-prism-chosen', '');
  for (const old of document.querySelectorAll('.st-key-sidebar_navigation button[kind="primary"]')) old.setAttribute('data-prism-left', '');
  document.querySelector('[class*="st-key-prism_page_"]')?.setAttribute('data-prism-leaving', '');
  follow();
}
export default function ({data}) {
  const state = window.__prismSwitch ??= {};
  if (!state.watching && app()) {
    state.watching = true;
    document.addEventListener('click', chosen, true);
    new MutationObserver(() => { if (app()?.dataset.testScriptState === 'notRunning') finish(); })
      .observe(app(), {attributes: true, attributeFilter: ['data-test-script-state']});
  }
  if (state.page === data.page) return;
  const first = state.page === undefined;
  state.page = data.page;
  if (first) return;
  document.querySelector('[data-testid="stMain"]')?.scrollTo({top: 0, behavior: 'instant'});
  if (app()?.dataset.testScriptState === 'notRunning') return;
  root.setAttribute('data-prism-switching', '');  // Keeps the bottom bar empty until its buttons belong to the new page.
  follow();
}
'''


def _slot(name, identity):
    """0 or 1, changing only when ``identity`` does."""
    previous = st.session_state.get('prism:slot:' + name)
    slot = 0 if previous is None else previous[1] if previous[0] == identity else 1 - previous[1]
    st.session_state['prism:slot:' + name] = (identity, slot)
    return slot


def area(name, identity):
    """A container for one of several pages shown in the same place. ``identity`` says which page it is."""
    slot = _slot(name, identity)
    if slot:
        st.empty()
    container = st.container(key=f'{name}_{slot}')
    if not slot:
        st.empty()
    return container


def page(identity):
    """The area for a whole PRISM page."""
    container = area(PAGE, identity)
    st.components.v2.component('prism_page_switch', js=JS)(
        key='prism:page_switch', height=0, data={'page': ' / '.join(map(str, identity))})
    return container
