"""Eligibility fields and the evidence record in the Add and Edit candidate windows.

The profile fields decide the result. Evidence is edited in a draft kept for the
open window; every run turns it into the same rows the table editor produced
(editor_evidence), so checked claims, source precision and automated checks
follow one set of rules. Evidence is only compared with the profile here.
"""
from datetime import date
import html

import pandas as pd
import streamlit as st

from .domain import norm, web_url
from .eligibility import CUTOFF_YEAR, LABELS, automatically_checked, checked, experience_label, validate_evidence
from .eligibility_profile import (GROUPS, INCONSISTENT, STATUSES as PROFILE_STATUSES, founder_result, judge_result, profile,
                                  save_edit, suggestion)
from .eligibility_ui import (FOUNDER_COLUMNS, JUDGE_COLUMNS, _eligibility_references, _frame, editor_evidence,
                             eligibility_values)
from .judge_types import JUDGE_TYPES, judge_type_label
from prism.policies.judge.config import canonical_category

DRAFTS = 'edit_eligibility_drafts'
STATUSES = {'current_student': 'Student', 'graduated': 'Graduated', 'dropped_out': 'Dropped out', 'unknown': 'Unknown'}
SCOPES = {'relevant': 'Judge category', 'total': 'Total career'}
COLORS = {'Eligible': 'green', 'Not eligible': 'red', 'Needs review': 'orange'}
EARLIEST, LATEST = date(1900, 1, 1), date(2100, 12, 31)


def discard_drafts(scope=None):
    if scope is None:
        st.session_state.pop(DRAFTS, None)
    else:
        st.session_state.get(DRAFTS, {}).pop(scope, None)


def _seed(key, value):
    """Widgets read their first value from the draft, then keep their own state."""
    if key not in st.session_state:
        st.session_state[key] = value
    return key


def _md(text):
    return ''.join('\\' + c if c in '\\`*_[]<>#|~$' else c for c in str(text))


def _settings(workspace):
    if workspace == 'founders':
        return 'founder_eligibility', FOUNDER_COLUMNS, ('reviewed',)
    return 'judge_experience', JUDGE_COLUMNS, ('ongoing', 'reviewed')


def _draft(workspace, row, scope):
    drafts = st.session_state.setdefault(DRAFTS, {})
    if scope not in drafts:
        list_key, columns, booleans = _settings(workspace)
        original = list(row.get(list_key) or [])
        items = []
        for index, item in enumerate(_frame(original, columns, booleans).to_dict('records')):
            item.update(_uid=str(index), _auto=automatically_checked(original[index]))
            if workspace == 'judges':
                stated = item['reported_years'] and not item['start_date'] and not item['end_date']
                item['_kind'] = 'stated' if stated else 'role'
            items.append(item)
        drafts[scope] = {'original': original, 'items': items, 'next': len(items), 'open': set()}
    return drafts[scope]


def _add(draft, workspace, kind='role', **values):
    _, columns, booleans = _settings(workspace)
    uid = 'n' + str(draft['next'])
    draft['next'] += 1
    # A person typing a record is confirming it; research suggestions still need a check.
    item = {**{c: False if c in booleans else '' for c in columns}, 'reviewed': True, **values,
            '_uid': uid, '_auto': False, '_new': True}
    item['_kind'] = kind
    draft['items'].append(item)
    draft['open'].add(uid)


def _drop(draft, uid):
    draft['items'] = [item for item in draft['items'] if item['_uid'] != uid]
    draft['open'].discard(uid)


def _toggle(draft, uid):
    draft['open'] ^= {uid}


def _row_problem(workspace, item):
    list_key, _, _ = _settings(workspace)
    try:
        validate_evidence(workspace, {list_key: [item]})
    except ValueError as exc:
        return str(exc)
    return None


def _untouched(item):
    """A card that was added but never filled in is not a record."""
    return bool(item.get('_new')) and not any(str(value).strip() for key, value in item.items()
        if not key.startswith('_') and key not in {'name', 'status', 'experience_scope'} and not isinstance(value, bool))


def _evidence(workspace, draft):
    _, columns, booleans = _settings(workspace)
    keys = columns if workspace == 'founders' else [*columns, '_evidence_index']
    frame = pd.DataFrame([{k: item.get(k) for k in keys} for item in draft['items'] if not _untouched(item)], columns=keys)
    return editor_evidence(draft['original'], frame, columns, booleans)


def _problems(workspace, draft, evidence):
    """Check the rows that will be saved, so a card is marked whenever it blocks saving."""
    filled = [item['_uid'] for item in draft['items'] if not _untouched(item)]
    return {uid: _row_problem(workspace, row) for uid, row in zip(filled, evidence, strict=True)}


def _date(column, label, item, field, key, *, help=None, disabled=False):
    raw = str(item.get(field) or '')
    try:
        parsed = date.fromisoformat(raw) if raw else None
        valid = parsed is None or EARLIEST <= parsed <= LATEST
    except ValueError:
        valid = False
    if not valid:
        # Keep a malformed saved value visible and editable rather than dropping it.
        item[field] = column.text_input(label, key=_seed(key + ':text', raw), help='Use YYYY-MM-DD.', disabled=disabled)
        return
    value = column.date_input(label, key=_seed(key + ':date', parsed), min_value=EARLIEST, max_value=LATEST,
                              format='YYYY-MM-DD', help=help, disabled=disabled)
    if value != parsed:
        item[field] = value.isoformat() if value else ''


def _checked_box(item, key):
    item['reviewed'] = st.checkbox('I checked this record', key=_seed(key + 'reviewed', bool(item['reviewed'])),
        help='Tick once you have confirmed this record yourself.')
    if item['_auto']:
        st.caption('Checked automatically against Crunchbase. Editing it needs your own check.')


def _evidence_fields(item, key):
    left, right = st.columns(2)
    item['source_url'] = left.text_input('Source URL (optional)', key=_seed(key + 'source_url', item['source_url']))
    item['evidence'] = right.text_input('Supporting quote (optional)', key=_seed(key + 'evidence', item['evidence']))


def _record_chip(item, problem):
    if problem:
        return 'Needs fixing', 'orange'
    if not checked(item):
        return 'Not checked', 'gray'
    if item.get('review_conflict'):
        return 'Conflicting sources', 'orange'
    return ('Source added', 'green') if web_url(item.get('source_url')) else ('No source', 'gray')


def _duration(start, end):
    if not start or not end or end < start:
        return ''
    from .eligibility import _full_months
    return experience_label(_full_months(start, end))


def _parsed(value):
    try:
        return date.fromisoformat(str(value or ''))
    except ValueError:
        return None


# Founders

def _founder_card(draft, item, index, scope, name):
    key = f'elig:{scope}:{item["_uid"]}:'
    with st.container(border=True):
        title, chip, action = st.columns([6, 4, 1], vertical_alignment='center')
        slots = (title.empty(), chip.empty())
        action.button('', icon=':material/delete:', type='tertiary', key=f'elig_drop:{scope}:{item["_uid"]}',
                      help='Remove this record', on_click=_drop, args=(draft, item['_uid']))
        left, right = st.columns(2)
        item['name'] = left.text_input('Founder', key=_seed(key + 'name', item['name']),
            placeholder=name if index == 0 else '', help='Leave blank to use the candidate’s name.' if index == 0 else None)
        item['university'] = right.text_input('University', key=_seed(key + 'university', item['university']))
        item['degree'] = left.text_input('Degree', key=_seed(key + 'degree', item['degree']), placeholder='BSc Computer Science')
        shown = item['status'] if item['status'] in STATUSES else 'unknown'
        with right:
            status = st.selectbox('Study status', list(STATUSES), format_func=STATUSES.get, key=_seed(key + 'status', shown))
        if status != shown:
            item['status'] = status
        left, right = st.columns(2)
        _date(left, 'Start date', item, 'start_date', key + 'start_date')
        if status == 'current_student':
            item['graduation_year'] = right.text_input('Expected graduation year (optional)',
                                                       key=_seed(key + 'graduation_year', item['graduation_year']))
        elif status == 'dropped_out':
            _date(right, 'Dropout date', item, 'dropout_date', key + 'dropout_date')
        else:
            _date(right, 'Graduation date', item, 'graduation_date', key + 'graduation_date')
            item['graduation_year'] = left.text_input('Graduation year', key=_seed(key + 'graduation_year', item['graduation_year']),
                help='Use only when the exact date is unknown.')
        if item['student_event_year']:
            st.caption(f'Earlier records list a student year of {item["student_event_year"]}. It is kept for reference only.')
        _evidence_fields(item, key)
        _checked_box(item, key)
    return slots


def _founders(row, draft, scope, name):
    slots = {index: _founder_card(draft, item, index, scope, name) for index, item in enumerate(draft['items'])}
    if not draft['items']:
        st.caption('No education recorded yet.')
    known = {norm(item['name']) for item in draft['items']} | {norm(name)}
    for finding in row.get('founder_relationships') or []:
        if not finding.get('name') or norm(finding['name']) in known:
            continue
        with st.container(horizontal=True, vertical_alignment='center', border=True):
            st.markdown(f':material/auto_awesome: Research found **{_md(finding["name"])}** as a founder.', width='stretch')
            st.button('Add record', icon=':material/person_add:', key=f'elig_suggest:{scope}:{norm(finding["name"])}',
                      on_click=_add, args=(draft, 'founders'),
                      kwargs={'name': finding['name'], 'source_url': finding.get('source_url') or '',
                              'evidence': finding.get('evidence') or '', 'status': 'unknown', 'reviewed': False})
    st.button('Add education', icon=':material/add:', key=f'elig_add:{scope}', on_click=_add, args=(draft, 'founders'),
              kwargs={'status': 'graduated'})
    return slots


def _fill_founders(slots, draft, name, problems):
    for index, (title, chip) in slots.items():
        person = draft['items'][index]
        founder = str(person.get('name') or '').strip() or name
        problem = problems.get(person['_uid'])
        headline = ' · '.join(_md(person[key]) for key in ('degree', 'university') if person.get(key)) or 'New education record'
        start = _parsed(person.get('start_date'))
        end = _parsed(person.get('graduation_date') or person.get('dropout_date'))
        finish = 'now' if person.get('status') == 'current_student' else str(end or person.get('graduation_year') or '?')
        detail = [_md(founder), STATUSES.get(person.get('status'), 'Unknown')]
        if start or finish not in {'?', 'now'}:
            detail.append(f'{start} to {finish}' if start else finish)
        if length := _duration(start, date.today() if finish == 'now' else end):
            detail.append(length)
        title.markdown(f'**{headline}**  \n' + (f':orange[{_md(problem)}]' if problem else f':gray[{" · ".join(part for part in detail if part)}]'))
        text, color = ('Not filled in', 'gray') if _untouched(person) else _record_chip(person, problem)
        chip.badge(text, color=color, width='stretch')


# Judges

def _role_fields(item, key):
    left, right = st.columns(2)
    item['role'] = left.text_input('Job role', key=_seed(key + 'role', item['role']))
    item['organization'] = right.text_input('Organisation', key=_seed(key + 'organization', item['organization']))
    options = ['', *JUDGE_TYPES]
    shown = item['category'] if item['category'] in options else ''
    category = left.selectbox('Role category', options, format_func=lambda v: JUDGE_TYPES.get(v, 'Other professional role'),
                              key=_seed(key + 'category', shown), help='Choose the judge category this role counts toward.')
    if category != shown:
        item['category'] = category
    start, end, ongoing = st.columns([2, 2, 1], vertical_alignment='bottom')
    item['ongoing'] = ongoing.checkbox('Ongoing', key=_seed(key + 'ongoing', bool(item['ongoing'])))
    _date(start, 'Start date', item, 'start_date', key + 'start_date')
    _date(end, 'End date', item, 'end_date', key + 'end_date', disabled=item['ongoing'])
    if item['reported_years']:
        item['reported_years'] = left.text_input('Stated experience (years)', key=_seed(key + 'reported_years', item['reported_years']))
    if item['date_notes']:
        st.caption('Date notes: ' + item['date_notes'])
    _evidence_fields(item, key)
    _checked_box(item, key)


def _stated_fields(item, key):
    left, right = st.columns(2)
    item['role'] = left.text_input('Role or description', key=_seed(key + 'role', item['role']),
                                   placeholder='Over 20 years in venture capital')
    raw = str(item['reported_years'])
    if raw == '' or raw.isdigit() and int(raw) <= 100:
        parsed = int(raw) if raw else None
        years = right.number_input('Years of experience', min_value=0, max_value=100, step=1,
                                   key=_seed(key + 'reported_years', parsed))
        if years != parsed:
            item['reported_years'] = '' if years is None else str(int(years))
    else:
        item['reported_years'] = right.text_input('Years of experience', key=_seed(key + 'reported_years:text', raw),
                                                  help='Enter completed whole years, from 0 to 100.')
    shown = item['experience_scope'] or (None if item.get('_new') else 'relevant')
    scope = left.segmented_control('Counts toward', list(SCOPES), format_func=SCOPES.get, key=_seed(key + 'scope', shown),
        help='Judge category covers years in the selected category. Total career covers all professional work.')
    if scope != shown:
        item['experience_scope'] = scope or ''
    if (scope or 'relevant') == 'relevant':
        options = ['', *JUDGE_TYPES]
        current = item['category'] if item['category'] in options else ''
        category = right.selectbox('Role category', options, format_func=lambda v: JUDGE_TYPES.get(v, 'Choose a category'),
                                   key=_seed(key + 'category', current))
        if category != current:
            item['category'] = category
    _date(left, 'Stated as of (optional)', item, 'evidence_as_of', key + 'evidence_as_of',
          help='When the source made this statement.')
    _evidence_fields(item, key)
    _checked_box(item, key)


def _judge_row(draft, item, scope):
    uid = item['_uid']
    key = f'elig:{scope}:{uid}:'
    is_open = uid in draft['open']
    with st.container(border=True):
        title, chip, actions = st.columns([6, 3, 2], vertical_alignment='center')
        slots = (title.empty(), chip.empty())
        with actions.container(horizontal=True, horizontal_alignment='right', gap='small'):
            st.button('', icon=':material/expand_less:' if is_open else ':material/edit:', type='tertiary',
                      key=f'elig_open:{scope}:{uid}', help='Close' if is_open else 'Edit', on_click=_toggle, args=(draft, uid))
            st.button('', icon=':material/delete:', type='tertiary', key=f'elig_drop:{scope}:{uid}', help='Remove',
                      on_click=_drop, args=(draft, uid))
        if is_open:
            (_stated_fields if item['_kind'] == 'stated' else _role_fields)(item, key)
    return slots


def _span(role, today):
    try:
        start = date.fromisoformat(str(role.get('start_date') or ''))
        end = today if role.get('ongoing') is True else date.fromisoformat(str(role.get('end_date') or ''))
    except ValueError:
        return None
    return (start, min(end, today)) if start <= end and start <= today else None


def _fill_judges(slots, draft, problems):
    for index, (title, chip) in slots.items():
        item = draft['items'][index]
        if item['_kind'] == 'stated':
            years = item.get('reported_years')
            headline = _md(item.get('role') or 'Stated experience')
            detail = (f'{years} years' if years not in (None, '') else 'Years not entered') + ' · ' + \
                SCOPES.get(item.get('experience_scope') or ('' if item.get('_new') else 'relevant'), 'Scope not chosen')
        else:
            headline = _md(item.get('role') or 'New job') + (f' · {_md(item["organization"])}' if item.get('organization') else '')
            start, end = item.get('start_date') or '?', 'now' if item.get('ongoing') else item.get('end_date') or '?'
            label = JUDGE_TYPES.get(canonical_category(item.get('category')), 'Other professional role')
            detail = f'{_md(label)} · {start} to {end}'
            if span := _span(item, date.today()):
                detail += ' · ' + _duration(*span)
        problem = problems.get(item['_uid'])
        title.markdown(f'**{headline}**  \n' + (f':orange[{_md(problem)}]' if problem else f':gray[{detail}]'))
        text, color = ('Not filled in', 'gray') if _untouched(item) else _record_chip(item, problem)
        chip.badge(text, color=color, width='stretch')


def _timeline(slot, evidence, category):
    today = date.today()
    spans = [(span, role) for role in evidence if checked(role) and (span := _span(role, today))]
    if not spans:
        slot.caption('Checked roles with start and end dates appear here as a timeline.')
        return
    first = min(start for (start, _), _ in spans)
    days = max((today - first).days, 1)
    rows = []
    for (start, end), role in sorted(spans, key=lambda pair: pair[0][0]):
        left = 100 * (start - first).days / days
        width = max(100 * (end - start).days / days, 1.5)
        relevant = category in JUDGE_TYPES and canonical_category(role.get('category')) == category
        label = html.escape(' · '.join(str(part) for part in (role.get('role'), role.get('organization')) if part) or 'Role')
        rows.append(f'<div class="elig-tl-row"><span class="elig-tl-label" title="{label}">{label}</span>'
                    f'<span class="elig-tl-track"><span class="elig-tl-bar{" relevant" if relevant else ""}" '
                    f'style="left:{left:.1f}%;width:{min(width, 100 - left):.1f}%"></span></span></div>')
    slot.markdown(f'<div class="elig-timeline">{"".join(rows)}<div class="elig-tl-axis"><span>{first.year}</span>'
                  f'<span>Today</span></div></div>', unsafe_allow_html=True)
    slot.caption('Green roles count toward the judge category. Overlapping roles count once.')


def _judges(draft, scope, category):
    timeline, slots = st.container(), {}
    for kind, heading, empty in (('role', 'Work experience', 'No jobs recorded yet.'),
                                 ('stated', 'Stated experience', 'Use this for statements such as “20 years in finance”.')):
        st.markdown(f'**{heading}**')
        shown = [(index, item) for index, item in enumerate(draft['items']) if item['_kind'] == kind]
        for index, item in shown:
            slots[index] = _judge_row(draft, item, scope)
        if not shown:
            st.caption(empty)
        st.button('Add job' if kind == 'role' else 'Add stated experience', icon=':material/add:',
                  key=f'elig_add:{scope}:{kind}', on_click=_add, args=(draft, 'judges', kind))
    return slots, timeline


def _category_key(scope):
    return 'eligibility_category:' + scope


def _saved_category(row):
    saved = canonical_category(row.get('judge_category'))
    return saved if saved in JUDGE_TYPES else 'unclassified'


def evidence_editor(workspace, row, *, name, widget_scope):
    """Render the evidence record. Returns its rows and any problem that blocks saving."""
    draft = _draft(workspace, row, widget_scope)
    st.caption('Records that support the profile. They don’t change the result.')
    compare = st.container(key='elig_compare_evidence')
    if workspace == 'founders':
        st.markdown('**Education**')
        slots = _founders(row, draft, widget_scope, name)
        evidence = [{**item, 'name': item['name'] if str(item.get('name') or '').strip() else name}
                    for item in _evidence(workspace, draft)]
        problems = _problems(workspace, draft, evidence)
        _fill_founders(slots, draft, name, problems)
    else:
        # The category is chosen in the profile, which is drawn after the records.
        category = st.session_state.get(_category_key(widget_scope), _saved_category(row))
        slots, timeline = _judges(draft, widget_scope, category)
        evidence = _evidence(workspace, draft)
        problems = _problems(workspace, draft, evidence)
        _fill_judges(slots, draft, problems)
        if draft['items']:
            _timeline(timeline, evidence, category)
    _eligibility_references(row, draft['original'], expanded=False)
    problem = None
    if any(item['_kind'] == 'stated' and item.get('_new') and not item['experience_scope'] and item['reported_years']
           for item in draft['items'] if workspace == 'judges'):
        problem = 'Choose what each stated experience counts toward: judge category or total career.'
    problem = problem or next((found for found in problems.values() if found), None)
    return evidence, problem, compare


RECORDS_TAB = 'Eligibility records'


def _field_key(scope, field):
    return f'profile:{field}:{scope}'


def _apply(scope, values):
    for field, value in values.items():
        if field in ('declared_graduation', 'reported_experience_years', 'reported_total_experience_years'):
            value = int(value) if value else None
        st.session_state[_field_key(scope, field)] = value or (0 if value == 0 else None)


def _compare(slots, workspace, evidence, values, *, name, category, scope):
    found = suggestion(workspace, evidence, name=name, founder=values.get('eligibility_founder', ''), category=category)
    unchecked = sum(not checked(item) for item in evidence)
    for place, slot in slots.items():
        with slot:
            if not found:
                if place == 'profile':
                    continue
                st.caption('No checked records to compare with the profile yet.')
            elif all(value == str(values.get(field) or '') for field, value in found[0].items()):
                st.caption(f':green[:material/check:] The profile matches the records: {_md(found[1])}.')
            else:
                with st.container(horizontal=True, vertical_alignment='center', gap='small'):
                    st.markdown(f':small[Records show {_md(found[1])}.]', width='stretch')
                    st.button('Use these values', key=f'elig_use:{place}:{scope}', on_click=_apply, args=(scope, found[0]))
            if unchecked and place == 'evidence':
                st.caption(f'{unchecked} unchecked record{"s aren’t" if unchecked > 1 else " isn’t"} counted.')


def _founder_fields(row, shown, evidence, scope, name):
    values = dict(shown)
    left, right = st.columns(2)
    field = 'student_status'
    values[field] = left.selectbox('Student status', list(PROFILE_STATUSES), format_func=PROFILE_STATUSES.get, index=None,
        placeholder='Choose one', key=_seed(_field_key(scope, field), shown[field] or None),
        help='Choose Current student only for someone studying full-time on 31 March 2027.') or ''
    field = 'declared_graduation'
    if values['student_status'] == 'graduated':
        year = shown[field] if shown[field].isdigit() and 1900 <= int(shown[field]) <= date.today().year else ''
        chosen = right.number_input('Graduation year *', min_value=1900, max_value=date.today().year, step=1, format='%d',
            placeholder='e.g. 2025', key=_seed(_field_key(scope, field), int(year) if year else None))
        values[field] = str(chosen) if chosen else ''
    else:
        values[field] = ''
    field = 'graduated_after_cutoff'
    if values['declared_graduation'] == str(CUTOFF_YEAR):
        values[field] = st.segmented_control('Graduated on or after 31 March 2022? *', ['yes', 'no'],
            format_func={'yes': 'Yes', 'no': 'No'}.get, key=_seed(_field_key(scope, field), shown[field] or None)) or ''
    else:
        values[field] = ''
    field = 'eligibility_founder'
    people = {norm(person): str(person).strip() for person in (shown[field], *(item.get('name') for item in evidence),
              *(item.get('name') for item in row.get('founder_relationships') or [])) if str(person or '').strip()}
    people.pop(norm(name), None)
    if people:
        options = ['', *people.values()]
        key = _field_key(scope, field)
        if st.session_state.get(key) not in options:
            st.session_state.pop(key, None)
        values[field] = st.selectbox('These details are for', options, key=_seed(key, shown[field]),
            format_func=lambda person: person or f'{name or "This candidate"} (candidate)',
            help='One founder is enough to qualify the startup. Choose a co-founder if their studies meet the rule.')
    else:
        values[field] = ''
    return values


def _judge_fields(row, shown, scope, category_slot=None):
    categories = {'unclassified': 'Not classified', **JUDGE_TYPES}
    key = _category_key(scope)
    with category_slot or st.container():
        selected = st.selectbox('Judge category', list(categories), format_func=categories.get, key=_seed(key, _saved_category(row)))
        suggested = list(dict.fromkeys(canonical_category(s.get('category')) for s in row.get('category_suggestions') or []))
        for category in [c for c in suggested if c in JUDGE_TYPES and c != selected][:3]:
            with st.container(horizontal=True, vertical_alignment='center', border=True):
                st.markdown(f':material/auto_awesome: Research suggests **{_md(judge_type_label(category, category))}**.', width='stretch')
                st.button('Use category', key=f'elig_category:{scope}:{category}',
                          on_click=lambda c=category: st.session_state.__setitem__(key, c))
    values = {}
    for column, (group, (field,)), label, example in zip(st.columns(2), GROUPS['judges'].items(),
            ('Relevant experience (years)', 'Total experience (years)'), ('e.g. 3', 'e.g. 15')):
        years = column.number_input(label, min_value=0, max_value=100, step=1, placeholder=example,
            key=_seed(_field_key(scope, field), int(shown[field]) if shown[field] else None),
            help='Whole years in the chosen judge category. At least 3 are needed.' if group == 'relevant'
                 else 'Whole years across all professional work. At least 15 are needed.')
        values[field] = '' if years is None else str(int(years))
    return values, selected


def profile_fields(workspace, row, evidence, *, name, widget_scope, category_slot=None):
    """Render the eligibility group of a candidate window.

    `category_slot` places the judge category elsewhere on the form.
    Returns its values, the judge category, the title line for the result, and where to compare records.
    """
    shown = profile(workspace, row)
    title = st.container(horizontal=True, vertical_alignment='center', gap='small', key='elig_title')
    title.markdown('**Eligibility**', width='content')
    if workspace == 'founders':
        values, category = _founder_fields(row, shown, evidence, widget_scope, name), ''
    else:
        values, category = _judge_fields(row, shown, widget_scope, category_slot)
    return values, category, title, st.container(key='elig_compare_profile')


def show_result(title, workspace, row, evidence, values, category, compare, *, name, scope, problem=None):
    """Fill both comparisons, and the result beside the title if given. Returns any problem that blocks saving."""
    problem = f'Fix a record in {RECORDS_TAB}: {problem}' if problem else None
    if workspace == 'judges':
        relevant, total = values['reported_experience_years'], values['reported_total_experience_years']
        if relevant and total and int(relevant) > int(total):
            problem = INCONSISTENT
        status, reason = judge_result(values, category)
    else:
        status, reason = founder_result(values, name)
    if title is not None:
        with title:
            st.badge(LABELS[status], color=COLORS[LABELS[status]])
            st.markdown(f':small[:orange[:material/warning: {_md(problem)}]]' if problem else f':small[{_md(reason)}]', width='content')
            saved = row.get('eligibility_label')
            if saved and saved != LABELS[status]:
                st.caption(f'Saved as {saved}', width='content')
    _compare(compare, workspace, evidence, values, name=name, category=category, scope=scope)
    return problem


def eligibility_updates(workspace, row, updated, evidence, values, category, *, name):
    """Combine the evidence record and profile fields into the candidate being saved."""
    if workspace == 'founders':
        record = {'founder_eligibility': evidence, 'founder_roster_complete': bool(row.get('founder_roster_complete'))}
    else:
        original = row.get('judge_experience') or []
        same_history = evidence == [{**role, 'reviewed': bool(role.get('reviewed'))} for role in original]
        record = {'judge_category': category, 'judge_category_reviewed': True, 'judge_experience': evidence,
                  'judge_history_complete': same_history and category == _saved_category(row) and bool(row.get('judge_history_complete')),
                  'judge_total_history_complete': same_history and bool(row.get('judge_total_history_complete'))}
    record = eligibility_values(workspace, record, name, previous_name=row.get('name'))
    return save_edit(workspace, row, {**updated, **record}, values)
