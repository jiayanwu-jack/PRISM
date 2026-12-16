"""Shared column visibility, filter reset and frozen-name styling."""

import streamlit as st
from sourcing.readiness import timestamp


def search_input(label, *, key, placeholder, label_visibility='visible', persist_state=None):
    # The native clear button commits an empty query immediately outside a form.
    with st.container(key='prism_search_field_' + key, gap=None):
        query = st.text_input(label, type='search', key=key, placeholder=placeholder,
                              label_visibility=label_visibility, persist_state=persist_state)
        st.button('Search', key=key + ':submit', type='tertiary', icon=':material/arrow_forward:')
    return query


def date_added_order(row, added_at):
    added = timestamp(added_at)
    return (-added.timestamp() if added else float('inf'),
            (row.get('name') or row.get('organization') or '').casefold(), row['id'])


def table_component_key(key):
    revision = st.session_state.get(key + ':sort_revision', 0)
    return f'{key}:sort:{revision}' if revision else key


def table_view_state(key):
    saved = st.session_state.get(key + ':view', {})
    current = st.session_state.get(table_component_key(key), {})
    return {**saved, **{field: value for field, value in current.items() if value is not None}}


def column_sort_menu(key, headings):
    labels = {'': 'Most recently added', **{field: title for title, field in headings}}
    view_key = key + ':view'
    component_key = table_component_key(key)
    current = table_view_state(key).get('sort') or {}
    field = current.get('key') or ''
    if field not in labels:
        field = ''
    descending = bool(field and current.get('desc'))

    # A header click changes the active order, so reopen with that order selected.
    form_key = f'{component_key}:sort_form:{field}:{descending}'
    column_key = form_key + ':column'
    order_key = form_key + ':order'

    def apply_sort():
        chosen = st.session_state[column_key]
        sort = {'key': chosen, 'desc': st.session_state[order_key] == 'Descending'} if chosen else {}
        latest_view = st.session_state.get(view_key, {})
        st.session_state[view_key] = {
            **latest_view, 'sort': sort, 'viewport': {**(latest_view.get('viewport') or {}), 'top': 0},
        }
        revision_key = key + ':sort_revision'
        st.session_state[revision_key] = st.session_state.get(revision_key, 0) + 1

    active_label = labels[field] if field else 'most recently added'
    with st.popover(f'Sort by: {active_label}', icon=':material/sort:', key=component_key + ':sort_menu'):
        with st.form(form_key, border=False):
            st.selectbox('Sort column', list(labels), index=list(labels).index(field),
                         format_func=labels.__getitem__, key=column_key)
            st.segmented_control('Column order', ['Ascending', 'Descending'], required=True,
                                 default='Descending' if descending else 'Ascending', key=order_key)
            st.form_submit_button('Apply sort', on_click=apply_sort)


def clear_filters_button(*, key, reset):
    st.button('Clear all filters', icon=':material/filter_alt_off:', key=key + ':clear',
              on_click=st.session_state.update, args=(reset,))


def column_toolbar(headings, *, key, reset=None, hidden=(), sort_key=None,
                   label='Show/hide columns', on_visibility_change=None):
    """Keep visibility independent from the table's search and filters. Sorting sits to its left."""
    visible = []
    with st.container(horizontal=True, horizontal_alignment='right', vertical_alignment='center', gap='small'):
        # The sort menu lists only visible columns, so it is filled after they are chosen.
        sort_slot = st.container(width='content') if sort_key is not None else None
        with st.popover(label, icon=':material/view_column:', key=key + ':columns'):
            options = [(title, field, key + ':column:' + field) for title, field in headings]
            count = sum(bool(st.session_state.get(widget, field not in hidden)) for _, field, widget in options)
            for title, field, widget in options:
                shown = st.session_state.get(widget, field not in hidden)
                if st.checkbox(title, value=field not in hidden, key=widget, persist_state='session',
                               disabled=shown and count == 1, on_change=on_visibility_change):
                    visible.append((title, field))
        if sort_slot is not None:
            with sort_slot:
                column_sort_menu(sort_key, visible)
        if reset is not None:
            clear_filters_button(key=key, reset=reset)
    return visible


FROZEN_NAME_CSS = r'''
    .contact-grid { --selection-width: 0px; }
    .contact-grid.selectable { --selection-width: 44px; }
    th.select, td.select { box-sizing: border-box; width: 44px; min-width: 44px; max-width: 44px; padding-inline: 0; }
    th.select, td.select, th.name, td.name { position: sticky; }
    th.select, td.select { left: 0; }
    th.name, td.name { left: var(--selection-width); }
    th.select, th.name { z-index: 3; }
    td.select, td.name { z-index: 2; background: var(--st-background-color); }
    tbody tr:hover :is(td.select, td.name) { background: var(--st-secondary-background-color); }
    tbody tr.highlighted :is(td.select, td.name) {
        background: color-mix(in srgb, var(--st-primary-color) 12%, var(--st-background-color));
    }
    tbody tr.selected :is(td.select, td.name) {
        background: color-mix(in srgb, var(--st-primary-color) 9%, var(--st-background-color));
    }
'''

OUTREACH_STATUS_CSS = '''
    td[data-outreach-status="Accepted"] {
        color: #087d36;
        color: light-dark(#087d36, #62ff8a);
    }
    td[data-outreach-status="Declined"] {
        color: var(--st-red-text-color, var(--st-red-color, light-dark(#b91c1c, #fca5a5)));
    }
'''


# Shared look for the record grids (Candidates pool, Outreach contacts, Track
# replies). Appended after each grid's own CSS so these rules take precedence.
GRID_THEME_CSS = r'''
    .contact-grid { border-color: var(--st-border-color); border-radius: 12px; box-shadow: 0 1px 2px rgba(15, 30, 58, .05); }
    thead th { padding: 10px 12px; font-size: .78rem; font-weight: 600;
        color: color-mix(in srgb, var(--st-text-color) 68%, var(--st-background-color)); }
    thead th.sortable:hover { color: var(--st-primary-color); }
    tbody td { padding: 11px 12px; border-bottom-color: var(--st-border-color); }
    tbody tr:hover { background: color-mix(in srgb, var(--st-primary-color) 4%, var(--st-background-color)); }
    tbody tr:hover :is(td.select, td.name) { background: color-mix(in srgb, var(--st-primary-color) 4%, var(--st-background-color)); }
    .prism-chip, .verification-status, .source-badge, .reply-reason {
        display: inline-flex; align-items: center; padding: 3px 8px; border-radius: 999px;
        font-size: .75rem; font-weight: 600; line-height: 1.3; white-space: nowrap;
        color: color-mix(in srgb, var(--st-text-color) 80%, var(--st-background-color));
        background: color-mix(in srgb, var(--st-text-color) 7%, var(--st-background-color));
    }
    :is(.prism-chip.green, .verification-status.verified, .source-badge.provider) {
        color: var(--st-green-text-color, var(--st-green-color));
        background: color-mix(in srgb, var(--st-green-color) 15%, var(--st-background-color));
    }
    :is(.prism-chip.blue, .source-badge.published) {
        color: var(--st-blue-text-color, var(--st-blue-color));
        background: color-mix(in srgb, var(--st-blue-color) 14%, var(--st-background-color));
    }
    :is(.prism-chip.amber, .verification-status.domain-valid, .source-badge.inferred, .reply-reason) {
        color: var(--st-orange-text-color, var(--st-orange-color));
        background: color-mix(in srgb, var(--st-orange-color) 16%, var(--st-background-color));
    }
    :is(.prism-chip.red, .verification-status.failed, .reply-reason.failed) {
        color: var(--st-red-text-color, var(--st-red-color));
        background: color-mix(in srgb, var(--st-red-color) 13%, var(--st-background-color));
    }
    .email-stack { display: flex; flex-direction: column; align-items: flex-start; gap: 4px; }
    td.email { min-width: 200px; }
    .email-stack > span:first-child { white-space: nowrap; }
'''

# Shared cell helpers, inserted into each grid's render function.
GRID_CHIP_JS = r'''
      const CHIP_TONES = {
        'Outreach ready': 'green', 'Ready': 'green', 'Eligible': 'green', 'Accepted': 'green', 'Approved': 'green',
        'Provider': 'green', 'Provider verified': 'green', 'SMTP verified': 'green',
        'Invited': 'blue', 'Published': 'blue', 'IJP roster': 'blue',
        'Needs review': 'amber', 'Needs follow-up': 'amber', 'Inferred': 'amber', 'Domain valid': 'amber', 'Inconclusive': 'amber',
        'Held': 'red', 'Not eligible': 'red', 'Declined': 'red', 'Outreach blocked': 'red', 'No mail service': 'red',
        'Verification failed': 'red', 'Delivery failed': 'red',
      };
      const CHIP_FIELDS = new Set(['readiness', 'eligibility_label', 'eligibility', 'status', 'contact_status']);
      function prismChip(text) {
        const span = document.createElement('span');
        span.className = 'prism-chip ' + (CHIP_TONES[text] || 'neutral');
        span.textContent = text;
        return span;
      }
      function fillChip(td, text) {
        td.textContent = '';
        if (text) td.appendChild(prismChip(String(text)));
        return td;
      }
      // The email source is shown as a badge under the address when the
      // table has no separate source/reliability column.
      function fillEmail(td, row) {
        if (!row.email || !row.reliability_source) return td;
        td.textContent = '';
        const stack = document.createElement('div');
        stack.className = 'email-stack';
        const address = document.createElement('span');
        address.textContent = row.email;
        const badge = prismChip(row.reliability_source);
        badge.classList.add('email-source');
        badge.title = row._tooltips?.reliability_source || '';
        stack.append(address, badge);
        td.appendChild(stack);
        return td;
      }
'''


# Shared by the record grids. Laying out over a thousand rows at once holds up the whole page, so a long table draws the
# rows in view first and adds the others once the page is on screen. Until they are all there, a hidden last row holds
# the widest values of every column, so the columns already have their final widths.
GRID_STAGES_JS = r'''
      const FIRST_ROWS = 60, STAGE_ROWS = 200, WIDEST = 3;
      const whenIdle = window.requestIdleCallback
        ? work => window.requestIdleCallback(work, {timeout: 400}) : work => setTimeout(work, 30);
      // One comparison rule for the whole sort. Creating it again for every pair is slow.
      function textOrder(numeric) {
        const collator = new Intl.Collator(undefined, {sensitivity: 'base', numeric});
        return (a, b) => collator.compare(String(a ?? ''), String(b ?? ''));
      }
      function widestRows(rows, headings, addCell) {
        // A second tbody, so these cells get the same padding and text size as the real ones.
        const sizes = document.createElement('tbody');
        sizes.className = 'widest';
        sizes.setAttribute('aria-hidden', 'true');
        const widest = headings.map(([, field]) => {
          const lines = [], words = [];
          const keep = (list, size, row) => {
            if (list.length === WIDEST && list[WIDEST - 1].size >= size) return;
            list.push({size, row});
            list.sort((a, b) => b.size - a.size);
            list.length = Math.min(list.length, WIDEST);
          };
          for (const row of rows) {
            const text = String(row._display?.[field] ?? (field === 'last_contacted_sort' ? row.last_contacted_at : row[field]) ?? '');
            keep(lines, text.length, row);
            keep(words, Math.max(...text.split(/[\s-]+/).map(word => word.length)), row);
          }
          return [...new Set([...lines, ...words].map(item => item.row))];
        });
        for (let index = 0; index < Math.max(...widest.map(list => list.length)); index++) {
          const tr = document.createElement('tr');
          tr.style.visibility = 'collapse';
          if (shell.classList.contains('selectable')) {
            const td = document.createElement('td');
            td.className = 'select';
            tr.appendChild(td);
          }
          widest.forEach((list, column) => {
            if (list[index]) addCell(tr, list[index], ...headings[column]);
            else tr.appendChild(document.createElement('td'));
          });
          sizes.appendChild(tr);
        }
        return sizes;
      }
      // Returns a function that carries on adding rows, for a table that was taken off the page and put back.
      function drawInStages({rows, headings, table, tbody, viewport, addRow, addCell}) {
        let drawn = 0, waiting = false, sizes;
        const draw = count => {
          const added = document.createDocumentFragment();
          for (const end = Math.min(rows.length, drawn + count); drawn < end; drawn++) added.appendChild(addRow(rows[drawn]));
          tbody.appendChild(added);
          if (drawn === rows.length) sizes?.remove();
        };
        const carryOn = () => {
          if (waiting || drawn === rows.length) return;
          waiting = true;
          whenIdle(() => {
            waiting = false;
            if (!shell.isConnected) return;
            draw(STAGE_ROWS);
            carryOn();
          });
        };
        table.appendChild(tbody);
        if (rows.length > FIRST_ROWS + STAGE_ROWS) {
          sizes = widestRows(rows, headings, addCell);
          table.appendChild(sizes);
        }
        shell.appendChild(table);
        root.appendChild(shell);
        draw(sizes ? FIRST_ROWS : rows.length);
        const top = Number.isFinite(viewport.top) ? Math.max(0, viewport.top) : 0;
        // Returning to a place further down needs the rows above it.
        while (top && drawn < rows.length && shell.scrollHeight < top + 2 * shell.clientHeight + 1) {
          const height = tbody.offsetHeight / drawn;
          draw(height ? Math.ceil((top + 2 * shell.clientHeight + 1 - shell.scrollHeight) / height) + 10 : rows.length);
        }
        if (top) shell.scrollTop = top;
        if (viewport.left > 0) shell.scrollLeft = viewport.left;
        carryOn();
        return carryOn;
      }
'''
