"""Candidate import templates, mapping and review."""
from __future__ import annotations

import hashlib
import json

import pandas as pd
import streamlit as st
from prism.dialogs import managed_dialog, close as close_dialog, closed as dialog_closed, rendering_epoch
from prism.downloads import render_download
from prism.full_screen import full_screen_table

from . import candidate_import
from .domain import full_name
from .eligibility import reported_experience_label
from .eligibility_editor import RECORDS_TAB, discard_drafts, evidence_editor, profile_fields, show_result
from .eligibility_profile import EVIDENCE, STATUSES
from .eligibility_ui import eligibility_values
from .focus_areas import NAMES as FOCUS_AREAS
from .judge_history import LABELS
from .email_fields import SOURCES, VERIFICATIONS

EMAIL_RELIABILITY_FIELDS = ('declared_email_source', 'declared_email_verification')
ELIGIBILITY_FIELDS = ('student_status', 'declared_graduation', 'judge_category', 'reported_experience_years',
                      'reported_total_experience_years')
OPTIONAL_PROFILE_EXAMPLES = {
    'declared_email_source': 'Manual input',
    'declared_email_verification': 'Manually verified',
    'country': 'e.g. Singapore',
    'sector': 'e.g. Carbon Tech',
    'title': 'e.g. Director of Research',
    'linkedin_url': 'e.g. https://www.linkedin.com/in/example-name/',
    'organization_url': 'e.g. https://example.org',
    'judge_history': 'Choose one',
    'source_name': 'e.g. University venture directory',
    'source_url': 'e.g. https://example.org/team',
}


def dismiss_candidate_import():
    if st.session_state.pop('open_candidate_import', None) is not None:
        st.session_state.pop('candidate_import_plan', None)
        discard_drafts()
        dialog_closed()


def candidate_import_dialog(store, workspace, actor):
    @managed_dialog('Import candidates', width='large', on_dismiss=dismiss_candidate_import)
    def show():
        method = st.segmented_control('Entry method', ['Add manually', 'File import'], default='Add manually',
                                      key=f'candidate_entry_method:{workspace}:{rendering_epoch()}', required=True)
        # Keep the inactive method's slot empty when the dialog is reopened.
        manual_slot, file_slot = st.empty(), st.empty()
        if method == 'Add manually':
            with manual_slot.container():
                manual_candidate_form(store, workspace, actor)
        else:
            with file_slot.container():
                candidate_importer(store, workspace, actor)
    show()


def _finish(message, *, email_conflicts):
    st.session_state.flash = message
    st.session_state['flash:outreach_email_conflicts'] = email_conflicts
    st.session_state.table_generation = st.session_state.get('table_generation', 0) + 1
    dismiss_candidate_import()
    st.rerun()


def _import_actions(label=None, *, disabled=False, outreach_key=None,
                    outreach_label='Also add to Outreach list', **outreach_options):
    with st.container(key='candidate_import_actions', gap='xsmall'):
        notice = st.empty()
        with st.container(horizontal=True, horizontal_alignment='right', vertical_alignment='center', gap='small'):
            if outreach_key:
                # The footer stays in view while the form scrolls.
                st.checkbox(outreach_label, key=outreach_key, width='stretch', **outreach_options)
            submitted = bool(label) and st.button(label, type='primary', disabled=disabled)
            cancelled = st.button('Cancel', key='candidate_import_cancel')
    if cancelled:
        close_dialog()
    return submitted and not cancelled, notice


def _optional_candidate_field(field, key, *, required=False):
    label = candidate_import.field_label(field, show_reference=False) + (' *' if required else '')
    placeholder = OPTIONAL_PROFILE_EXAMPLES[field]
    if field == 'judge_history':
        return st.segmented_control(label, list(LABELS), format_func=LABELS.get, key=key,
            help='Past judges served on an earlier International Judging Panel and receive the returning-judge invitation.')
    if field in EMAIL_RELIABILITY_FIELDS:
        options = SOURCES if field == 'declared_email_source' else VERIFICATIONS
        return st.selectbox(label, list(options), index=None, placeholder=placeholder, key=key,
            help='Leave blank to record a new address as Manual input and Manually verified.')
    if field == 'sector':
        return st.selectbox(label, FOCUS_AREAS, index=None, placeholder=placeholder, key=key)
    return st.text_input(label, key=key, placeholder=placeholder)


def manual_candidate_form(store, workspace, actor):
    key = f'candidate_manual:{workspace}:{rendering_epoch()}'
    values, blank = {}, {}
    with st.container(key='candidate_manual_form'):
        profile_tab, evidence_tab = st.tabs(['Profile', RECORDS_TAB], key=key + ':tabs')
        with profile_tab:
            columns = st.columns(2)
            for position, field in enumerate(candidate_import.MANUAL_PROFILE_FIELDS):
                with columns[position % 2]:
                    required = field in candidate_import.MANUAL_REQUIRED_FIELDS
                    values[field] = st.text_input(candidate_import.field_label(field) + (' *' if required else ''), key=f'{key}:{field}')
            country_column, category_slot = st.columns(2)
            with country_column:
                values['country'] = _optional_candidate_field('country', f'{key}:country', required=True)
            if workspace == 'founders':
                eligibility_slot = st.container()
            else:
                values['judge_history'] = _optional_candidate_field('judge_history', f'{key}:judge_history', required=True)
            with st.expander('Optional profile details', expanded=True):
                if workspace == 'judges':
                    eligibility_slot = st.container()
                    st.markdown('**Other details**')
                columns = st.columns(2)
                optional = [field for field in candidate_import.optional_profile_fields(workspace)
                            if field not in values and field not in (*ELIGIBILITY_FIELDS, *EMAIL_RELIABILITY_FIELDS)]
                for position, field in enumerate(optional):
                    with columns[position % 2]:
                        values[field] = _optional_candidate_field(field, f'{key}:{field}')
                for pair in (EMAIL_RELIABILITY_FIELDS, candidate_import.SOURCE_FIELDS):
                    for column, field in zip(st.columns(2), pair):
                        with column:
                            values[field] = _optional_candidate_field(field, f'{key}:{field}')
        name = full_name(values['first_name'].strip(), values['last_name'].strip())
        with evidence_tab:
            evidence, problem, evidence_compare = evidence_editor(workspace, blank, name=name, widget_scope=key)
        with eligibility_slot:
            eligibility, category, _, profile_compare = profile_fields(workspace, blank, evidence, name=name, widget_scope=key,
                                                                      category_slot=category_slot)
        problem = show_result(None, workspace, blank, evidence, eligibility, category,
                              {'profile': profile_compare, 'evidence': evidence_compare}, name=name, scope=key, problem=problem)
        submitted, notice = _import_actions('Add candidate', outreach_key=f'{key}:outreach')
        add_to_outreach = st.session_state[f'{key}:outreach']
    if submitted:
        try:
            if problem:
                raise ValueError(problem)
            record = eligibility_values(workspace, {EVIDENCE[workspace]: evidence}, name) if evidence else None
            values.update(eligibility)
            if workspace == 'judges' and category != 'unclassified':
                values['judge_category'] = category
            result = candidate_import.add_manual(store, workspace, values, actor, add_to_outreach=add_to_outreach, evidence=record)
        except ValueError as exc:
            notice.error(str(exc))
        else:
            message = 'Candidate added to the Candidates pool.'
            if result['outreach_added']:
                message = 'Candidate added to the Candidates pool and Outreach list.'
            elif result['outreach_excluded'] and not result['outreach_email_conflicts']:
                message += ' A contact restriction requires review before adding the candidate to Outreach.'
            _finish(message, email_conflicts=result['outreach_email_conflicts'])


def import_preview_grid(plan):
    rows = []
    for row in plan['rows']:
        note = row['reason']
        if candidate_import.selectable(row, add_to_outreach=True) and row['required_missing']:
            missing = ', '.join(candidate_import.field_label(field) for field in row['required_missing'])
            note = f'{note} Outreach requires {missing}.'.strip()
        changes = []
        for field, value in row['changes'].items():
            if field == 'name':
                continue
            before = row['before'][field]
            if field in {'reported_experience_years', 'reported_total_experience_years'}:
                before = reported_experience_label(before, whole_years=True)
                value = reported_experience_label(value, whole_years=True)
            if field == 'judge_history':
                before, value = LABELS.get(before, before), LABELS.get(value, value)
            if field == 'student_status':
                before, value = STATUSES.get(before, before), STATUSES.get(value, value)
            label = candidate_import.field_label(field)
            changes.append(f"{label}: {before or '(blank)'} → {value or '(blank)'}")
        rows.append({'Import': row['enabled'], 'Row': row['row'], 'Result': row['state'],
            'First name': row['first_name'], 'Last name': row['last_name'],
            'Organisation': row['organization'], 'Source': row['source'], 'Email': row['email'],
            **({'Judge history': LABELS[row['judge_history']]} if row.get('judge_history') else {}),
            'Changes': '; '.join(changes),
            'Note': note})
    return pd.DataFrame(rows)


def candidate_importer(store, workspace, actor, *, scope='pool'):
    key = f'candidate_import:{workspace}:{scope}:{rendering_epoch()}'
    try:
        preview = _file_preview(store, workspace, key)
    except (ValueError, KeyError, OSError) as exc:
        st.error(str(exc))
        preview = None
    if preview is None:
        _import_actions()
        return
    plan, digest, selected_rows = preview
    outreach_key = key + ':outreach:' + digest if plan['rows'] else None
    submitted, notice = _import_actions('Import selected', disabled=not selected_rows, outreach_key=outreach_key,
        outreach_label='Also add selected candidates to Outreach immediately', on_change='ignore')
    reviewed_for_outreach = bool(outreach_key and st.session_state[outreach_key])
    if not submitted:
        return
    selected = [row['row'] for row in selected_rows if candidate_import.selectable(row, reviewed_for_outreach)]
    if not selected:
        notice.info('Select rows to add or update, or enable Outreach for selected matches with no field changes.')
        return
    try:
        result = candidate_import.commit(store, plan, selected, actor, add_to_outreach=reviewed_for_outreach)
    except (ValueError, KeyError, OSError) as exc:
        notice.error(str(exc))
        return
    message = f"Imported candidates: {result['added']} added · {result['updated']} updated · {result['skipped']} skipped."
    if reviewed_for_outreach:
        message += f" {result['outreach_added']} added to Outreach."
        if review_count := result['outreach_excluded'] - len(result['outreach_email_conflicts']):
            message += f" {review_count} kept in the pool because contact quality needs review."
    _finish(message, email_conflicts=result['outreach_email_conflicts'])


def _file_preview(store, workspace, key):
    st.caption('Review new candidates and changes to matched candidates in one import. Blank cells keep existing values.')
    render_download('Download Excel template', candidate_import.template_xlsx(workspace),
        filename=f'{workspace}-candidate-template.xlsx',
        mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', key=key + ':template',
        help='Dark blue headers mark required fields. Enter at least one name, the organisation and a valid email.'
             + (' New candidates also need a country/region, and a graduation year if marked as graduated.'
                if workspace == 'founders' else ' New candidates also need a country/region and judge history.'),
        expected_prefix=b'PK\x03\x04')
    upload = st.file_uploader('Candidate CSV or Excel file', type=['csv', 'xlsx'], key=key + ':file')
    if upload is None:
        st.session_state.pop('candidate_import_plan', None)
        return
    digest = hashlib.sha256(upload.getvalue()).hexdigest()
    frame = candidate_import.read_upload(upload)
    # Match IDs automatically for existing exports.
    mapping = {'id': next((column for column in ('id', *candidate_import.ALIASES['id'])
                           if column in frame.columns), 'Skip column')}
    with st.expander('Match columns'):
        for field in candidate_import.fields_for(workspace):
            if field == 'id':
                continue
            choices = ['Skip column', *frame.columns]
            default = next((c for c in (field, *candidate_import.ALIASES.get(field, ())) if c in frame.columns), 'Skip column')
            if field in {'declared_focus_areas', 'declared_focus_status'}:
                # Old exports can still supply fields that are no longer shown.
                mapping[field] = default
                continue
            label = 'Name (legacy files)' if field == 'name' else candidate_import.field_label(field)
            mapping[field] = st.selectbox(label, choices, index=choices.index(default),
                key=key + ':' + digest[:10] + ':' + field)
    signature = hashlib.sha256(upload.getvalue() + json.dumps(mapping, sort_keys=True).encode()).hexdigest()
    if st.button('Prepare import preview', type='primary', key=key + ':preview'):
        records = [{**{field: raw[column] for field, column in mapping.items() if column != 'Skip column'},
                    **({'contact_type': raw['contact_type']} if 'contact_type' in raw else {})} for raw in frame.to_dict('records')]
        st.session_state['candidate_import_plan'] = {'signature': signature,
            'plan': candidate_import.preview(store, workspace, records, upload.name)}
    saved = st.session_state.get('candidate_import_plan')
    if not saved or saved['signature'] != signature:
        return
    plan = saved['plan']
    if not plan['rows']:
        st.info('The file has no candidates.')
        return plan, digest, []
    grid = import_preview_grid(plan)
    counts = ' · '.join(f'{state}: {sum(r["state"] == state for r in plan["rows"])}' for state in ('New', 'Existing', 'Conflict', 'Invalid', 'Deleted'))
    with full_screen_table(key, counts) as height:
        reviewed = st.data_editor(grid, hide_index=True, height=height,
            column_config={'First name': st.column_config.TextColumn(pinned=True), 'Last name': st.column_config.TextColumn(pinned=True)},
            disabled=['Row', 'Result', 'First name', 'Last name', 'Organisation', 'Source', 'Email', 'Changes', 'Note'],
            key=key + ':review:' + signature, alt='Candidate import preview and proposed field changes')
    selected_ids = set(reviewed.loc[reviewed['Import'], 'Row'])
    selected_rows = [row for row in plan['rows'] if row['row'] in selected_ids
                     and candidate_import.selectable(row, add_to_outreach=True)]
    to_add = sum(row['state'] == 'New' for row in selected_rows)
    to_update = sum(row['state'] == 'Existing' and bool(row['changes']) for row in selected_rows)
    unchanged = len(selected_rows) - to_add - to_update
    summary = f'{to_add:,} to add · {to_update:,} to update'
    if unchanged:
        summary += f' · {unchanged:,} with no field changes'
    st.caption(summary)
    return plan, digest, selected_rows
