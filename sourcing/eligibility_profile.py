"""Eligibility fields in a candidate's profile, and how they relate to evidence.

The profile decides the result. A value someone typed or imported always wins.
Until then the fields follow checked evidence, so research can fill a blank
profile. Edits made in the evidence record never move the result on their own:
saving them holds the shown values until new evidence arrives from research.
"""
from __future__ import annotations

from datetime import date
import hashlib
import json

from prism.policies.judge.config import JUDGE_CATEGORIES, canonical_category

from .domain import norm

STATUSES = {'current_student': 'Current student', 'graduated': 'Graduated', 'dropped_out': 'Dropped out'}
BASIS, DIGEST = 'eligibility_profile_basis', 'eligibility_profile_digest'
TYPED = {'import', 'edit'}
GROUPS = {'founders': {'founder': ('student_status', 'declared_graduation', 'graduated_after_cutoff', 'eligibility_founder')},
          'judges': {'relevant': ('reported_experience_years',), 'total': ('reported_total_experience_years',)}}
EVIDENCE = {'founders': 'founder_eligibility', 'judges': 'judge_experience'}
PROFILE_FIELDS = (*(field for groups in GROUPS.values() for fields in groups.values() for field in fields), BASIS, DIGEST)
YEARS_NEEDED = {'relevant': 3, 'total': 15}
INCONSISTENT = 'Relevant experience can’t be more than total experience.'


def evidence_digest(row):
    """Identify the saved records, ignoring blanks and who confirmed them."""
    records = [sorted((key, str(value).strip()) for key, value in item.items()
                      if key != 'review_basis' and value not in (None, '', False))
               for field in EVIDENCE.values() for item in row.get(field) or []]
    return hashlib.sha256(json.dumps(records, default=str).encode()).hexdigest()


def is_recorded(row, group):
    basis = (row.get(BASIS) or {}).get(group)
    if basis == 'held':
        return row.get(DIGEST) == evidence_digest(row)
    return basis in TYPED


def _recorded(workspace, row, group):
    return {field: str(row.get(field) or '') for field in GROUPS[workspace][group]}


def _graduation(person):
    """Year and cutoff answer recorded for one founder. An unclear 2022 stays unanswered."""
    from .eligibility import CUTOFF_YEAR, GRADUATION_CUTOFF
    exact = str(person.get('graduation_date') or '')
    try:
        known = date.fromisoformat(exact) if exact else date.fromisoformat(person.get('graduation_window_start') or '')
        end = known if exact else date.fromisoformat(person.get('graduation_window_end') or '')
    except ValueError:
        return str(person.get('graduation_year') or ''), ''
    if end.year != CUTOFF_YEAR:
        return str(end.year), ''
    return str(end.year), 'yes' if known >= GRADUATION_CUTOFF else 'no' if end < GRADUATION_CUTOFF else ''


def _founder_values(row, person):
    other = str(person.get('name') or '').strip()
    student = person.get('status') == 'current_student'
    year, after = ('', '') if student else _graduation(person)
    return {'student_status': 'current_student' if student else 'graduated', 'declared_graduation': year,
            'graduated_after_cutoff': after, 'eligibility_founder': '' if norm(other) == norm(row.get('name')) else other}


def derived(workspace, row, *, today=None):
    """Profile values that checked evidence settles. Inconclusive evidence leaves them blank."""
    from .eligibility import _experience, evidence_assessment
    if workspace == 'founders':
        blank = dict.fromkeys(GROUPS['founders']['founder'], '')
        status, _ = evidence_assessment(row, today=today)
        members = row.get('founder_eligibility') or []
        if status == 'qualified':
            person = next(p for p in members if evidence_assessment({'founder_eligibility': [p]}, today=today)[0] == 'qualified')
            return _founder_values(row, person)
        if status == 'not_qualified':
            return _founder_values(row, next((p for p in members if norm(p.get('name')) == norm(row.get('name'))), members[0]))
        return blank
    values = {}
    for group, (field,) in GROUPS['judges'].items():
        status, months = _experience(row, total=group == 'total', today=today)
        if group == 'relevant' and canonical_category(row.get('judge_category')) not in JUDGE_CATEGORIES:
            status = 'review'
        values[field] = '' if status == 'review' else str(months // 12)
    return values


def profile(workspace, row, *, today=None):
    """Values shown in the profile: recorded ones first, otherwise settled by checked evidence."""
    values, evidence = {}, None
    for group, fields in GROUPS[workspace].items():
        if is_recorded(row, group):
            values.update(_recorded(workspace, row, group))
        else:
            evidence = derived(workspace, row, today=today) if evidence is None else evidence
            values.update({field: evidence[field] for field in fields})
    return values


def missing_study(values, *, cutoff=True):
    """Details still needed once a founder is marked as graduated. Student status itself is optional."""
    from .eligibility import CUTOFF_YEAR
    status, year = values.get('student_status'), str(values.get('declared_graduation') or '')
    if status != 'graduated':
        return []
    if not valid_year(year):
        return ['declared_graduation']
    return ['graduated_after_cutoff'] if cutoff and int(year) == CUTOFF_YEAR and not values.get('graduated_after_cutoff') else []


def founder_result(values, name='', *, today=None):
    """Apply the 2027 founder rule to the profile fields."""
    from .eligibility import CUTOFF_YEAR
    status, year = values.get('student_status'), str(values.get('declared_graduation') or '')
    who = (values.get('eligibility_founder') or name or 'Founder') + ': '
    if status == 'current_student':
        return 'qualified', who + 'full-time student on 31 March 2027.'
    if status == 'dropped_out':
        return 'review', who + 'the organisers decide dropout cases.'
    if status != 'graduated':
        return 'review', 'Add a student status.'
    if not year:
        return 'review', 'Add a graduation year.'
    if not year.isdigit() or not 1900 <= int(year) <= (today or date.today()).year:
        return 'review', 'Check the graduation year.'
    if int(year) == CUTOFF_YEAR:
        return {'yes': ('qualified', who + 'graduated on or after 31 March 2022.'),
                'no': ('not_qualified', who + 'graduated before 31 March 2022.')}.get(
                    values.get('graduated_after_cutoff'), ('review', 'Confirm if graduation was on or after 31 March 2022.'))
    if int(year) > CUTOFF_YEAR:
        return 'qualified', who + f'graduated in {year}, after the 31 March 2022 cutoff.'
    return 'not_qualified', who + f'graduated in {year}, before the 31 March 2022 cutoff.'


def judge_result(values, category):
    """Short result for the candidate windows; judge_criteria keeps the detailed wording."""
    years = {group: values.get(field) for group, (field,) in GROUPS['judges'].items()}
    low = [group for group, value in years.items() if value not in (None, '') and int(value) < YEARS_NEEDED[group]
           and (group == 'total' or canonical_category(category) in JUDGE_CATEGORIES)]
    if low:
        parts = [f'{group} experience is under {YEARS_NEEDED[group]} years' for group in low]
        return 'not_qualified', ' and '.join(parts).capitalize() + '.'
    missing = [] if canonical_category(category) in JUDGE_CATEGORIES else ['judge category']
    missing += [f'{group} experience' for group, value in years.items() if value in (None, '')]
    if missing:
        return 'review', 'Add ' + ', '.join(missing) + '.'
    return 'qualified', f'{years["relevant"]} of 3 relevant years and {years["total"]} of 15 total years.'


def _finish(result, basis):
    result[BASIS] = basis
    result[DIGEST] = evidence_digest(result) if 'held' in basis.values() else ''
    return result


def _active_basis(row):
    return {group: basis for group, basis in (row.get(BASIS) or {}).items() if is_recorded(row, group)}


def save_edit(workspace, before, updated, values):
    """Record what a person saw and saved. Untouched values keep following research evidence."""
    shown, result, basis = profile(workspace, before), dict(updated), _active_basis(before)
    evidence_changed = evidence_digest(before) != evidence_digest(updated)
    category_changed = canonical_category(before.get('judge_category')) != canonical_category(updated.get('judge_category'))
    for group, fields in GROUPS[workspace].items():
        new = {field: str(values.get(field) or '') if values.get(field) != 0 else '0' for field in fields}
        filled = any(value for field, value in new.items() if field != 'eligibility_founder')
        touched = new != {field: shown[field] for field in fields} or (group == 'relevant' and category_changed and filled)
        if touched:
            basis[group] = 'edit' if filled else 'held'
        elif basis.get(group) not in TYPED:
            if not evidence_changed and group not in basis:
                continue
            basis[group] = 'held'
        result.update(new)
    return _finish(result, basis)


def valid_year(value):
    text = str(value or '').strip()
    return text if len(text) == 4 and text.isdigit() and 1900 <= int(text) <= date.today().year else ''


def save_import(workspace, before, updated, changes, *, hold_blank=False):
    """Record supplied eligibility fields; blank cells never reach this function.

    ``hold_blank`` keeps fields a person left empty beside their own evidence empty.
    """
    basis = _active_basis(before)
    shown = profile(workspace, before)
    result = {}
    if workspace == 'judges':
        for group, (field,) in GROUPS['judges'].items():
            if field in changes:
                result[field], basis[group] = str(changes[field]), 'import'
    elif {'student_status', 'declared_graduation', 'graduated_after_cutoff', 'eligibility_founder'} & set(changes):
        year = valid_year(changes.get('declared_graduation'))
        status = changes.get('student_status') or ('graduated' if year else shown['student_status'])
        if status:
            graduated = status == 'graduated'
            year = (year or shown['declared_graduation']) if graduated else ''
            same = year == shown['declared_graduation']
            after = changes.get('graduated_after_cutoff') or (shown['graduated_after_cutoff'] if same else '')
            supplied = {'student_status': status, 'declared_graduation': year,
                        'graduated_after_cutoff': after if year == '2022' else '',
                        'eligibility_founder': changes.get('eligibility_founder', '')}
            # A co-founder who already qualifies the startup is not displaced by the candidate's own studies.
            if not (shown['eligibility_founder'] and not supplied['eligibility_founder']
                    and founder_result(shown)[0] == 'qualified' and founder_result(supplied)[0] != 'qualified'):
                result.update(supplied)
                basis['founder'] = 'import'
    if hold_blank:
        for group, fields in GROUPS[workspace].items():
            if group not in basis:
                basis[group] = 'held'
                result.update(dict.fromkeys(fields, ''))
    if not result and not before.get(BASIS):
        return {}
    complete = _finish({**updated, **result}, basis)
    return {**result, BASIS: complete[BASIS], DIGEST: complete[DIGEST]}


def suggestion(workspace, evidence, *, name='', founder='', category=''):
    """What checked records add up to, for comparison only. Returns (values, text) or None."""
    from .eligibility import _experience, checked, experience_label
    records = [item for item in evidence if checked(item)]
    if workspace == 'judges':
        if not records:
            return None
        row = {'judge_category': category, 'judge_experience': records}
        total = _experience(row, total=True)[1]
        values, text = {'reported_total_experience_years': str(total // 12)}, f'{experience_label(total)} total'
        if canonical_category(category) in JUDGE_CATEGORIES:
            relevant = _experience(row)[1]
            values['reported_experience_years'] = str(relevant // 12)
            text = f'{experience_label(relevant)} relevant, ' + text
        return values, text
    target = norm(founder or name)
    own = [item for item in records if norm(item.get('name')) == target and item.get('status') in STATUSES]
    if not own:
        return None
    person = next((p for p in own if p['status'] == 'current_student'), None) or max(own, key=lambda p: _graduation(p)[0])
    values = _founder_values({'name': name}, person) if person['status'] != 'dropped_out' else {
        'student_status': 'dropped_out', 'declared_graduation': '', 'graduated_after_cutoff': ''}
    values.pop('eligibility_founder', None)
    year = values['declared_graduation']
    return values, STATUSES[values['student_status']] + (f' in {year}' if year else '')


def has_evidence(workspace, row):
    """An earlier import stored typed values as records; those alone are not evidence."""
    return any(item.get('evidence') or item.get('source_url') or (
        item.get('review_basis') != 'candidate_import' and any(item.get(key) for key in (
            'university', 'degree', 'graduation_date', 'graduation_year', 'organization', 'start_date', 'reported_years')))
        for item in row.get(EVIDENCE[workspace]) or [])
