"""Native evidence editors used inside the candidate edit form."""
import pandas as pd
import streamlit as st

from .domain import norm, web_url
from .eligibility import assess, automatically_checked, reported_experience_label, validate_evidence, whole_experience_years
from .judge_types import JUDGE_TYPES, judge_type_label
from prism.policies.judge.config import canonical_category

FOUNDER_COLUMNS = ['name', 'university', 'status', 'graduation_year', 'graduation_date', 'dropout_date', 'student_event_year',
                   'study_mode', 'student_reference_date', 'degree', 'start_date', 'source_url', 'evidence', 'reviewed']
JUDGE_COLUMNS = ['category', 'role', 'organization', 'start_date', 'end_date', 'ongoing', 'reported_years', 'experience_scope',
                 'evidence_as_of', 'date_notes', 'source_url', 'evidence', 'reviewed']

def _frame(items, columns, booleans=()):
    frame = pd.DataFrame([{key: item.get(key, False if key in booleans else '') for key in columns}
                          for item in items], columns=columns)
    for key in columns:
        frame[key] = frame[key].fillna(False).astype(bool) if key in booleans else frame[key].fillna('').astype(str)
    if 'category' in columns:
        frame['category'] = frame['category'].map(canonical_category)
    if 'reported_years' in columns:
        frame['reported_years'] = frame['reported_years'].map(lambda value: reported_experience_label(value, whole_years=True))
        # Keep the original claim tied to its display row when two durations round to the same year.
        frame['_evidence_index'] = pd.Series((str(index) for index in frame.index), index=frame.index, dtype='string')
    return frame


def editor_evidence(original, edited, columns, booleans=()):
    """Keep source precision and checks on unchanged rows; invalidate edited claims."""
    visible = _frame(original, columns, booleans).to_dict('records')
    remaining = list(zip(original, visible))
    has_duration = 'reported_years' in columns
    indexed = {shown['_evidence_index']: (source, shown) for source, shown in remaining} if has_duration else {}
    result = []
    for row in edited.to_dict('records'):
        evidence_index = row.pop('_evidence_index', None)
        if not isinstance(evidence_index, str):
            evidence_index = None
        match = next((i for i, (_, old) in enumerate(remaining)
                      if (not has_duration or evidence_index == old['_evidence_index'])
                      and all(row.get(k) == old.get(k) for k in columns if k != 'reviewed')), None)
        if match is None:
            if has_duration:
                prior = indexed.get(evidence_index)
                duration = row.get('reported_years')
                if prior and duration == prior[1]['reported_years']:
                    row['reported_years'] = prior[0].get('reported_years', '')
                elif duration is not None:
                    row['reported_years'] = reported_experience_label(duration, whole_years=True)
            row['review_basis'] = 'candidate_edit'
            result.append(row)
        else:
            source, _ = remaining.pop(match)
            saved = {**source, 'reviewed': bool(row.get('reviewed'))}
            if saved['reviewed'] and (not source.get('reviewed') or not source.get('review_basis')) and not automatically_checked(saved):
                saved['review_basis'] = 'candidate_edit'
            result.append(saved)
    return result


def _eligibility_references(row, evidence_rows, *, expanded):
    if latest := row.get('profile_enrichment_summary'):
        with st.expander('Profile enrichment findings', expanded=expanded):
            st.caption(latest.get('at', '') + ' · ' + latest.get('outcome', ''))
            for conflict in latest.get('conflicts', []):
                st.write(conflict)
            for finding in row.get('profile_findings', []):
                st.write(finding['field'].replace('_', ' ').capitalize() + ': ' + str(finding['value']))
                st.caption(finding.get('evidence', ''))
                if web_url(finding.get('source_url')):
                    st.link_button('Profile source', finding['source_url'])
            for finding in row.get('founder_relationships', []):
                st.write('Founder: ' + finding['name'])
                st.caption(finding.get('evidence', ''))
                if web_url(finding.get('source_url')):
                    st.link_button('Founder identity source', finding['source_url'])
            for finding in row.get('category_suggestions', []):
                st.write('Suggested judge category: ' + judge_type_label(finding['category'], finding['category']))
                st.caption(finding.get('evidence', ''))
                if web_url(finding.get('source_url')):
                    st.link_button('Category source', finding['source_url'])
    saved_sources = {web_url(item.get('source_url')): item.get('name') or item.get('role') or 'Evidence source'
                     for item in evidence_rows if web_url(item.get('source_url'))}
    if saved_sources:
        with st.expander('Saved evidence sources', expanded=expanded):
            for url, label in saved_sources.items():
                st.link_button(str(label), url)


def eligibility_fields(workspace, row, *, status_label=None, status_reason=None, widget_scope=None,
                       expand_references=False):
    current = assess(workspace, row)
    label = status_label or current['eligibility_label']
    with st.container(horizontal=True, vertical_alignment='center'):
        st.markdown('**Saved eligibility for 2027**')
        st.badge(label, color={'Eligible': 'green', 'Not eligible': 'red', 'Needs review': 'orange'}.get(label, 'blue'))
    if status_reason is not None or workspace == 'founders':
        st.caption(status_reason if status_reason is not None else current['eligibility_reason'])
    scope = widget_scope or workspace + ':' + row['id']
    evidence_rows = row.get('founder_eligibility' if workspace == 'founders' else 'judge_experience') or []
    if workspace == 'founders':
        st.markdown('**Founder and co-founder evidence**')
        st.caption('Enter the study status or graduation date and tick Reviewed. Leave the first founder name blank to use the candidate’s name. For current students, confirm full-time enrolment on 31 March 2027.')
        columns = FOUNDER_COLUMNS
        edited = st.data_editor(_frame(evidence_rows, columns, ('reviewed',)),
            num_rows='dynamic', hide_index=True, key='eligibility_founders:' + scope,
            alt='Founder student and graduation evidence; add a row for each founder',
            column_order=['name', 'status', 'graduation_year', 'reviewed', 'university', 'graduation_date',
                          'study_mode', 'student_reference_date', 'source_url', 'evidence', 'dropout_date'],
            column_config={
                'name': st.column_config.TextColumn('Founder', pinned=True), 'university': 'Institution',
                'status': st.column_config.SelectboxColumn('Study status', options=['unknown', 'current_student', 'graduated', 'dropped_out'],
                    format_func=lambda value: value.replace('_', ' ').capitalize()),
                'graduation_year': st.column_config.TextColumn('Graduation year',
                    help='For 2022 graduates, record the exact date when available.'),
                'graduation_date': 'Graduation date (YYYY-MM-DD)',
                'dropout_date': 'Dropout date (YYYY-MM-DD)',
                'student_event_year': st.column_config.TextColumn('Legacy student year (reference only)', disabled=True),
                'study_mode': st.column_config.SelectboxColumn('Study mode', options=['unknown', 'full_time', 'part_time']),
                'student_reference_date': 'Enrolment confirmed as of (YYYY-MM-DD)', 'source_url': 'Source URL (optional)',
                'evidence': 'Supporting quote (optional)', 'reviewed': st.column_config.CheckboxColumn('Reviewed', default=False,
                    help='Tick for evidence you checked. Automatically checked evidence already counts.')})
        _eligibility_references(row, evidence_rows, expanded=expand_references)
        return {'founder_eligibility': editor_evidence(evidence_rows, edited, columns, ('reviewed',)),
                'founder_roster_complete': bool(row.get('founder_roster_complete'))}
    categories = {'unclassified': 'Not classified', **JUDGE_TYPES}
    category = canonical_category(row.get('judge_category')) or 'unclassified'
    selected = st.selectbox('Judge category', list(categories),
        index=list(categories).index(category) if category in categories else 0,
        format_func=categories.get, key='eligibility_category:' + scope)
    relevant, total = st.columns(2)
    relevant.metric('Checked relevant experience (years)', whole_experience_years(current['relevant_experience_months']),
                    help='Time worked in the selected judge category.')
    total.metric('Checked total experience (years)', whole_experience_years(current['total_experience_months']),
                 help='Time worked across all professional roles. Overlapping roles count once.')
    st.caption('Judges need at least 3 years in their category and 15 years of total working experience.')
    st.markdown('**Career evidence**')
    st.caption('Enter role dates or experience in whole years and tick Reviewed. Choose a role category for experience that counts toward the 3-year requirement.')
    columns = JUDGE_COLUMNS
    edited = st.data_editor(_frame(evidence_rows, columns, ('ongoing', 'reviewed')),
        num_rows='dynamic', hide_index=True, height='content', key='eligibility_judges:' + scope,
        alt='Documented judge roles with relevant category, dates and source evidence',
        column_order=['role', 'category', 'reviewed', 'start_date', 'end_date', 'ongoing', 'reported_years',
                      'experience_scope', 'evidence_as_of', 'source_url', 'evidence', 'organization', 'date_notes'],
        column_config={
            'category': st.column_config.SelectboxColumn('Role category', options=['', *JUDGE_TYPES], format_func=lambda v: JUDGE_TYPES.get(v, 'Other professional role')),
            'role': 'Job role', 'organization': 'Organisation', 'start_date': 'Start date (YYYY-MM-DD)',
            'end_date': 'End date (YYYY-MM-DD)', 'ongoing': st.column_config.CheckboxColumn('Ongoing', default=False),
            '_evidence_index': None,
            'reported_years': st.column_config.TextColumn('Stated experience (years)',
                validate=r'^(?:[0-9]{1,2}|100)$', help='Enter completed whole years, from 0 to 100.'),
            'evidence_as_of': 'Evidence date (optional)', 'date_notes': 'Date notes',
            'experience_scope': st.column_config.SelectboxColumn('Experience scope', options=['', 'relevant', 'total'],
                help='Relevant covers the role category. Total covers all professional work. A blank value is treated as relevant.'),
            'source_url': 'Source URL (optional)', 'evidence': 'Supporting quote (optional)',
            'reviewed': st.column_config.CheckboxColumn('Reviewed', default=False,
                help='Tick for evidence you checked. Automatically checked evidence already counts.')})
    experience = editor_evidence(evidence_rows, edited, columns, ('ongoing', 'reviewed'))
    same_history = experience == [{**role, 'reviewed': bool(role.get('reviewed'))} for role in evidence_rows]
    _eligibility_references(row, evidence_rows, expanded=expand_references)
    return {'judge_category': selected, 'judge_category_reviewed': True,
            'judge_experience': experience,
            'judge_history_complete': same_history and selected == category and bool(row.get('judge_history_complete')),
            'judge_total_history_complete': same_history and bool(row.get('judge_total_history_complete'))}


def eligibility_values(workspace, values, name, *, previous_name=None):
    result = dict(values)
    list_key = 'founder_eligibility' if workspace == 'founders' else 'judge_experience'
    booleans = {'reviewed', 'ongoing'}
    result[list_key] = [dict(item) if automatically_checked(item) else
                       {k: bool(v) if k in booleans else ('' if v is None or pd.isna(v) else str(v).strip())
                         for k, v in item.items()} for item in result[list_key]
                        if any(str(v).strip() for k, v in item.items()
                               if k not in booleans and k != 'review_basis' and v is not None)]
    if workspace == 'founders':
        if result[list_key] and not result[list_key][0].get('name'):
            result[list_key][0]['name'] = name
        if previous_name and previous_name != name:
            for person in result[list_key]:
                if norm(person.get('name')) == norm(previous_name) and not automatically_checked(person):
                    person['name'] = name
        own = [p for p in result[list_key] if norm(p.get('name')) == norm(name)]
        if len(own) == 1:
            person = own[0]
            result.update(founder_status=person.get('status') or 'unknown', university=person.get('university') or '',
                graduation_year=person.get('graduation_year') or '', graduation_date=person.get('graduation_date') or '',
                eligibility_evidence=person.get('evidence') or '')
        elif not own:
            result.update(founder_status='unknown', university='', graduation_year='', graduation_date='', eligibility_evidence='')
    validate_evidence(workspace, result)
    return result
