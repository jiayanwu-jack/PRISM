"""Shared column preferences and table footer for Activity settings."""
import streamlit as st

from prism.access import actor
from prism.table_controls import clear_filters_button, column_toolbar


PAGE_SIZE = 50


def display_controls(store, headings, *, key, preference, reset):
    account = actor()
    preference = preference + ':' + account
    hidden = set(store.pref(preference, []))
    columns_key = key + ':visibility'

    def save_visibility():
        if actor() == account:
            excluded = [field for field in headings.values()
                        if not st.session_state.get(columns_key + ':column:' + field, field not in hidden)]
            store.save_pref(preference, excluded)

    with st.container(width='content'):
        columns = column_toolbar(headings.items(), key=columns_key, hidden=hidden, on_visibility_change=save_visibility)
    clear_filters_button(key=key, reset=reset)
    return columns


def table_footer(*, key, offset, shown, total, download, noun='entries', summary=''):
    with st.bottom.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
        count = f'{offset + 1:,}–{offset + shown:,} of {total:,} {noun}' if total else f'0 {noun}'
        st.caption(count + (' · ' + summary if summary else ''))
        with st.container(horizontal=True, gap='small', width='content'):
            for label, position, disabled in (('Previous', max(0, offset - PAGE_SIZE), not offset),
                                              ('Next', offset + PAGE_SIZE, offset + shown >= total)):
                st.button(label, key=key + ':' + label, disabled=disabled, on_click=st.session_state.update,
                          args=({key + ':offset': position, key + ':selected': ''},))
            download()
