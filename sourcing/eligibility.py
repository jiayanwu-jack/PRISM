"""Evidence-based 2027 eligibility, separate from email quality and seniority."""
from __future__ import annotations

from datetime import date
import calendar
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re

from .domain import web_url
from prism.policies.judge.config import JUDGE_CATEGORIES, canonical_category

POLICY = 'eligibility-2027-v4-total-experience'
GRADUATION_CUTOFF = date(2022, 3, 31)
STUDENT_REFERENCE_DATE = '2027-03-31'
EVENT_YEAR = 2027
CUTOFF_YEAR = EVENT_YEAR - 5
LABELS = {'qualified': 'Eligible', 'review': 'Needs review', 'not_qualified': 'Not eligible'}
LEGACY_IMPORT_APPROVAL = 'outreach_import_eligibility'
EVIDENCE_FIELDS = ('founder_eligibility', 'founder_roster_complete', 'judge_experience',
                   'judge_history_complete', 'judge_total_history_complete', 'judge_category_reviewed', 'founder_status',
                   'graduation_year', 'graduation_date', 'university', 'eligibility_evidence',
                   'student_status', 'declared_graduation', 'graduated_after_cutoff', 'eligibility_founder',
                   'reported_experience_years', 'reported_total_experience_years',
                   'eligibility_profile_basis', 'eligibility_profile_digest')


AUTOMATIC_METHOD = 'crunchbase-structured-source-v1'


def _validation_digest(item):
    claim = {k: v for k, v in item.items() if k not in
             {'reviewed', 'validation_method', 'validation_digest', 'validated_at'}}
    return hashlib.sha256(json.dumps(claim, sort_keys=True, default=str).encode()).hexdigest()


def automatically_checked(item):
    """An edit invalidates the automated check; import labels alone never qualify."""
    return (item.get('validation_method') == AUTOMATIC_METHOD
            and bool(item.get('crunchbase_evidence_id'))
            and item.get('validation_digest') == _validation_digest(item))


def accept_source_evidence(item):
    """Called only after exact source/relationship/date checks, not on imported claims."""
    result = dict(item, validation_method=AUTOMATIC_METHOD)
    result['validation_digest'] = _validation_digest(result)
    return result


def checked(item):
    return (attested(item) or (item.get('reviewed') is True or automatically_checked(item))
            and bool(str(item.get('evidence') or '').strip()) and bool(web_url(item.get('source_url'))))


def attested(item):
    return item.get('reviewed') is True and item.get('review_basis') in {'candidate_import', 'candidate_edit'}


def _eligible_student(person):
    if person.get('status') != 'current_student':
        return False
    mode = person.get('study_mode')
    reference = person.get('student_reference_date')
    if attested(person):
        event_year = str(person.get('student_event_year') or '')
        return (mode in (None, '', 'full_time') and reference in (None, '', STUDENT_REFERENCE_DATE)
                and event_year in ('', str(EVENT_YEAR)))
    return mode == 'full_time' and reference == STUDENT_REFERENCE_DATE


def founder_assessment(row, *, today=None):
    """The profile decides once it is recorded. Until then, checked evidence does."""
    from .eligibility_profile import founder_result, is_recorded, profile
    if is_recorded(row, 'founder'):
        return founder_result(profile('founders', row), str(row.get('name') or '').strip(), today=today)
    return evidence_assessment(row, today=today)


def evidence_assessment(row, *, today=None):
    today = today or date.today()
    members = row.get('founder_eligibility') or []
    unknown, old = [], []
    for person in members:
        name = str(person.get('name') or '').strip()
        if not name or not checked(person) or person.get('status') == 'dropped_out':
            unknown.append(person)
            continue
        if _eligible_student(person):
            return 'qualified', f'{name}: reviewed full-time enrolment as of 31 March 2027.'
        exact = str(person.get('graduation_date') or '').strip()
        raw_year = person.get('graduation_year')
        graduation = None
        try:
            year = int(raw_year) if raw_year not in (None, '') else None
            if exact:
                graduation = date.fromisoformat(exact)
                if graduation > today or year is not None and year != graduation.year:
                    raise ValueError('Future or conflicting graduation evidence')
                year = graduation.year
        except (ValueError, TypeError):
            unknown.append(person)
            continue
        # Source precision is a window, never an invented exact graduation date.
        if automatically_checked(person) and person.get('status') == 'graduated':
            try:
                lower = date.fromisoformat(person.get('graduation_window_start', ''))
                upper = date.fromisoformat(person.get('graduation_window_end', ''))
                if GRADUATION_CUTOFF <= lower <= upper <= today and (year is None or lower.year == upper.year == year):
                    return 'qualified', f'{name}: source-checked graduation window ({lower} to {upper}) meets the 31 March 2022 cutoff.'
            except (ValueError, TypeError):
                pass
        if graduation and graduation >= GRADUATION_CUTOFF or year is not None and CUTOFF_YEAR < year <= today.year:
            return 'qualified', f'{name}: reviewed graduation evidence ({exact or year}) meets the 31 March 2022 cutoff.'
        if (graduation and graduation < GRADUATION_CUTOFF or year is not None and year < CUTOFF_YEAR) and person.get('status') != 'current_student':
            old.append(person)
        else:
            unknown.append(person)
    reviewed_roster = row.get('founder_roster_complete') or any(
        attested(person) and person.get('review_basis') == 'candidate_edit' for person in members)
    if reviewed_roster and not unknown and old:
        return 'not_qualified', 'All reviewed founders on record graduated before 31 March 2022.'
    return 'review', ('Need reviewed graduation on/after 31 March 2022 or full-time enrolment as of 31 March 2027. '
                      'A 2022 year alone or historical student label is insufficient. Dropout cases require organiser clarification.')


def _full_months(start, end):
    # Complete calendar months; no credit for an incomplete last month.
    anniversary_day = min(start.day, calendar.monthrange(end.year, end.month)[1])
    return max(0, (end.year - start.year) * 12 + end.month - start.month - (end.day < anniversary_day))


def founder_eligibility_tooltip(row):
    """Explain the qualifying person, including a co-founder, from checked evidence."""
    if row.get('eligibility_status') != 'qualified' and row.get('eligibility_label') != 'Eligible':
        return ''
    from .eligibility_profile import is_recorded
    if is_recorded(row, 'founder'):
        return founder_assessment(row)[1].rstrip('.')
    for person in row.get('founder_eligibility') or []:
        if founder_assessment({'founder_eligibility': [person]})[0] != 'qualified':
            continue
        institution = str(person.get('university') or '').strip()
        if _eligible_student(person):
            detail = 'Full-time student as of 31 March 2027'
        else:
            year = str(person.get('graduation_date') or '')[:4] or str(person.get('graduation_year') or '')
            detail = f'Graduated in {year}'
        return f"{person['name']}: {detail}" + (f' · {institution}' if institution else '')
    return ''


def founder_graduation_label(row, *, today=None):
    """Show own study evidence first, otherwise the qualifying co-founder."""
    from .domain import norm
    from .eligibility_profile import STATUSES, is_recorded
    if is_recorded(row, 'founder') and (status := row.get('student_status')):
        detail = str(row.get('declared_graduation') or '') if status == 'graduated' else STATUSES[status]
        other = str(row.get('eligibility_founder') or '').strip()
        return f'{other} \u2014 {detail}' if other and detail else detail
    members = row.get('founder_eligibility') or []
    name = norm(row.get('name'))
    own = [person for person in members if name and norm(person.get('name')) == name]
    # Display the recorded study fact without changing the separate 2027 rule.
    if any(checked(person) and person.get('status') == 'current_student' for person in own):
        return 'Current student'
    others = [person for person in members if person not in own]
    for person in [*own, *others]:
        if founder_assessment({'founder_eligibility': [person]}, today=today)[0] != 'qualified':
            continue
        if person.get('status') == 'current_student':
            detail = 'Current student'
        else:
            detail = str(person.get('graduation_date') or '')[:4]
            if not detail and person.get('graduation_year') not in (None, ''):
                detail = str(int(person['graduation_year']))
            if not detail and automatically_checked(person):
                start = str(person.get('graduation_window_start') or '')[:4]
                end = str(person.get('graduation_window_end') or '')[:4]
                detail = start if start == end else f'{start}\u2013{end}' if start and end else ''
        if detail:
            return detail if person in own else f"{str(person['name']).strip()} \u2014 {detail}"
    return ''


def study_only_role(value):
    return bool(re.fullmatch(
        r'(?:(?:full[ -]time|part[ -]time|current|phd|doctoral|graduate)\s+)*'
        r'(?:student|undergraduate|(?:phd|doctoral|degree|masters?) candidate)(?:\s+at\s+.+)?',
        str(value or '').strip(), re.I))


def _experience(row, *, total=False, today=None):
    """Compare checked durations, deduplicating overlaps across dated roles."""
    today = today or date.today()
    category = canonical_category(row.get('judge_category'))
    periods, incomplete, reported_months, statements_only = [], False, 0, False
    reviewed_summary, reviewed_periods = False, 0
    for role in row.get('judge_experience') or []:
        if study_only_role(role.get('role')):
            incomplete = True
            continue
        relevant = category in JUDGE_CATEGORIES and canonical_category(role.get('category')) == category
        if not total and not relevant:
            continue
        # Old statements meant relevant years. Never silently turn them into
        # total-career statements. Relevant work is still part of total work.
        scope = role.get('experience_scope') or 'relevant'
        usable_statement = scope in {'relevant', 'total'} and (total or scope == 'relevant')
        if role.get('reported_years') not in (None, '') and usable_statement:
            try:
                months = parse_experience_months(role['reported_years'])
                observed = role.get('evidence_as_of')
                reviewed = attested(role)
                if (not checked(role) or (not reviewed and (not role.get('role') or not observed))
                        or (observed and date.fromisoformat(str(observed)) > today)):
                    raise ValueError('Unsupported duration statement')
                # A statement may overlap every dated role and every other
                # statement. Take the maximum lower bound, never add them.
                reported_months = max(reported_months, months)
                reviewed_summary |= reviewed and scope == ('total' if total else 'relevant')
            except (ValueError, TypeError):
                incomplete = True
            if not role.get('start_date') and not role.get('end_date'):
                statements_only = True
                continue
        elif role.get('reported_years') not in (None, '') and not role.get('start_date') and not role.get('end_date'):
            continue
        try:
            start = date.fromisoformat(str(role.get('start_date') or ''))
            end = today if role.get('ongoing') is True else date.fromisoformat(str(role.get('end_date') or ''))
            if (not checked(role) or (not attested(role) and not str(role.get('role') or '').strip())
                    or start > end or start > today or end > today):
                raise ValueError('Incomplete or future experience')
        except (ValueError, TypeError):
            incomplete = True
            continue
        periods.append((start, end))
        reviewed_periods += int(attested(role))
        # Conservative source bounds can prove a pass but cannot prove a fail.
        if role.get('date_precision') in {'year', 'month'} or any(
                isinstance(role.get(k), dict) and role[k].get('precision') != 'day'
                for k in ('started_on_raw', 'ended_on_raw')) or role.get('partial_dates') or (
                    'partial_dates' not in role and re.search(r'conservative|partial dates', str(role.get('date_notes') or ''), re.I)):
            incomplete = True
    merged = []
    for start, end in sorted(periods):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    dated_months = sum(_full_months(start, end) for start, end in merged)
    months = max(dated_months, reported_months)
    threshold = 180 if total else 36
    complete = row.get('judge_total_history_complete' if total else 'judge_history_complete')
    dated_history_complete = (complete or reviewed_periods == len(periods)) and bool(periods) and not statements_only
    status = ('qualified' if months >= threshold else 'not_qualified'
              if reviewed_summary or (dated_history_complete and not incomplete) else 'review')
    if any(r.get('review_conflict') for r in row.get('judge_experience') or []
           if total or canonical_category(r.get('category')) == category):
        status = 'review'
    return status, months


def _judged_experience(row, group, *, today=None):
    """Recorded profile years decide. A held blank still reports what evidence shows so far."""
    from .eligibility_profile import GROUPS, YEARS_NEEDED, is_recorded
    status, months = _experience(row, total=group == 'total', today=today)
    if is_recorded(row, group):
        years = str(row.get(GROUPS['judges'][group][0]) or '')
        if not years:
            return 'review', months
        years = int(years)
        status = 'qualified' if years >= YEARS_NEEDED[group] else 'not_qualified'
        months = months if months // 12 == years else years * 12
    return status, months


def judge_criteria(row, *, today=None):
    relevant, months = _judged_experience(row, 'relevant', today=today)
    total, total_months = _judged_experience(row, 'total', today=today)
    category = canonical_category(row.get('judge_category'))
    if category not in JUDGE_CATEGORIES:
        relevant = 'review'
    status = ('not_qualified' if 'not_qualified' in (relevant, total) else
              'qualified' if relevant == total == 'qualified' else 'review')
    reason = (f'Relevant experience is {experience_label(months)} (minimum 3y0m, {LABELS[relevant]}). '
              f'Total working experience is {experience_label(total_months)} (minimum 15y0m, {LABELS[total]}). '
              'Overlapping roles count once. Stated experience and dated roles are compared without adding them together.')
    if category not in JUDGE_CATEGORIES:
        reason += ' Select a supported judge category.'
    return dict(eligibility_status=status, eligibility_reason=reason,
                relevant_experience_status=relevant, total_experience_status=total,
                relevant_experience_months=months, relevant_experience_years=round(months / 12, 2),
                total_experience_months=total_months, total_experience_years=round(total_months / 12, 2))


def judge_assessment(row, *, today=None):
    """Compatibility tuple for callers; both criteria determine the outcome."""
    result = judge_criteria(row, today=today)
    return result['eligibility_status'], result['eligibility_reason'], result['relevant_experience_months']


def parse_experience_months(value):
    """Read exact years/months or a legacy decimal-year duration."""
    text = str(value).strip()
    match = re.fullmatch(r'([0-9]{1,3})\s*y\s*([0-9]{1,2})\s*m', text, re.I)
    if match:
        years, months = map(int, match.groups())
        if months < 12 and 12 * years + months <= 1200:
            return years * 12 + months
    else:
        try:
            years = Decimal(text)
            if years.is_finite() and 0 <= years <= 100:
                return int(years * 12)
        except InvalidOperation:
            pass
    raise ValueError('Use years and months, such as 3y6m, with 0–11 months and up to 100 years.')


def _display_months(value):
    try:
        months = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return months if months >= 0 else None


def whole_experience_years(value):
    months = _display_months(value)
    return months // 12 if months is not None else None


def experience_label(value):
    months = _display_months(value)
    if months is None:
        return ''
    years, months = divmod(months, 12)
    return f'{years}y{months}m'


def reported_experience_label(value, *, whole_years=False):
    try:
        months = parse_experience_months(value)
        return str(whole_experience_years(months)) if whole_years else experience_label(months)
    except ValueError:
        return value


def judge_experience_tooltip(row):
    current = judge_criteria(row)
    sources = list(dict.fromkeys(str(item.get('source_url')) for item in row.get('judge_experience') or [] if checked(item)))
    return current['eligibility_reason'] + (' Sources: ' + '; '.join(sources) if sources else '')


def assess(workspace, row, *, today=None):
    result = dict(row)
    result.pop(LEGACY_IMPORT_APPROVAL, None)
    if workspace == 'founders':
        status, reason = founder_assessment(result, today=today)
        result['qualifying_founder'] = ''
        if status == 'qualified':
            result['qualifying_founder'] = reason.split(':', 1)[0]
    else:
        if result.get('judge_category'):
            result['judge_category'] = canonical_category(result['judge_category'])
        result.update(judge_criteria(result, today=today))
        status, reason = result['eligibility_status'], result['eligibility_reason']
    result.update(eligibility_policy=POLICY, eligibility_event_year=EVENT_YEAR,
                  eligibility_status=status, eligibility_label=LABELS[status], eligibility_reason=reason,
                  qualification=status, qualification_reason=reason)
    return result


def validate_evidence(workspace, row):
    """Reject malformed editor input; unreviewed/incomplete research may be saved."""
    members = row.get('founder_eligibility') or []
    for item in members if workspace == 'founders' else row.get('judge_experience') or []:
        if item.get('source_url') and not web_url(item['source_url']):
            raise ValueError('Enter a valid evidence source URL.')
        for key in (('start_date', 'graduation_date', 'dropout_date', 'student_reference_date') if workspace == 'founders' else ('start_date', 'end_date')):
            if item.get(key):
                try:
                    date.fromisoformat(str(item[key]))
                except ValueError:
                    raise ValueError('Use YYYY-MM-DD for dates, or leave them blank.') from None
        if item.get('reviewed') and not checked(item):
            raise ValueError('Reviewed evidence needs both a supporting quote and a source URL.')
        if workspace == 'judges' and item.get('reported_years') not in (None, ''):
            if item.get('experience_scope') not in (None, '', 'relevant', 'total'):
                raise ValueError('Experience scope must be relevant or total.')
            try:
                parse_experience_months(item['reported_years'])
                observed = item.get('evidence_as_of')
                user_entry = item.get('review_basis') in {'candidate_import', 'candidate_edit'}
                if (not observed and not user_entry) or (observed and date.fromisoformat(str(observed)) > date.today()):
                    raise ValueError('Invalid stated duration')
            except (ValueError, TypeError):
                raise ValueError('Enter stated experience in whole years (0–100) with a non-future evidence date (YYYY-MM-DD).') from None
        if workspace == 'founders':
            if item.get('start_date') and item.get('graduation_date') and item['start_date'] > item['graduation_date']:
                raise ValueError('The graduation date must be after the start date.')
            if item.get('graduation_year') and not str(item['graduation_year']).isdigit():
                raise ValueError('Graduation year must be a four-digit year.')
            if item.get('graduation_year') and not 1900 <= int(item['graduation_year']) <= EVENT_YEAR:
                raise ValueError(f'Graduation year must be between 1900 and {EVENT_YEAR}.')
            if item.get('graduation_date') and item.get('graduation_year') and date.fromisoformat(item['graduation_date']).year != int(item['graduation_year']):
                raise ValueError('Graduation date and graduation year must agree.')
            if attested(item) and (not item.get('name') or not (
                    item.get('status') in {'current_student', 'dropped_out'} or item.get('graduation_date') or item.get('graduation_year'))):
                raise ValueError('For each reviewed founder, enter their name and study status or graduation date.')
        elif item.get('start_date') and (item.get('end_date') or item.get('ongoing')):
            start = date.fromisoformat(item['start_date'])
            end = date.today() if item.get('ongoing') else date.fromisoformat(item['end_date'])
            if start > end or end > date.today():
                raise ValueError('Experience dates must be in order and cannot be in the future.')
        if workspace == 'judges' and attested(item):
            if item.get('reported_years') in (None, ''):
                if not (item.get('start_date') and (item.get('end_date') or item.get('ongoing'))):
                    raise ValueError('For each reviewed role, enter experience in years or its start and end dates.')
            relevant = item.get('experience_scope') == 'relevant' or (
                item.get('reported_years') not in (None, '') and item.get('experience_scope') != 'total')
            if relevant and canonical_category(item.get('category')) not in JUDGE_CATEGORIES:
                raise ValueError('Choose a role category for reviewed relevant experience.')


def extracted_founder(row):
    """Keep page-checked research, but require review of event applicability."""
    return {'name': row.get('name', ''), 'university': row.get('university', ''),
            'status': row.get('founder_status') or 'unknown', 'graduation_year': row.get('graduation_year') or '',
            'graduation_date': row.get('graduation_date') or '', 'student_event_year': '',
            'evidence': row.get('eligibility_evidence') or '', 'source_url': row.get('source_url') or row.get('founder_source_url') or '',
            'reviewed': False}
