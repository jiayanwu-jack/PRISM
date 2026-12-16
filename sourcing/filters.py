"""Shared search and facet controls for sourcing tables."""
from __future__ import annotations

import streamlit as st
from prism.table_controls import clear_filters_button, column_sort_menu, column_toolbar, search_input


def values(row, field):
    value = field(row) if callable(field) else row.get(field)
    items = value if isinstance(value, (list, tuple, set)) else [value]
    return {str(item).strip() for item in items if item is not None and str(item).strip()} or {'Not specified'}


def matching_rows(records, query, search_fields, selections):
    """Match all search words and facets; choices within one facet use OR."""
    words = query.casefold().split()
    return [row for row in records
            if all(word in ' '.join(' '.join(values(row, field)) for field in search_fields).casefold()
                   for word in words)
            and all(not chosen or values(row, field).intersection(chosen) for field, chosen in selections)]


def _facet_selection(records, field, name, key):
    options = sorted({value for row in records for value in values(row, field)}, key=str.casefold)
    # Rows can disappear after appending results or editing contacts.
    previous = st.session_state.get(key, [])
    available = [value for value in previous if value in options]
    if previous != available:
        st.session_state[key] = available
    return field, st.multiselect(name, options, key=key, placeholder='All', persist_state='session')


def filter_bar(records, *, scope, label, search_fields, facets, columns, query_key=None, trailing=None,
               inline_facets=(), table_toolbar=True, sort_key=None, results_toolbar=False, show_filter_summary=True,
               hidden_columns=()):
    """Keep controls scoped to their table and workspace, with stable choices."""
    key = f'filters:{scope}'
    query_key = query_key or key + ':query'
    fields = dict(facets)
    reset = {query_key: '', **{f'{key}:{name}': [] for name in fields}}
    extra_facets = [(name, field) for name, field in fields.items() if name not in inline_facets]
    selections = []
    shown = columns.items()

    def extra_filters(label):
        if extra_facets:
            with st.popover(label, icon=':material/filter_list:', key=key + ':menu'):
                for name, field in extra_facets:
                    selections.append(_facet_selection(records, field, name, f'{key}:{name}'))
                if results_toolbar:
                    clear_filters_button(key=key, reset=reset)

    with st.container(horizontal=True, vertical_alignment='center', gap='small'):
        query = search_input(f'Search {label}', key=query_key, placeholder=f'Search {label}…',
                             label_visibility='collapsed', persist_state='session')
        if not inline_facets:
            extra_filters('Filters')
            if results_toolbar:
                with st.container(width='content'):
                    shown = column_toolbar(columns.items(), key=key, hidden=hidden_columns, sort_key=sort_key)
            elif sort_key is not None:
                column_sort_menu(sort_key, shown)
        if trailing:
            trailing()
    if inline_facets:
        controls = st.columns(len(inline_facets), gap='small', vertical_alignment='bottom')
        for control, name in zip(controls, inline_facets):
            with control:
                selections.append(_facet_selection(records, fields[name], name, f'{key}:{name}'))
        if extra_facets or table_toolbar:
            with st.container(horizontal=True, horizontal_alignment='right', vertical_alignment='center', gap='small'):
                extra_filters('More filters')
                if table_toolbar:
                    with st.container(width='content'):
                        shown = column_toolbar(columns.items(), key=key, hidden=hidden_columns, sort_key=sort_key)
                elif sort_key is not None:
                    column_sort_menu(sort_key, shown)
                if table_toolbar:
                    clear_filters_button(key=key, reset=reset)
    elif table_toolbar and not results_toolbar:
        shown = column_toolbar(columns.items(), key=key, reset=reset, hidden=hidden_columns)
    visible = matching_rows(records, query, search_fields, selections)
    count = sum(bool(chosen) for _, chosen in selections)
    if show_filter_summary and (query.strip() or count):
        st.caption(f'{len(visible):,} of {len(records):,} {label} · {count + bool(query.strip())} active filter(s)')
    return visible, dict(shown)
