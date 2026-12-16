"""Outreach-style CCv2 grid, adapted from outreach/contact_table.py.

The same table renderer supports sourcing columns without importing Outreach's
application configuration. Data is inserted as text; only HTTP(S) links open.
"""
from __future__ import annotations

import streamlit as st
from streamlit.errors import StreamlitAPIException
from prism.dialogs import epoch as dialog_epoch, is_open, rendering_epoch
from prism.table_controls import (FROZEN_NAME_CSS, GRID_CHIP_JS, GRID_STAGES_JS, GRID_THEME_CSS, OUTREACH_STATUS_CSS,
                                  table_component_key, table_view_state)
from outreach.links import candidate_profile_url, safe_web_url
from outreach.reliability import IJP_ROSTER_LABEL, IJP_ROSTER_ORIGIN, MANUAL_INPUT_LABEL, MANUAL_INPUT_ORIGIN, email_value_tooltips
from .domain import web_url
from .eligibility import founder_eligibility_tooltip, judge_experience_tooltip, founder_graduation_label
from .sectors import tooltip as sector_tooltip
from .outreach_sync import decode_metadata


def email_reliability(record):
    # Reliability describes an address's provenance and verification. A
    # provider research tag without an address must not look like an email
    # result in the Candidates pool.
    if not str(record.get('email') or '').strip():
        return '', ''
    original = record.get('outreach_original') or {}
    changed = bool(original) and record.get('email', '').casefold() != original.get('email', '').casefold()
    if original and not changed:
        # Current sourcing evidence for this exact address wins over the saved
        # import snapshot. Otherwise new verification could look unchanged.
        evidence = {**original, **decode_metadata(original.get('preparation_metadata')),
                    **{k: v for k, v in original.items() if v is not None and v != ''},
                    **decode_metadata(original.get('source_metadata')),
                    **{k: v for k, v in record.items() if v is not None and v != ''}}
    elif changed and record.get('email_origin', 'manual') == 'manual':
        evidence = {**record, 'email_origin': 'manual', 'origin': '', 'provider': '', 'email_type': '',
                    'inference_pattern': '', 'source_url': '', 'contact_source_url': '', 'email_source_url': '',
                    'verification': ''}
    else:
        evidence = record
    origin = str(evidence.get('email_origin') or evidence.get('origin') or '').strip().casefold()
    provider = str(evidence.get('provider') or '').strip().casefold()
    kind = str(evidence.get('email_type') or '').casefold()
    source_url = str(evidence.get('contact_source_url') or evidence.get('email_source_url') or evidence.get('source_url') or '').casefold()
    inferred = (origin in {'inferred', 'email_permutation', 'free_pattern_inference', 'pattern_inference'}
                or 'permutat' in provider or kind in {'founder_inferred', 'founder_permutated'} or bool(evidence.get('inference_pattern')))
    supplied = (origin in {'provider_email_finder', 'provider_domain_search', 'hunter', 'hunter_finder', 'apollo', 'apollo_people'}
                or provider in {'hunter', 'hunter_finder', 'apollo', 'apollo_people'} or source_url.startswith(('hunter://', 'apollo://')))
    published = (origin in {'page', 'page_extract', 'website', 'published', 'search', 'search_snippet', 'search_result_page', 'sgdi'}
                 or source_url.startswith(('http://', 'https://')))
    source = 'Inferred' if inferred else 'Provider' if supplied else 'Published' if published else 'Source unrecorded'
    if origin == IJP_ROSTER_ORIGIN:
        source = IJP_ROSTER_LABEL
    elif origin == MANUAL_INPUT_ORIGIN:
        source = MANUAL_INPUT_LABEL
    verification = str(record.get('verification_status') if 'verification_status' in record else
                       evidence.get('verification') or evidence.get('verification_status') or 'not_checked').strip().casefold()
    labels = {'valid': 'Provider verified', 'provider_verified': 'Provider verified', 'smtp_verified': 'SMTP verified',
              'accept_all': 'Domain valid', 'mx_valid': 'Domain valid', 'mx_valid_unverified': 'Domain valid',
              'unknown': 'Inconclusive', 'unverified': 'Not checked', 'not_checked': 'Not checked',
              'no_mail_service': 'No mail service', 'verification_failed': 'Verification failed', 'recent_correspondence': 'Recent correspondence'}
    return source, labels.get(verification, verification.replace('_', ' ').capitalize())


def table_rows(records, columns, *, seed_sources=False):
    """Only transmit displayed fields, stable IDs and safe public links."""
    rows = []
    for record in records:
        if 'sector' in columns.values():
            from .sectors import normalise
            record = normalise(record)
        row = {'id': record['id'], 'name': record.get('name', ''), '_links': {}}
        for field in columns.values():
            value = founder_graduation_label(record) if field == 'graduation_label' else record.get(field, '')
            if field in {'verification_status', 'qualification', 'email_origin'}:
                value = str(value or '').replace('_', ' ').capitalize()
            if field == 'discovery_channel':
                value = {'web': 'Web search', 'openalex': 'OpenAlex', 'speakers': 'Conference speakers',
                         'roster': 'Selected sources', '': 'Selected sources'}.get(str(value or ''), value)
            if isinstance(value, (list, tuple)):
                value = '; '.join(str(v) for v in value)
            row[field] = '' if value is None or (field != 'remark' and str(value).strip().casefold() == 'not recorded') else value
            if field == 'eligibility_label' and row[field] == 'Needs review':
                row[field] = ''
        if seed_sources:
            row['organization_url'] = ''
            row['name_url'] = safe_web_url(record.get('url'), allow_bare_domain=True)
        else:
            row['organization_url'] = web_url(record.get('organization_url'))
            row['name_url'] = candidate_profile_url(record.get('linkedin_url'), record.get('founder_source_url'),
                row['organization_url'], candidate_name=record.get('name'),
                alternative_urls=(record.get('profile_url'), record.get('personal_url'), record.get('orcid'),
                                  record.get('source_url'), record.get('url')))
        row['_tooltips'] = {'eligibility_label': founder_eligibility_tooltip(record), 'sector': sector_tooltip(record)}
        if seed_sources and row.get('last_searched_date') and (progress := record.get('last_searched_tooltip')):
            row['_tooltips']['last_searched_date'] = progress
        if 'total_experience_label' in columns.values():
            experience_tip = judge_experience_tooltip(record)
            row['_tooltips'].update({key: experience_tip
                                     for key in ('experience_label', 'total_experience_label')})
        if not row['name'] and record.get('founder_discovery_status'):
            row['name'] = 'Founder not identified'
            row['selection_label'] = record.get('organization', '') + ' — founder not identified'
            row['name_url'] = ''
        if 'url' in columns.values():
            row['_links']['url'] = web_url(record.get('url'))
            row['url'] = 'Open source' if row['_links']['url'] else ''
            urls = list(dict.fromkeys(web_url(p.get('source_url')) for p in record.get('corroborating_sources') or []))
            if urls := [url for url in urls if url]:
                row['_multi_links'] = {'url': urls}
                row['url'] = f'{len(urls)} source(s)'
        if 'source_name' in columns.values():
            row['_links']['source_name'] = web_url(record.get('source_url'))
        if 'discovery_source_label' in columns.values():
            row['_links']['discovery_source_label'] = web_url(record.get('discovery_source_url'))
        row['reliability_source'], row['reliability_verification'] = email_reliability(record)
        row['reliability'] = row['reliability_source'] + ' · ' + row['reliability_verification']
        row['_tooltips'].update(email_value_tooltips(row['reliability_source'], row['reliability_verification'],
            record.get('verification_status', '')))
        rows.append(row)
    return rows


def readonly_table(records, columns, *, key, label, on_row_open=None, column_width=135):
    """A read-only grid; ``on_row_open`` receives the clicked record's position in ``records``.

    A record's ``_display`` gives the text shown for a field that should still sort by its own value;
    ``_highlighted`` shades its row.
    """
    if not records:
        return
    rows = [{**r, 'id': str(index)} for index, r in enumerate(records)]
    shown = table_rows(rows, columns)
    for row, record in zip(shown, records):
        row['_display'] = record.get('_display', {})
        row['_highlighted'] = bool(record.get('_highlighted'))
    render_table(shown, list(columns.items()), key=key, selectable=False, label=label,
                 on_row_open=on_row_open and (lambda identifier: on_row_open(int(identifier))),
                 open_on_click=on_row_open is not None, column_width=column_width)


def render_table(rows, headings, *, key, selected=(), on_selection=None, selectable=True, label='Records',
                 selection_fragments=(), on_proposal=None, on_row_open=None, open_on_click=False, column_width=135):
    # Start the pinned column at its sticky position, even in tables ordered by date by default.
    headings = sorted(headings, key=lambda heading: heading[1] != 'name')
    # Register on mount, as Outreach does, so AppTest's recreated runtimes have
    # the component definition even when the module remains imported.
    component = st.components.v2.component('sourcing_record_grid', html=HTML, css=CSS, js=JS)
    saved_key = key + ':view'
    state = table_view_state(key)
    key = table_component_key(key)
    default_sort = {'key': 'source_rank', 'desc': False} if any(field == 'source_rank' for _, field in headings) else {}
    sort = state.get('sort') or default_sort
    if sort.get('key') not in {field for _, field in headings}:
        sort = {}
    viewport = state.get('viewport', {})
    visible = {row['id'] for row in rows}
    location = (st.session_state.get('screen'), st.session_state.get('workspace'))
    generation = st.session_state.get('table_generation', 0)
    owner_epoch = rendering_epoch()

    def guard_dialog():
        # The dialog body also checks its epoch before handling a widget event.
        return owner_epoch is None or owner_epoch == dialog_epoch()

    def current_view():
        # A grid can emit a last viewport event after navigation. Its named
        # action fragments belong to the old page and must not be replayed.
        return (location == (st.session_state.get('screen'), st.session_state.get('workspace')) and
                (not selection_fragments or generation == st.session_state.get('table_generation', 0)))

    def rerun_controls():
        if selection_fragments:
            try:
                st.rerun(list(selection_fragments))
            except StreamlitAPIException as exc:
                if not str(exc).startswith('No fragment found for target'):
                    raise
                st.rerun()

    def capture():
        if not guard_dialog() or not current_view():
            return
        value = st.session_state.get(key, {})
        if on_selection and value.get('selected_ids') is not None:
            on_selection([id for id in value['selected_ids'] if id in visible])
        rerun_controls()

    def capture_viewport():
        if not guard_dialog() or not current_view():
            return
        value = st.session_state.get(key, {})
        st.session_state[saved_key] = {'sort': value.get('sort') or sort,
                                      'viewport': value.get('viewport') or viewport}
        # Selection emits the viewport in the same event. Both callbacks must
        # target the same controls; a default callback would force an app rerun.
        rerun_controls()

    def capture_proposal():
        if not guard_dialog() or not current_view() or on_proposal is None:
            return
        action = st.session_state.get(key, {}).get('proposal_action') or {}
        allowed = {item['id'] for row in rows for items in row.get('_proposals', {}).values()
                   for item in items if item.get('controls')}
        token = action.get('token')
        if (action.get('id') not in allowed or action.get('decision') not in {'update', 'reject'}
                or not token or token == st.session_state.get(key + ':processed_proposal')):
            return
        st.session_state[key + ':processed_proposal'] = token
        on_proposal(action)

    result = component(key=key, data={'rows': rows, 'headings': headings, 'selected_ids': list(selected),
                                    'sort': sort, 'viewport': viewport, 'selectable': selectable, 'label': label,
                                    'review': on_proposal is not None, 'openable': on_row_open is not None,
                                    'open_on_click': open_on_click,
                                    'min_width': max(500, len(headings) * column_width + (44 if selectable else 0))},
                       on_selected_ids_change=capture, on_sort_change=guard_dialog, on_viewport_change=capture_viewport,
                       on_proposal_action_change=capture_proposal,
                       on_open_row_change=guard_dialog if on_row_open else None)
    st.session_state[saved_key] = {'sort': result.sort if result.sort is not None else sort,
                                  'viewport': result.viewport if result.viewport is not None else viewport}
    if on_row_open and current_view() and (open_on_click or not is_open()):
        identifier = result.open_row
        if isinstance(identifier, str) and identifier in visible and guard_dialog():
            on_row_open(identifier)
    return [id for id in (result.selected_ids if result.selected_ids is not None else selected) if id in visible]

HTML = r'''<div class="contact-table-root"></div>'''

CSS = r'''
    .contact-grid { max-height: var(--prism-table-max-height, 580px); overflow: auto; border: 1px solid var(--st-dataframe-border-color); border-radius: 10px; background: var(--st-background-color); }
    table { width: 100%; min-width: 1060px; border-collapse: separate; border-spacing: 0; font: inherit; color: var(--st-text-color); }
    thead th { position: sticky; top: 0; z-index: 1; padding: 11px 12px; background: var(--st-dataframe-header-background-color); border-bottom: 1px solid var(--st-border-color); text-align: left; font-size: .83rem; font-weight: 650; white-space: nowrap; }
    thead th.sortable { cursor: pointer; }
    thead th.sortable:hover { color: var(--st-primary-color); }
    tbody td { padding: 10px 12px; border-bottom: 1px solid var(--st-border-color-light); font-size: .86rem; vertical-align: middle; }
    .cell-tooltip {
      position: fixed; inset: auto; margin: 0; padding: 10px 12px;
      width: max-content; max-width: min(360px, calc(100vw - 16px)); box-sizing: border-box;
      border: 1px solid var(--st-border-color); border-radius: 8px;
      background: var(--st-secondary-background-color); color: var(--st-text-color);
      font: inherit; font-size: .82rem; line-height: 1.35; pointer-events: none;
    }
    .cell-tooltip div + div { margin-top: 5px; }
    .reply-match-actions button {
      font: inherit; color: inherit; background: var(--st-background-color);
      border: 1px solid var(--st-border-color); border-radius: 6px; padding: 5px 7px;
    }
    .reply-match-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    .reply-match-actions button { cursor: pointer; }
    .reply-match-actions button:disabled { cursor: default; opacity: .55; }
    td.reply-action { min-width: 150px; }
    td.attention_reason { min-width: 130px; }
    .reply-reason { display: inline-block; padding: 3px 7px; border-radius: 6px;
      color: var(--st-orange-text-color, var(--st-text-color));
      background: color-mix(in srgb, var(--st-orange-color) 14%, var(--st-background-color)); }
    .reply-reason.failed { color: var(--st-red-text-color, var(--st-text-color));
      background: color-mix(in srgb, var(--st-red-color) 14%, var(--st-background-color)); }
    tbody tr:last-child td { border-bottom: 0; }
    tbody tr:hover { background: var(--st-secondary-background-color); }
    tbody tr.selected { background: color-mix(in srgb, var(--st-primary-color) 9%, var(--st-background-color)); }
    tbody tr.highlighted { background: color-mix(in srgb, var(--st-primary-color) 12%, var(--st-background-color)); }
    tbody tr.highlighted.openable:hover { background: color-mix(in srgb, var(--st-primary-color) 18%, var(--st-background-color)); }
    tbody tr.openable { cursor: pointer; }
    td.name { min-width: 150px; font-weight: 600; }
    td.organization { min-width: 170px; }
    td.email { min-width: 175px; }
    td.remark { min-width: 140px; max-width: 260px; white-space: pre-wrap; overflow-wrap: anywhere; }
    td.reliability { min-width: 175px; }
    td.reliability_source { min-width: 130px; }
    td.reliability_verification { min-width: 160px; }
    .reliability-stack { display:flex; flex-direction:column; align-items:flex-start; gap:4px; }
    .source-badge { display:inline-flex; border-radius:999px; padding:3px 7px; font-size:11px; font-weight:650; white-space:nowrap; background:var(--st-secondary-background-color); }
    .source-badge.provider { color:var(--st-green-text-color, var(--st-green-color)); background:color-mix(in srgb, var(--st-green-color) 16%, var(--st-background-color)); }
    .source-badge.published { color:var(--st-blue-text-color, var(--st-blue-color)); background:color-mix(in srgb, var(--st-blue-color) 16%, var(--st-background-color)); }
    .source-badge.inferred { color:var(--st-orange-text-color, var(--st-orange-color)); background:color-mix(in srgb, var(--st-orange-color) 18%, var(--st-background-color)); }
    .verification-status { font-weight:650; white-space:nowrap; }
    .verification-status.verified { color:var(--st-green-text-color, #15803d); }
    .verification-status.domain-valid { color:var(--st-yellow-text-color, #a16207); }
    td.date { white-space: nowrap; }
    th.select, td.select { text-align: center; cursor: pointer; }
    input[type="checkbox"] { width: 15px; height: 15px; accent-color: var(--st-primary-color); cursor: pointer; }
    a { color: var(--st-link-color); text-decoration: underline; text-underline-offset: 2px; }
    a:hover { text-decoration-thickness: 2px; }
    .review td { vertical-align: top; }
    .review .existing-value { min-width: 110px; }
    .review .proposed-value { color: var(--st-red-text-color); margin-top: 8px; font-weight: 600; overflow-wrap: anywhere; }
    .review .proposal-state { margin-top: 5px; font-size: 11px; color: color-mix(in srgb, var(--st-text-color) 72%, var(--st-background-color)); }
    .review .proposal-rejected .proposed-value { text-decoration: line-through; }
    .review .proposal-controls { display: flex; gap: 6px; margin-top: 7px; }
    .review .proposal-controls button {
      cursor: pointer; padding: 4px 8px; border: 1px solid var(--st-border-color); border-radius: 5px;
      background: var(--st-background-color); color: var(--st-text-color); font: inherit; font-size: 11px;
    }
    .review .proposal-controls button.update {
      background: color-mix(in srgb, var(--st-primary-color) 12%, var(--st-background-color));
      border-color: var(--st-primary-color); color: var(--st-link-color);
    }
    .review .proposal-controls button:disabled { opacity: .55; cursor: wait; }
    ''' + FROZEN_NAME_CSS + OUTREACH_STATUS_CSS + GRID_THEME_CSS

JS = r'''
    export default function (component) {
      const { parentElement, data, setStateValue, setTriggerValue } = component;
      const root = parentElement.querySelector('.contact-table-root');
      if (!root) return;
''' + GRID_STAGES_JS + r'''
      const rows = Array.isArray(data?.rows) ? [...data.rows] : [];
      const sort = data?.sort ?? {};
      const selectable = data?.selectable !== false;
      const openable = data.openable === true;
      const openOnClick = openable && data.open_on_click === true;
      if (sort.key) {
        const duration = ['experience_label', 'total_experience_label'].includes(sort.key);
        const byText = textOrder(false), byNumber = textOrder(true);
        rows.sort((a, b) => (sort.key === 'source_rank'
          ? (Number(a[sort.key] || Number.MAX_SAFE_INTEGER) - Number(b[sort.key] || Number.MAX_SAFE_INTEGER))
          : (duration || (typeof a[sort.key] === 'number' && typeof b[sort.key] === 'number') ? byNumber : byText)(
              a[sort.key], b[sort.key])) * (sort.desc ? -1 : 1));
      }
      const selected = new Set((data?.selected_ids ?? []).filter(id => rows.some(row => row.id === id)));
      const signature = JSON.stringify({rows, sort, headings: data.headings, selectable, openable, openOnClick, label: data.label});
      const existing = root._contactGrid;
      // Selection-only reruns must not replace the scroll container or focused
      // checkbox. Reconcile the checked state on the existing table instead.
      if (!data.review && existing && existing.signature === signature && root.contains(existing.shell)) {
        existing.emit = setStateValue;
        existing.openRow = openRow;
        existing.hydrate(selected);
        existing.carryOn();
        return () => existing.saveViewport();
      }
      // The whole cell ticks its box, so a near miss never opens the row.
      function tickWholeCell(cell, box) {
        cell.onclick = event => {
          event.stopPropagation();
          if (event.target !== box) box.click();
        };
        cell.ondblclick = event => event.stopPropagation();
      }
      function openRow(id) {
        setTriggerValue('open_row', id);
      }
      const priorShell = root.querySelector('.contact-grid');
      const viewport = priorShell
        ? {top: priorShell.scrollTop, left: priorShell.scrollLeft}
        : (root._contactViewport ?? data?.viewport ?? {top: 0, left: 0});
      root.replaceChildren();

      const shell = document.createElement('div');
      shell.className = 'contact-grid' + (data.review ? ' review' : '') + (selectable ? ' selectable' : '');
      shell.setAttribute('role', 'region');
      shell.setAttribute('aria-label', data.label || 'Records');
      const table = document.createElement('table');
      table.setAttribute('aria-label', data.label || 'Records');
      table.style.minWidth = `${data.min_width || 1060}px`;
      const thead = document.createElement('thead');
      const header = document.createElement('tr');
      const selectHeader = document.createElement('th');
      selectHeader.className = 'select';
      const selectAll = document.createElement('input');
      selectAll.type = 'checkbox';
      selectAll.setAttribute('aria-label', 'Select all visible rows');
      selectHeader.appendChild(selectAll);
      tickWholeCell(selectHeader, selectAll);
      if (selectable) header.appendChild(selectHeader);
      const headings = data.headings;
      for (const [title, field] of headings) {
        const th = document.createElement('th');
        th.className = field === 'name' ? 'sortable name' : 'sortable';
        th.textContent = title + (sort.key === field ? (sort.desc ? ' ↓' : ' ↑') : '');
        th.tabIndex = 0;
        th.setAttribute('aria-label', `Sort by ${title}`);
        th.onclick = () => {
          saveViewport();
          root._contactGrid.emit('sort', { key: field, desc: sort.key === field && !sort.desc });
        };
        th.onkeydown = event => {
          if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); th.click(); }
        };
        header.appendChild(th);
      }
      thead.appendChild(header);
      table.appendChild(thead);
      const tbody = document.createElement('tbody');
      const checks = [];

      function refreshSelectAll() {
        // Read from the records, as a long table may still be adding rows.
        const selectableRows = rows.filter(row => !row._row_action_only);
        selectAll.disabled = selectableRows.length === 0;
        selectAll.checked = selectableRows.length > 0 && selectableRows.every(row => selected.has(row.id));
        selectAll.indeterminate = selectableRows.some(row => selected.has(row.id)) && !selectAll.checked;
      }
      function showSelection() {
        for (let index = 0; index < checks.length; index++) {
          checks[index].checked = !checks[index].disabled && selected.has(rows[index].id);
          checks[index].closest('tr')?.classList.toggle('selected', checks[index].checked);
        }
      }
      function notifySelection() {
        notifyViewport();
        root._contactGrid.emit('selected_ids', rows.filter(row => selected.has(row.id)).map(row => row.id));
        refreshSelectAll();
      }
      function saveViewport() {
        root._contactViewport = {top: shell.scrollTop, left: shell.scrollLeft};
      }
      function notifyViewport() {
        saveViewport();
        root._contactGrid.emit('viewport', root._contactViewport);
      }
      let richTooltip, tooltipCell;
      function hideTooltip() {
        tooltipCell?.removeAttribute('aria-describedby');
        tooltipCell = undefined;
        if (richTooltip?.matches(':popover-open')) richTooltip.hidePopover();
      }
      function attachTooltip(cell, definitions) {
        if (typeof cell.showPopover !== 'function') {
          cell.title = definitions.map(([label, description]) => label + ': ' + description).join('\n');
          return;
        }
        if (!richTooltip) {
          richTooltip = document.createElement('div');
          richTooltip.id = 'grid-cell-tooltip';
          richTooltip.className = 'cell-tooltip';
          richTooltip.setAttribute('role', 'tooltip');
          richTooltip.setAttribute('popover', 'manual');
          root.appendChild(richTooltip);
          shell.addEventListener('scroll', hideTooltip);
          shell.addEventListener('click', hideTooltip);
        }
        function show() {
          hideTooltip();
          tooltipCell = cell;
          richTooltip.replaceChildren(...definitions.map(([label, description]) => {
            const line = document.createElement('div');
            const heading = document.createElement('strong');
            heading.textContent = label;
            line.append(heading, ': ' + description);
            return line;
          }));
          richTooltip.showPopover();
          const rect = cell.getBoundingClientRect();
          const left = Math.max(8, Math.min(rect.left, window.innerWidth - richTooltip.offsetWidth - 8));
          const below = rect.bottom + richTooltip.offsetHeight + 6 <= window.innerHeight;
          const top = below ? rect.bottom + 6 : Math.max(8, rect.top - richTooltip.offsetHeight - 6);
          richTooltip.style.left = left + 'px';
          richTooltip.style.top = top + 'px';
          cell.setAttribute('aria-describedby', richTooltip.id);
        }
        cell.tabIndex = 0;
        cell.addEventListener('mouseenter', show);
        cell.addEventListener('focus', show);
        cell.addEventListener('mouseleave', hideTooltip);
        cell.addEventListener('blur', hideTooltip);
        cell.addEventListener('keydown', event => { if (event.key === 'Escape') hideTooltip(); });
      }
      function addTextCell(tr, text, className = '', tooltip = '') {
        const td = document.createElement('td');
        td.className = className;
        td.textContent = text ?? '';
        if (Array.isArray(tooltip)) attachTooltip(td, tooltip);
        else if (tooltip) td.title = tooltip;
        tr.appendChild(td);
        return td;
      }
      function addLinkedCell(tr, text, href, className) {
        const td = document.createElement('td');
        td.className = className;
        if (href) {
          try {
            const url = new URL(href);
            if (url.protocol === 'https:' || url.protocol === 'http:') {
              const anchor = document.createElement('a');
              anchor.textContent = text ?? '';
              anchor.href = url.href;
              anchor.target = '_blank';
              anchor.rel = 'noopener noreferrer';
              anchor.onclick = event => event.stopPropagation();
              td.appendChild(anchor);
            } else {
              td.textContent = text ?? '';
            }
          } catch (_) { td.textContent = text ?? ''; }
        } else {
          td.textContent = text ?? '';
        }
        tr.appendChild(td);
      }
      function addReliabilityCell(tr, row, field = 'reliability') {
        const td = document.createElement('td');
        td.className = field;
        const stack = document.createElement('div');
        stack.className = 'reliability-stack';
        const source = document.createElement('span');
        source.className = 'source-badge';
        source.textContent = row.reliability_source;
        source.title = row._tooltips?.reliability_source || '';
        const tones = { Provider: 'provider', Published: 'published', Inferred: 'inferred' };
        if (tones[row.reliability_source]) source.classList.add(tones[row.reliability_source]);
        const verification = document.createElement('span');
        verification.className = 'verification-status';
        verification.textContent = row.reliability_verification;
        verification.title = row._tooltips?.reliability_verification || '';
        if (['Provider verified', 'SMTP verified'].includes(row.reliability_verification)) verification.classList.add('verified');
        if (row.reliability_verification === 'Domain valid') {
          verification.classList.add('domain-valid');
        }
        if (['No mail service', 'Verification failed'].includes(row.reliability_verification)) verification.classList.add('failed');
        if (field === 'reliability_source') {
          if (row.reliability_source) td.appendChild(source);
        } else if (field === 'reliability_verification') {
          if (row.reliability_verification) td.appendChild(verification);
        } else {
          if (row.reliability_source) stack.appendChild(source);
          if (row.reliability_verification) stack.appendChild(verification);
          td.appendChild(stack);
        }
        tr.appendChild(td);
      }

      function addProposalCell(tr, row, title, field) {
        const td = document.createElement('td');
        if (field === 'name' || field === 'organization' || field === 'email') td.className = field;
        const current = document.createElement('div');
        current.className = 'existing-value';
        current.textContent = row[field] == null || row[field] === '' ? '—' : row[field];
        current.title = row._tooltips?.[field] || '';
        td.appendChild(current);
        for (const proposal of row._proposals[field]) {
          const block = document.createElement('div');
          block.className = proposal.status === 'Rejected' ? 'proposal-rejected' : 'proposal';
          const value = document.createElement('div');
          value.className = 'proposed-value';
          value.textContent = proposal.value;
          value.title = proposal.tooltip || '';
          block.appendChild(value);
          if (proposal.status) {
            const status = document.createElement('div');
            status.className = 'proposal-state';
            status.textContent = proposal.status;
            block.appendChild(status);
          }
          if (proposal.controls) {
            const controls = document.createElement('div');
            controls.className = 'proposal-controls';
            for (const decision of ['update', 'reject']) {
              const button = document.createElement('button');
              const verb = decision === 'update' ? 'Update' : 'Reject';
              button.type = 'button'; button.className = decision; button.textContent = verb;
              button.setAttribute('aria-label', `${verb} ${title} for ${row.name || row.id}: ${proposal.value}`);
              button.onclick = event => {
                event.stopPropagation();
                for (const control of root.querySelectorAll('.proposal-controls button')) control.disabled = true;
                root._contactGrid.emit('proposal_action', {id: proposal.id, decision, token: `${Date.now()}-${Math.random()}`});
              };
              controls.appendChild(button);
            }
            block.appendChild(controls);
          }
          td.appendChild(block);
        }
        tr.appendChild(td);
      }

''' + GRID_CHIP_JS + r'''
      const mergedEmailSource = !headings.some(([, field]) => ['reliability', 'reliability_source'].includes(field));
      function addCell(tr, row, title, field) {
        if (openable && field === 'match_actions' && row[field]) {
          const actionCell = document.createElement('td');
          actionCell.className = 'reply-action';
          const controls = document.createElement('div');
          controls.className = 'reply-match-actions';
          const action = document.createElement('button');
          action.type = 'button'; action.textContent = row[field];
          action.onclick = () => root._contactGrid.openRow(row.id);
          controls.appendChild(action); actionCell.appendChild(controls); tr.appendChild(actionCell);
        }
        else if (field === 'attention_reason' && row[field]) {
          const cell = document.createElement('td');
          cell.className = field;
          if (row._tooltips?.[field]) cell.title = row._tooltips[field];
          const badge = document.createElement('span');
          badge.className = row[field] === 'Delivery failed' ? 'reply-reason failed' : 'reply-reason';
          badge.textContent = row[field];
          cell.appendChild(badge); tr.appendChild(cell);
        }
        else if (row._proposals?.[field]?.length) addProposalCell(tr, row, title, field);
        else if (field === 'name') addLinkedCell(tr, row.name, row.name_url, 'name');
        else if (field === 'organization') addLinkedCell(tr, row.organization, row.organization_url, 'organization');
        else if (field === 'seed_source') addLinkedCell(tr, row.seed_source, row.seed_source_url, 'seed-source');
        else if (field === 'last_contacted_sort') addTextCell(tr, row.last_contacted_at, 'date');
        else if (field === 'reliability') addReliabilityCell(tr, row);
        else if (field === 'reliability_source' || field === 'reliability_verification') addReliabilityCell(tr, row, field);
        else if (field === 'contact_status') {
          const cell = addTextCell(tr, row[field], '', row._tooltips?.[field]);
          cell.dataset.outreachStatus = row[field] ?? '';
          fillChip(cell, row[field]);
        }
        else if (CHIP_FIELDS.has(field)) fillChip(addTextCell(tr, row[field], field, row._tooltips?.[field]), row[field]);
        else if (field === 'email' && mergedEmailSource) fillEmail(addTextCell(tr, row[field], 'email', row._tooltips?.[field]), row);
        else if (row._multi_links?.[field]) {
          const td = document.createElement('td');
          for (const [index, href] of row._multi_links[field].entries()) {
            try {
              const url = new URL(href);
              if (!['https:', 'http:'].includes(url.protocol)) continue;
              if (td.childNodes.length) td.appendChild(document.createTextNode(' · '));
              const link = document.createElement('a');
              link.textContent = row._multi_links[field].length === 1 ? 'Open source' : `Source ${index + 1}`;
              link.href = url.href; link.title = url.href;
              link.target = '_blank'; link.rel = 'noopener noreferrer';
              link.onclick = event => event.stopPropagation();
              td.appendChild(link);
            } catch (_) {}
          }
          tr.appendChild(td);
        }
        else if (row._links?.[field]) addLinkedCell(tr, row[field], row._links[field], '');
        else if (row._display?.[field] != null) addTextCell(tr, row._display[field], 'date', row._tooltips?.[field]);
        else addTextCell(tr, row[field], ['email', 'remark'].includes(field) ? field : '', row._tooltips?.[field]);
      }
      function addRow(row) {
        const tr = document.createElement('tr');
        const td = document.createElement('td');
        td.className = 'select';
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.setAttribute('aria-label', `Select ${row.selection_label || row.name}`);
        checkbox.disabled = Boolean(row._row_action_only);
        checkbox.checked = !checkbox.disabled && selected.has(row.id);
        if (checkbox.checked) tr.classList.add('selected');
        if (row._highlighted) tr.classList.add('highlighted');
        checkbox.onchange = () => {
          if (checkbox.checked) selected.add(row.id); else selected.delete(row.id);
          tr.classList.toggle('selected', checkbox.checked);
          notifySelection();
        };
        checks.push(checkbox);
        td.appendChild(checkbox);
        tickWholeCell(td, checkbox);
        if (selectable) tr.appendChild(td);
        for (const [title, field] of headings) addCell(tr, row, title, field);
        tr.onclick = event => {
          if (checkbox.disabled || event.target.closest('a, input, button, select') || (openable && event.detail > 1)) return;
          if (openOnClick) {
            root._contactGrid.openRow(row.id);
          } else if (selectable) {
            checkbox.checked = !checkbox.checked;
            checkbox.onchange();
          }
        };
        if (openOnClick && !checkbox.disabled) {
          tr.classList.add('openable');
          tr.tabIndex = 0;
          tr.onkeydown = event => {
            if (event.target === tr && (event.key === 'Enter' || event.key === ' ')) {
              event.preventDefault();
              root._contactGrid.openRow(row.id);
            }
          };
        } else if (openable && !checkbox.disabled) {
          tr.classList.add('openable');
          tr.ondblclick = event => {
            if (event.target.closest('a, input, button')) return;
            // The first click may already have reported a selection. Report it
            // as cleared together with the open request.
            checkbox.checked = false;
            checkbox.onchange();
            root._contactGrid.openRow(row.id);
          };
        }
        return tr;
      }
      selectAll.onchange = () => {
        for (const row of rows) {
          if (row._row_action_only) continue;
          if (selectAll.checked) selected.add(row.id); else selected.delete(row.id);
        }
        showSelection();
        notifySelection();
      };
      const carryOn = drawInStages({rows, headings, table, tbody, viewport, addRow, addCell});
      root._contactGrid = {
        signature, shell, emit: setStateValue, openRow, saveViewport, carryOn,
        hydrate: next => {
          selected.clear();
          for (const id of next) selected.add(id);
          showSelection();
          refreshSelectAll();
        },
      };
      refreshSelectAll();
      return () => saveViewport();
    }
    '''
