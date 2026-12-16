"""Contact grid with true per-row text links and multi-selection."""

from __future__ import annotations

import json
from functools import lru_cache
from urllib.parse import urlparse

import pandas as pd
import streamlit as st

from .config import TASK1_FOUNDERS_PATH, TEST_MODE, outreach_status_label
from prism.downloads import prepare_table_export
from prism.policies.judge.config import canonical_category
from prism.table_controls import (FROZEN_NAME_CSS, GRID_CHIP_JS, GRID_STAGES_JS, GRID_THEME_CSS, OUTREACH_STATUS_CSS,
                                  column_toolbar, date_added_order,
                                  table_component_key, table_view_state)
from .links import candidate_profile_url, safe_web_url
from .reliability import IJP_ROSTER_ORIGIN, email_reliability, source_evidence, email_value_tooltips, verification_code
from sourcing import judge_history
from sourcing.eligibility import whole_experience_years, founder_eligibility_tooltip, judge_experience_tooltip, founder_graduation_label
from sourcing.sectors import normalise as sector_record, tooltip as sector_tooltip
from .tiers import metadata as preparation_evidence

GRID_FIELDS = ('contact_id', 'contact_type', 'name', 'organization', 'country', 'email', 'status',
    'suppression_status', 'source_rank', 'source_metadata', 'preparation_metadata', 'linkedin_url',
    'source_url', 'organization_url', 'source_file', 'source_email_list', 'verification_status', 'updated_at')

CONTACT_HEADINGS = [
    ("Name", "name"), ("Outreach status", "status"), ("Rank", "source_rank"), ("Organisation", "organization"),
    ("Country/region", "country"), ("Sector", "sector"), ("Email", "email"),
    ("Email verification", "reliability"), ("Remark", "remark"),
]

JUDGE_CATEGORY_LABELS = {

    "policymaker": "Policymaker",
    "academic": "Academic",
    "vc": "VC",

    "industry": "Industry",
    "tto": "TTO",
}

JUDGE_CATEGORY_FILTER_LABELS = {
    **JUDGE_CATEGORY_LABELS,
    "vc": "Venture capitalist (VC)",
    "tto": "Technology transfer professional (TTO)",
}


def judge_category_key(row: dict, source=None) -> tuple[str, str]:
    """Return the stored category key and a readable fallback label."""
    source = source if source is not None else source_evidence(row)
    category = source.get("judge_category") or row.get("judge_category")
    category = "" if category is None or pd.isna(category) else str(category).strip()
    return canonical_category(category), category.replace("_", " ")


def judge_category_label(row: dict, source=None) -> str:
    key, fallback = judge_category_key(row, source)
    return JUDGE_CATEGORY_LABELS.get(key, fallback)


def judge_category_filter_label(row: dict, source=None) -> str:
    key, fallback = judge_category_key(row, source)
    return JUDGE_CATEGORY_FILTER_LABELS.get(key, fallback)


def is_past_judge(row: dict, evidence=None) -> bool:
    """Follow the candidate's past/new judge classification, including a reviewer's choice."""
    evidence = evidence if evidence is not None else source_evidence(row)
    return judge_history.is_past({**row, **evidence})


def _lookup_key(value: object) -> str:
    return " ".join(str(value or "").casefold().split())


def _first_safe_url(value: object) -> str:
    if isinstance(value, str):
        try:
            values = json.loads(value) if value.strip().startswith("[") else [value]
        except ValueError:
            values = [value]
    elif isinstance(value, (list, tuple)):
        values = value
    else:
        values = [value]
    for item in values:
        if url := safe_web_url(item):
            return url
    return ""


@lru_cache(maxsize=1)
def _task1_seed_source_lookup() -> dict[str, tuple[str, str]]:
    """Map a Task 1 startup name to its catalogue seed-source name and URL."""
    if TEST_MODE:
        return {}
    data_dir = TASK1_FOUNDERS_PATH.parent
    candidates_path = data_dir / "candidates.csv"
    seeds_path = data_dir / "seed_sources.csv"
    if not candidates_path.is_file() or not seeds_path.is_file():
        return {}
    try:
        candidates = pd.read_csv(candidates_path, dtype=str, keep_default_na=False)
        seeds = pd.read_csv(seeds_path, dtype=str, keep_default_na=False)
    except (OSError, ValueError):
        return {}
    by_id = {_lookup_key(row.get("ID")): row for row in seeds.to_dict(orient="records")}
    by_org = {_lookup_key(row.get("Organization / University")): row for row in seeds.to_dict(orient="records")}
    lookup = {}
    for candidate in candidates.to_dict(orient="records"):
        startup = _lookup_key(candidate.get("startup_name"))
        source_name = str(candidate.get("source_org") or "").strip()
        if not startup or not source_name or startup in lookup:
            continue
        catalogue = by_id.get(_lookup_key(candidate.get("source_id"))) or by_org.get(_lookup_key(source_name), {})
        source_url = _first_safe_url(candidate.get("source_urls")) or safe_web_url(catalogue.get("Seed URL"))
        lookup[startup] = source_name, source_url
    return lookup


def seed_source(row: dict, source: dict | None = None) -> tuple[str, str]:
    """Return the Task 1 seed source name and its public discovery page."""
    source = source if source is not None else source_evidence(row)
    if any(key in source for key in ("discovery_source_name", "discovery_source_url", "discovery_source_id")):
        url = safe_web_url(source.get("discovery_source_url"))
        name = str(source.get("discovery_source_name") or "").strip()
        return name or ((urlparse(url).hostname or "").removeprefix("www.") if url else ""), url
    startup = _lookup_key(source.get("startup_name") or row.get("organization"))
    if catalogue_source := _task1_seed_source_lookup().get(startup):
        return catalogue_source
    source_name = str(source.get("source_org") or "").strip()
    source_url = _first_safe_url(source.get("source_urls"))
    if source_name and source_url:
        return source_name, source_url
    for value in (row.get("source_url"), source.get("source_url"), source.get("contact_source_url")):
        if url := safe_web_url(value):
            return (urlparse(url).hostname or url).removeprefix("www."), url
    return "", ""


def contact_table_headings(contact_type: str, *, show_rank: bool = False) -> list[tuple[str, str]]:
    headings = list(CONTACT_HEADINGS)
    if contact_type == "Founder":
        organisation = headings.index(("Organisation", "organization"))
        headings[organisation:organisation + 1] = [("Startup company", "organization"), ("Seed source", "seed_source")]
        sector = headings.index(("Sector", "sector"))
        headings[sector:sector] = [('Eligibility', 'eligibility'), ('Graduation year', 'graduation_label')]
    elif contact_type == "Judge":
        index = next(i for i, (_, field) in enumerate(headings) if field == 'sector') + 1
        headings[index:index] = [('Judge category', 'judge_category'), ('Judge history', 'judge_history'),
                                 ('Total experience', 'total_experience')]
    if not show_rank:
        headings.remove(("Rank", "source_rank"))
    return headings


def _contact_grid_component():
    # The AppTest runtime is recreated between runs while Python modules remain
    # imported. Re-register the same stable definition before each mount.
    return st.components.v2.component(
    "outreach_contact_grid",
    html="""<div class="contact-table-root"></div>""",
    css="""
    .contact-grid { max-height: 580px; overflow: auto; border: 1px solid var(--st-dataframe-border-color); border-radius: 10px; background: var(--st-background-color); }
    table { width: 100%; min-width: 1060px; border-collapse: separate; border-spacing: 0; font: inherit; color: var(--st-text-color); }
    thead th { position: sticky; top: 0; z-index: 1; padding: 11px 12px; background: var(--st-dataframe-header-background-color); border-bottom: 1px solid var(--st-border-color); text-align: left; font-size: .83rem; font-weight: 650; white-space: nowrap; }
    thead th.sortable { cursor: pointer; }
    thead th.sortable:hover { color: var(--st-primary-color); }
    tbody td { padding: 10px 12px; border-bottom: 1px solid var(--st-border-color-light); font-size: .86rem; vertical-align: middle; }
    tbody tr:last-child td { border-bottom: 0; }
    tbody tr:hover { background: var(--st-secondary-background-color); }
    tbody tr.selected { background: color-mix(in srgb, var(--st-primary-color) 9%, var(--st-background-color)); }
    td.name { min-width: 150px; font-weight: 600; }
    td.organization { min-width: 170px; }
    td.email { min-width: 175px; }
    td.reliability { min-width: 175px; }
    td.remark { min-width: 140px; max-width: 260px; white-space: pre-wrap; overflow-wrap: anywhere; }
    .reliability-stack { display:flex; flex-direction:column; align-items:flex-start; gap:4px; }
    .source-badge { display:inline-flex; border-radius:999px; padding:3px 7px; font-size:11px; font-weight:650; white-space:nowrap; background:var(--st-secondary-background-color); }
    .source-badge.provider { color:#166534; background:#dcfce7; }
    .source-badge.published { color:#1d4ed8; background:#dbeafe; }
    .source-badge.inferred { color:#854d0e; background:#fef9c3; }
    .verification-status { font-weight:650; white-space:nowrap; }
    .verification-status.verified { color:var(--st-green-text-color, #15803d); }
    .verification-status.domain-valid { color:var(--st-yellow-text-color, #a16207); }
    th.select, td.select { text-align: center; }
    input[type="checkbox"] { width: 15px; height: 15px; accent-color: var(--st-primary-color); cursor: pointer; }
    a { color: var(--st-link-color); text-decoration: underline; text-underline-offset: 2px; }
    a:hover { text-decoration-thickness: 2px; }
    """ + FROZEN_NAME_CSS + OUTREACH_STATUS_CSS + GRID_THEME_CSS,
    js="""
    export default function (component) {
      const { parentElement, data, setStateValue } = component;
      const root = parentElement.querySelector('.contact-table-root');
      if (!root) return;
""" + GRID_STAGES_JS + """
      const rows = Array.isArray(data?.rows) ? [...data.rows] : [];
      const sort = data?.sort ?? {};
      if (sort.key) {
        const byText = textOrder(sort.key === 'total_experience');
        rows.sort((a, b) => (sort.key === 'source_rank'
          ? (Number(a[sort.key] || Number.MAX_SAFE_INTEGER) - Number(b[sort.key] || Number.MAX_SAFE_INTEGER))
          : byText(a[sort.key], b[sort.key])) * (sort.desc ? -1 : 1));
      }
      const selected = new Set((data?.selected_ids ?? []).filter(id => rows.some(row => row.id === id)));
      const signature = JSON.stringify({rows, sort, headings: data.headings});
      const existing = root._contactGrid;
      // Selection-only reruns must not replace the scroll container or focused
      // checkbox. Reconcile the checked state on the existing table instead.
      if (existing && existing.signature === signature && root.contains(existing.shell)) {
        existing.emit = setStateValue;
        existing.hydrate(selected);
        existing.carryOn();
        return () => existing.saveViewport();
      }
      const priorShell = root.querySelector('.contact-grid');
      const viewport = priorShell
        ? {top: priorShell.scrollTop, left: priorShell.scrollLeft}
        : (root._contactViewport ?? data?.viewport ?? {top: 0, left: 0});
      root.replaceChildren();

      const shell = document.createElement('div');
      shell.className = 'contact-grid selectable';
      const table = document.createElement('table');
      table.style.minWidth = `${Math.max(500, data.headings.length * 135 + 44)}px`;
      const thead = document.createElement('thead');
      const header = document.createElement('tr');
      const selectHeader = document.createElement('th');
      selectHeader.className = 'select';
      const selectAll = document.createElement('input');
      selectAll.type = 'checkbox';
      selectAll.setAttribute('aria-label', 'Select all visible contacts');
      selectHeader.appendChild(selectAll);
      header.appendChild(selectHeader);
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
        selectAll.checked = rows.length > 0 && rows.every(row => selected.has(row.id));
        selectAll.indeterminate = rows.some(row => selected.has(row.id)) && !selectAll.checked;
      }
      function showSelection() {
        for (let index = 0; index < checks.length; index++) {
          checks[index].checked = selected.has(rows[index].id);
          checks[index].closest('tr').classList.toggle('selected', checks[index].checked);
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
      function addTextCell(tr, text, className = '', tooltip = '') {
        const td = document.createElement('td');
        td.className = className;
        td.textContent = text ?? '';
        if (tooltip) td.title = tooltip;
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
      function addReliabilityCell(tr, row) {
        const td = document.createElement('td');
        td.className = 'reliability';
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
        // The source badge is shown in the Email cell; this column shows verification.
        stack.append(verification);
        td.appendChild(stack);
        tr.appendChild(td);
      }

""" + GRID_CHIP_JS + """
      function addCell(tr, row, title, field) {
        if (field === 'name') addLinkedCell(tr, row.name, row.name_url, 'name');
        else if (field === 'organization') addLinkedCell(tr, row.organization, row.organization_url, 'organization');
        else if (field === 'seed_source') addLinkedCell(tr, row.seed_source, row.seed_source_url, 'seed-source');
        else if (field === 'reliability') addReliabilityCell(tr, row);
        else if (field === 'status') {
          const cell = addTextCell(tr, row[field], '', row._tooltips?.[field]);
          cell.dataset.outreachStatus = row[field] ?? '';
          fillChip(cell, row[field]);
        }
        else if (CHIP_FIELDS.has(field)) fillChip(addTextCell(tr, row[field], field, row._tooltips?.[field]), row[field]);
        else if (field === 'email') fillEmail(addTextCell(tr, row[field], 'email', row._tooltips?.[field]), row);
        else addTextCell(tr, row[field], ['email', 'remark'].includes(field) ? field : '', row._tooltips?.[field]);
      }
      function addRow(row) {
        const tr = document.createElement('tr');
        const td = document.createElement('td');
        td.className = 'select';
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.setAttribute('aria-label', `Select ${row.name}`);
        checkbox.checked = selected.has(row.id);
        if (checkbox.checked) tr.classList.add('selected');
        checkbox.onchange = () => {
          if (checkbox.checked) selected.add(row.id); else selected.delete(row.id);
          tr.classList.toggle('selected', checkbox.checked);
          notifySelection();
        };
        checks.push(checkbox);
        td.appendChild(checkbox);
        tr.appendChild(td);
        for (const [title, field] of headings) addCell(tr, row, title, field);
        tr.onclick = event => {
          if (event.target.closest('a, input')) return;
          checkbox.checked = !checkbox.checked;
          checkbox.onchange();
        };
        return tr;
      }
      selectAll.onchange = () => {
        for (const row of rows) {
          if (selectAll.checked) selected.add(row.id); else selected.delete(row.id);
        }
        showSelection();
        notifySelection();
      };
      const carryOn = drawInStages({rows, headings, table, tbody, viewport, addRow, addCell});
      root._contactGrid = {
        signature, shell, emit: setStateValue, saveViewport, carryOn,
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
    """,
    )


def contact_table_rows(frame: pd.DataFrame, headings=None, *, added_at_by_candidate=None) -> list[dict[str, str]]:
    # Only construct the displayed cells and their supporting links/tooltips.
    fields = {field for _, field in headings} if headings is not None else {
        field for audience in ('Founder', 'Judge') for _, field in contact_table_headings(audience, show_rank=True)}
    rows = []
    sort_keys = {}
    for row in frame.to_dict(orient="records"):
        source = source_evidence(row)
        # Selection checkboxes need an accessible name even if the Name column is hidden.
        record = {'id': str(row['contact_id']), 'name': str(row.get('name') or ''), '_tooltips': {}}
        for field in fields.intersection({'organization', 'country', 'email'}):
            record[field] = str(row.get(field) or '')
        if 'name' in fields:
            record['name_url'] = candidate_profile_url(row.get("linkedin_url") or source.get('linkedin_url'), row.get("source_url"),
                row.get('organization_url'), candidate_name=row.get('name'),
                alternative_urls=(source.get('linkedin_url'), source.get('profile_url'), source.get('personal_url'),
                                  source.get('orcid'), source.get('founder_source_url'), source.get('source_url')))
        if 'organization' in fields:
            record['organization_url'] = safe_web_url(row.get('organization_url'))
        if 'seed_source' in fields:
            record['seed_source'], record['seed_source_url'] = seed_source(row, source)
        if 'status' in fields:
            record['status'] = outreach_status_label(row.get('status'), row.get('suppression_status'))
        if 'remark' in fields:
            record['remark'] = str(source.get('remark') or '')
        if 'source_rank' in fields:
            record['source_rank'] = str(int(row['source_rank'])) if pd.notna(row.get('source_rank')) and row.get('source_rank') else ''
        if 'sector' in fields:
            sector = sector_record(source if source else row)
            record['sector'] = sector['sector']
            record['_tooltips']['sector'] = sector_tooltip(sector)
        if 'judge_category' in fields:
            record['judge_category'] = judge_category_label(row, source)
        if 'judge_history' in fields:
            record['judge_history'] = judge_history.label({**row, **source})
        if 'eligibility' in fields:
            record['eligibility'] = '' if source.get('eligibility_label', 'Needs review') == 'Needs review' else source.get('eligibility_label') or ''
            record['_tooltips']['eligibility'] = founder_eligibility_tooltip(source)
        if 'graduation_label' in fields:
            record['graduation_label'] = founder_graduation_label({**source, 'name': row.get('name') or source.get('name', '')})
        if 'total_experience' in fields:
            record['total_experience'] = whole_experience_years(source.get('total_experience_months') or None)
            record['_tooltips']['total_experience'] = judge_experience_tooltip(source) if row.get('contact_type') == 'Judge' or source.get('judge_category') else ''
        if fields & {'reliability', 'email'}:
            # The source shows as a badge in the Email cell; verification has its own column.
            evidence = {**preparation_evidence(row), **source}
            email_source, verification = email_reliability(row, evidence)
            record.update(reliability=f'{email_source}\n{verification}', reliability_source=email_source,
                          reliability_verification=verification)
            record['_tooltips'].update(email_value_tooltips(email_source, verification, verification_code(row, evidence)))
        if added_at_by_candidate is not None:
            candidate_id = source.get('prism_candidate_id') or source.get('candidate_id')
            sort_keys[record['id']] = date_added_order(record, added_at_by_candidate.get(candidate_id))
        rows.append(record)
    if added_at_by_candidate is not None:
        rows.sort(key=lambda row: sort_keys[row['id']])
    return [{key: '' if key != 'remark' and isinstance(value, str) and value.strip().casefold() == 'not recorded' else value
             for key, value in row.items()} for row in rows]


def render_contact_table(frame: pd.DataFrame, *, key: str, contact_type: str = "Founder", filter_defaults=None,
                         added_at_by_candidate=None, export_slot=None) -> list[str]:
    headings = column_toolbar(contact_table_headings(contact_type, show_rank=True), key=key,
                              reset=filter_defaults, hidden={'source_rank', 'judge_history'},
                              sort_key=key if added_at_by_candidate is not None else None)
    rows = contact_table_rows(frame, headings, added_at_by_candidate=added_at_by_candidate)
    if export_slot is not None:
        # The grid shows the verification label in this column and the source badge beside the address.
        export_headings = [(title, 'reliability_verification' if field == 'reliability' else field)
                           for title, field in headings]
        audience = 'judges' if contact_type == 'Judge' else 'startups'
        with export_slot:
            prepare_table_export(rows, export_headings, sheet_name='Outreach',
                                 file_name=f'prism-{audience}-outreach.xlsx', key=key + ':export')
    saved_key = key + ':view'
    state = table_view_state(key)
    key = table_component_key(key)
    prior_selection = state.get("selected_ids", [])
    sort = state.get("sort", {})
    if sort.get("key") not in {field for _, field in headings}:
        sort = {}
    viewport = state.get("viewport", {})
    result = _contact_grid_component()(
        key=key,
        data={"rows": rows, "headings": headings, "selected_ids": prior_selection, "sort": sort, "viewport": viewport},
        on_selected_ids_change=lambda: None,
        on_sort_change=lambda: None,
        on_viewport_change=lambda: None,
    )
    visible_ids = {row["id"] for row in rows}
    selected_ids = result.selected_ids if result.selected_ids is not None else prior_selection
    selected_ids = [contact_id for contact_id in selected_ids if contact_id in visible_ids]
    st.session_state[saved_key] = {
        "selected_ids": selected_ids,
        "sort": result.sort if result.sort is not None else sort,
        "viewport": result.viewport if result.viewport is not None else viewport,
    }
    return selected_ids
