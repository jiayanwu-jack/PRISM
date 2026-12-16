"""Candidate imports with explicit review and atomic outreach-list additions."""
from __future__ import annotations

import hashlib
import json
import uuid
import re
from datetime import date, datetime

import pandas as pd
from sqlalchemy import select, update

from outreach.reliability import IJP_ROSTER_LABEL, IJP_ROSTER_ORIGIN, MANUAL_INPUT_LABEL, MANUAL_INPUT_ORIGIN
from prism.policies.judge.config import JUDGE_CATEGORIES, canonical_category

from .config import APP_DIR, AUDIENCES, TEST_MODE, validate_workspace
from .domain import changed_contact, full_name, name_parts, norm, now, valid_email, web_url
from .eligibility import assess, parse_experience_months
from .store import ConflictError, activity, candidates, imports, locks, outreach
from . import eligibility_profile, email_fields, judge_history

FIELDS = ('id', 'name', 'first_name', 'last_name', 'organization', 'email', 'country', 'sector', 'declared_focus_areas', 'declared_focus_status', 'title',
          'linkedin_url', 'organization_url', 'source_url', 'source_name', 'evidence',
          'judge_category', 'reported_experience_years', 'experience_evidence', 'experience_source_url',
          'experience_evidence_date', 'declared_eligibility', 'declared_email_source',
          'student_status', 'declared_graduation', 'graduated_after_cutoff', 'eligibility_founder',
          'reported_total_experience_years', 'total_experience_evidence', 'total_experience_source_url', 'total_experience_evidence_date',
          'declared_email_verification', 'declared_status', 'judge_history')
ALIASES = {'id': ('candidate_id',), 'name': ('founder_name',),
           'organization': ('organisation', 'startup_name', 'company'),
           'organization_url': ('website', 'organisation_website', 'organization_website'), 'sector': ('industry',),
           'country': ('country_region', 'country/region', 'region'), 'title': ('role_title', 'role', 'job_role'),
           'source_name': ('source', 'discovery_source_name'),
           'source_url': ('discovery_source_url',), 'evidence': ('supporting_evidence',),
           'reported_experience_years': ('relevant_experience', 'experience_years', 'relevant_experience_years'),
           'reported_total_experience_years': ('total_experience', 'total_experience_years'),
           'total_experience_evidence_date': ('total_experience_evidence_date_yyyy_mm_dd',),
           'declared_focus_areas': ('focus_areas', 'focus_area_label'), 'declared_focus_status': ('focus_review', 'focus_status'),
           'declared_eligibility': ('eligibility', 'eligibility_label'),
           'declared_graduation': ('graduation_year', 'graduation_label'), 'student_status': ('study_status', 'founder_status'),
           'declared_email_source': ('email_source', 'reliability_source', 'email_origin'),
           'declared_email_verification': ('email_verification', 'reliability_verification', 'verification_status'),
           'declared_status': ('status', 'readiness'),
           'experience_evidence_date': ('experience_evidence_date_yyyy_mm_dd',),
           'judge_history': ('past_judge', 'past_or_new_judge', 'returning_judge', 'judge_type')}
MANUAL_PROFILE_FIELDS = ('first_name', 'last_name', 'organization', 'email')
MANUAL_REQUIRED_FIELDS = ('name', 'organization', 'email')
SOURCE_FIELDS = ('source_name', 'source_url')
FIELD_LABELS = {
    'organization': 'Organisation', 'country': 'Country/region', 'title': 'Role / title',
    'linkedin_url': 'LinkedIn URL', 'organization_url': 'Organisation website',
    'source_name': 'Source', 'source_url': 'Source URL', 'evidence': 'Supporting evidence',
    'reported_experience_years': 'Relevant experience (years)', 'experience_source_url': 'Experience source URL',
    'reported_total_experience_years': 'Total experience (years)', 'total_experience_source_url': 'Total experience source URL',
    'experience_evidence_date': 'Experience evidence date (YYYY-MM-DD)',
    'total_experience_evidence_date': 'Total experience evidence date (YYYY-MM-DD)',
    'declared_eligibility': 'Eligibility', 'declared_graduation': 'Graduation year',
    'declared_email_source': 'Email source', 'declared_email_verification': 'Email verification',
    'declared_status': 'Status', 'student_status': 'Student status',
    'graduated_after_cutoff': 'Graduated on or after 31 March 2022', 'eligibility_founder': 'Qualifying founder', 'judge_history': 'Judge history',
}
EMAIL_ORIGINS = {IJP_ROSTER_LABEL.casefold(): IJP_ROSTER_ORIGIN,
                 norm(MANUAL_INPUT_LABEL): MANUAL_INPUT_ORIGIN,
                 'published': 'published', 'inferred': 'inferred', 'provider': 'provider_email_finder',
                 'source unrecorded': 'manual', 'manual': 'manual', 'page': 'page', 'website': 'website',
                 'search': 'search', 'hunter': 'hunter', 'apollo': 'apollo',
                 'provider email finder': 'provider_email_finder', 'provider domain search': 'provider_domain_search'}


def fields_for(workspace):
    judge = {'judge_category', 'judge_history', 'reported_experience_years', 'experience_evidence',
             'experience_source_url', 'experience_evidence_date', 'reported_total_experience_years',
             'total_experience_evidence', 'total_experience_source_url', 'total_experience_evidence_date'}
    return tuple(field for field in FIELDS if (field not in judge or workspace == 'judges')
                 and (field not in {'declared_eligibility', *eligibility_profile.GROUPS['founders']['founder']} or workspace == 'founders'))


def optional_profile_fields(workspace):
    common = ('declared_email_source', 'declared_email_verification', 'country', 'sector', 'title', 'linkedin_url',
              'organization_url')
    # The first fields follow Email in the template, so its required columns come first.
    if workspace == 'founders':
        first, audience = ('country', 'student_status', 'declared_graduation'), ()
    else:
        first, audience = (('country', 'judge_history'),
                           ('judge_category', 'reported_experience_years', 'reported_total_experience_years'))
    return first + tuple(field for field in common if field not in first) + audience


def template_columns(workspace):
    fields = (*MANUAL_PROFILE_FIELDS, *optional_profile_fields(workspace), *SOURCE_FIELDS)
    return {field_label(field, show_reference=False): field for field in fields}


def template_xlsx(workspace):
    workspace = validate_workspace(workspace)
    return (APP_DIR / 'assets' / f'{workspace}-candidate-template.xlsx').read_bytes()


def field_label(field, *, show_reference=True):
    label = FIELD_LABELS.get(field, field.replace('_', ' ').capitalize())
    if show_reference and field in {'declared_eligibility', 'declared_status'}:
        return label + ' (reference only)'
    return label


def clean_text(value):
    return '' if value is None or pd.isna(value) else str(value).strip()


def source_label(row):
    from .provenance import source_info
    info = source_info(row)
    return clean_text(info['discovery_source_name'] or info['discovery_source_url'] or row.get('source'))


def missing_required(row):
    name = clean_text(row.get('name')) or full_name(row.get('first_name'), row.get('last_name'))
    return (['name'] if not name else []) + [field for field in MANUAL_REQUIRED_FIELDS[1:] if not clean_text(row.get(field))]


def missing_profile(workspace, values, *, cutoff=True):
    """Labels of the workspace's own required fields that are still blank."""
    missing = [] if clean_text(values.get('country')) else ['country']
    if workspace == 'founders':
        missing += eligibility_profile.missing_study(values, cutoff=cutoff)
    elif not clean_text(values.get('judge_history')):
        missing.append('judge_history')
    return [field_label(field) for field in missing]


def selectable(item, add_to_outreach=False):
    return item['enabled'] or (add_to_outreach and item['state'] == 'Existing' and not item['changes'])


def read_upload(upload):
    upload.seek(0)
    if upload.name.casefold().endswith('.csv'):
        frame = pd.read_csv(upload, dtype=str, keep_default_na=False)
    else:
        frame = pd.read_excel(upload, dtype=str, keep_default_na=False)
    frame.columns = [re.sub(r'[^\w]+', '_', str(c).strip().casefold()).strip('_') for c in frame.columns]
    if frame.columns.duplicated().any():
        raise ValueError('Column names must be unique.')
    if len(frame) > 10000:
        raise ValueError('Import up to 10,000 candidates at a time.')
    return frame.fillna('')


def fingerprint(pool):
    return hashlib.sha256(json.dumps(sorted((r['id'], r['_revision']) for r in pool)).encode()).hexdigest()


def preview(store, workspace, records, filename='', *, manual=False):
    from prism.testing import is_test_instance

    validate_workspace(workspace)
    fictitious_only = TEST_MODE or (manual and is_test_instance())
    pool = store.list(candidates, workspace, include_deleted=True)
    by_id = {r['id']: r for r in pool}
    result, seen, seen_people, seen_ids = [], set(), set(), set()
    for number, raw in enumerate(records, 2):
        row = {key: clean_text(raw.get(key)) for key in fields_for(workspace)}
        separate_name = full_name(row['first_name'], row['last_name'])
        if separate_name:
            previous = by_id.get(row['id'])
            if previous and not row['name']:
                first, last = name_parts(previous)
                row['first_name'] = row['first_name'] or first
                row['last_name'] = row['last_name'] or last
            row['name'] = full_name(row['first_name'], row['last_name'])
        row['source_name'] = row['source_name'] or clean_text(raw.get('source'))
        row['email'] = row['email'].casefold()
        state, reason, old = 'New', '', None
        audience = str(raw.get('contact_type') or '').strip()
        if not row['name'] or not row['organization']:
            state, reason = 'Invalid', 'Name and organisation are required.'
        elif audience and audience != AUDIENCES[workspace]:
            state, reason = 'Invalid', 'This row belongs in the other workspace.'
        elif row['email'] and not valid_email(row['email']):
            state, reason = 'Invalid', ('Enter a valid email address.'
                if manual else 'Email is invalid; correct it or leave it blank.')
        elif fictitious_only and row['email'] and not row['email'].endswith('.test'):
            state, reason = 'Invalid', 'The test app accepts only fictitious .test addresses.'
        if row['declared_email_source'] and norm(row['declared_email_source']) not in EMAIL_ORIGINS:
            state, reason = 'Invalid', 'Email source must be Manual input, Published, Provider, Inferred, IJP roster or Source unrecorded.'
        try:
            row['declared_email_verification'] = email_fields.verification_label(row['declared_email_verification'])
        except ValueError as exc:
            state, reason = 'Invalid', str(exc)
        for key in ('linkedin_url', 'organization_url', 'source_url', *(['experience_source_url'] if workspace == 'judges' else [])):
            if row[key] and not web_url(row[key]):
                state, reason = 'Invalid', f'{key} must be a web URL.'
            elif row[key]:
                row[key] = web_url(row[key])
        if workspace == 'judges':
            from .judge_types import JUDGE_TYPES
            categories = {norm(key): key for key in JUDGE_TYPES}
            categories.update({norm(label): key for key, label in JUDGE_TYPES.items()})
            categories.update({'not classified': 'unclassified', 'unclassified': 'unclassified'})
            if row['judge_category']:
                category = categories.get(norm(row['judge_category'])) or canonical_category(row['judge_category'])
                if category not in JUDGE_TYPES and category != 'unclassified':
                    category = None
                if category is None:
                    state, reason = 'Invalid', 'Choose a supported judge category.'
                else:
                    row['judge_category'] = category
            try:
                history = judge_history.parse(row['judge_history'])
                row['judge_history'] = history or ''
            except ValueError as exc:
                state, reason = 'Invalid', str(exc)
            for field in ('reported_experience_years', 'reported_total_experience_years'):
                if row[field]:
                    try:
                        row[field] = str(parse_experience_months(row[field]) // 12)
                    except ValueError:
                        state, reason = 'Invalid', f'Enter {field_label(field).lower()} as a whole number from 0 to 100.'
            if row['experience_evidence_date']:
                try:
                    observed = datetime.fromisoformat(row['experience_evidence_date']).date()
                    if observed > date.today():
                        raise ValueError()
                    row['experience_evidence_date'] = observed.isoformat()
                except ValueError:
                    state, reason = 'Invalid', 'Experience evidence date must use YYYY-MM-DD and cannot be in the future.'
            if row['total_experience_evidence_date']:
                try:
                    if date.fromisoformat(row['total_experience_evidence_date']) > date.today():
                        raise ValueError()
                except ValueError:
                    state, reason = 'Invalid', 'Total experience evidence date must use YYYY-MM-DD and cannot be in the future.'
            if row['total_experience_source_url'] and not web_url(row['total_experience_source_url']):
                state, reason = 'Invalid', 'Enter a valid total experience source URL.'
            years = [int(row[field]) for field in ('reported_experience_years', 'reported_total_experience_years') if row[field].isdigit()]
            if len(years) == 2 and years[0] > years[1]:
                state, reason = 'Invalid', eligibility_profile.INCONSISTENT
        else:
            try:
                row.update(_study_fields(row))
            except ValueError as exc:
                state, reason = 'Invalid', str(exc)
        identity = (norm(row['name']), norm(row['organization']))
        token = ('email', row['email']) if row['email'] else ('person', *identity)
        if state != 'Invalid':
            identity_matches = [r for r in pool if (norm(r.get('name')), norm(r.get('organization'))) == identity]
            email_matches = [r for r in pool if row['email'] and r.get('email', '').casefold() == row['email']]
            old = by_id.get(row['id']) if row['id'] else None
            if row['id'] and not old:
                state, reason = 'Conflict', 'Candidate ID is not recognised in this workspace.'
            elif old and any(r['id'] != old['id'] for r in email_matches):
                state, reason = 'Conflict', 'Email is already assigned to another candidate.'
            elif not old:
                matches = {r['id']: r for r in identity_matches + email_matches}
                if len(matches) > 1:
                    state, reason = 'Conflict', 'Several existing candidates could match; review them in the pool.'
                elif matches:
                    old = next(iter(matches.values()))
                    if (norm(old.get('name')), norm(old.get('organization'))) != identity:
                        state, reason = 'Conflict', 'Email belongs to a candidate with different person details.'
            if token in seen or identity in seen_people or (old and old['id'] in seen_ids):
                state, reason = 'Conflict', 'Repeated identity or email in this file.'
            seen.add(token)
            seen_people.add(identity)
            if old:
                seen_ids.add(old['id'])
            if old and state not in {'Conflict', 'Invalid'}:
                state, reason = ('Deleted', 'Restore this candidate from Deleted candidates first.') if old.get('deleted_at') else ('Existing', '')
        from .sectors import normalise
        if row.get('sector'):
            mapped = normalise(row)
            row['sector'] = mapped['sector']
            if mapped.get('original_sector'):
                row['original_sector'] = mapped['original_sector']
        if row['email'] and state in {'New', 'Existing'} and row['email'] != str((old or {}).get('email') or '').casefold():
            # A new address with no stated source or check is recorded as typed in and confirmed by hand.
            row['declared_email_source'] = row['declared_email_source'] or email_fields.DEFAULT_SOURCE
            row['declared_email_verification'] = row['declared_email_verification'] or email_fields.DEFAULT_VERIFICATION
        if (workspace == 'judges' and state in {'New', 'Existing'} and not row['judge_history']
                and not judge_history.chosen(old or {})):
            state, reason = 'Invalid', 'Enter Past judge or New judge in Judge history.'
        if state == 'New' and not manual:
            # The startup template has no column for the 2022 cutoff; that answer is given in Edit.
            if missing := missing_profile(workspace, row, cutoff=False):
                state, reason = 'Invalid', f'New {"startup" if workspace == "founders" else "judge"} candidates need: ' + ', '.join(missing) + '.'
        # Compare eligibility fields with what the profile shows, not with a label kept from an older import.
        saved = {**old, **eligibility_profile.profile(workspace, old)} if old else {}
        changes = {k: value for k, value in row.items() if k != 'id' and value and value != saved.get(k, '')}
        if separate_name:
            for field in ('first_name', 'last_name'):
                if row[field] != (old or {}).get(field, ''):
                    changes[field] = row[field]
        elif 'name' in changes:
            changes.update(zip(('first_name', 'last_name'), name_parts(row)))
        enabled = state == 'New' or (state == 'Existing' and bool(changes))
        if state == 'Existing' and not reason:
            reason = '' if changes else 'No changes. Select to include in Outreach.'
        if state in {'New', 'Existing'} and any(row.get(field) for field in
                ('declared_eligibility', 'declared_status')):
            reason = (reason + ' ' if reason else '') + 'Imported status labels are for reference.'
        effective = {**(old or {}), **changes}
        first, last = name_parts({**effective, 'name': row['name']})
        if workspace == 'judges':
            history = row['judge_history'] or (old or {}).get('judge_history', '')
        result.append({'row': number, 'state': state, 'reason': reason, 'enabled': enabled,
                       'id': old['id'] if old else workspace[0].upper() + 'I-' + uuid.uuid4().hex[:24],
                       'name': row['name'], 'first_name': first, 'last_name': last,
                       'organization': row['organization'], 'email': effective.get('email', ''),
                       'source': source_label(effective), 'required_missing': missing_required(effective),
                       'supplied_relevant_experience': bool(row.get('reported_experience_years')),
                       **({'judge_history': history} if workspace == 'judges' else {}),
                       'changes': changes, 'before': {k: saved.get(k, '') for k in changes},
                       'revision': (old or {}).get('_revision')})
    return {'workspace': workspace, 'filename': filename, 'rows': result,
            'checksum': hashlib.sha256(json.dumps(records, sort_keys=True, default=str).encode()).hexdigest(),
            'fingerprint': fingerprint(pool)}


def _study_fields(row):
    """Read student status and graduation year. A year alone means the founder graduated."""
    statuses = {'current student': 'current_student', 'student': 'current_student', 'graduated': 'graduated',
                'graduate': 'graduated', 'alumni': 'graduated', 'dropped out': 'dropped_out', 'unknown': '', '': ''}
    status, year = norm(row['student_status'].replace('_', ' ')), row['declared_graduation']
    if not status and norm(year) == 'current student':
        # The pool export writes this label in its Graduation year column.
        status, year = 'current student', ''
    if status not in statuses:
        raise ValueError('Student status must be Current student, Graduated or Dropped out.')
    status = statuses[status]
    if status in {'', 'graduated'} and re.fullmatch(r'[0-9]{4}', year) and not eligibility_profile.valid_year(year):
        raise ValueError(f'Graduation year must be between 1900 and {date.today().year}.')
    after = norm(row['graduated_after_cutoff'])
    if after not in {'', 'yes', 'no'}:
        raise ValueError('Graduated on or after 31 March 2022 must be Yes or No.')
    return {'student_status': status, 'declared_graduation': year, 'graduated_after_cutoff': after}


def add_manual(store, workspace, values, actor, *, add_to_outreach=False, evidence=None):
    """``evidence`` holds checked rows from the window's evidence record."""
    missing = [field_label(field) for field in missing_required(values)]
    missing += missing_profile(workspace, values)
    if missing:
        raise ValueError('Complete the required fields: ' + ', '.join(missing) + '.')
    plan = preview(store, workspace, [values], manual=True)
    candidate, = plan['rows']
    if candidate['state'] == 'Existing':
        raise ValueError('This candidate already exists. Select the candidate in the pool and choose Edit.')
    if candidate['state'] != 'New':
        raise ValueError(candidate['reason'])
    try:
        return commit(store, plan, [candidate['row']], actor, add_to_outreach=add_to_outreach, manual=True, evidence=evidence)
    except ConflictError as exc:
        raise ConflictError('The candidate pool changed while saving. Review your details and try again.') from exc


def _imported_judge(values, changes, *, supplied_relevant_experience):
    history = list(values.get('judge_experience') or [])
    updated = {}
    if 'judge_category' in changes:
        updated['judge_category_reviewed'] = False
    for scope, prefix in (('relevant', ''), ('total', 'total_')):
        years = f'reported_{prefix}experience_years'
        quote, url, observed = (prefix + field for field in
                                ('experience_evidence', 'experience_source_url', 'experience_evidence_date'))
        fields = {years, quote, url, observed}
        if scope == 'relevant' and supplied_relevant_experience:
            fields.add('judge_category')
        if values.get(years) in (None, '') or not fields.intersection(changes):
            continue
        # The years themselves belong to the profile. Only a sourced statement is evidence.
        if not values.get(quote) and not values.get(url):
            continue
        category = values.get('judge_category', '') if scope == 'relevant' else ''
        claim = {'category': category, 'role': values.get('title', '') if scope == 'relevant' else 'Professional career',
                 'organization': values.get('organization', ''), 'reported_years': values[years],
                 'experience_scope': scope, 'evidence_as_of': values.get(observed, ''),
                 'source_url': values.get(url, ''), 'evidence': values.get(quote, ''),
                 'reviewed': scope == 'total' or category in JUDGE_CATEGORIES, 'review_basis': 'candidate_import'}
        history = [item for item in history if not (
            item.get('experience_scope') == scope and item.get('category') == category
            and item.get('review_basis') == 'candidate_import')]
        history.append(claim)
        updated['judge_experience'] = history
    return updated


def commit(store, plan, selected, actor, *, add_to_outreach=False, manual=False, evidence=None):
    from prism.candidate_audit import CandidateAudit
    from prism.testing import is_test_instance
    from .immediate_outreach import describe_email_conflict

    workspace = validate_workspace(plan['workspace'])
    selected = set(selected)
    rows = [r for r in plan['rows'] if r['row'] in selected]
    if len(rows) != len(selected) or not rows or any(not selectable(r, add_to_outreach) for r in rows):
        raise ValueError('Select valid new or matched candidates from the preview.')
    counts = {'added': 0, 'updated': 0, 'skipped': len(plan['rows']) - len(rows), 'outreach_added': 0,
              'outreach_excluded': 0, 'outreach_email_conflicts': []}
    if manual and (len(rows) != 1 or rows[0]['state'] != 'New'):
        raise ValueError('Manual entry requires one new candidate.')
    audit_change = CandidateAudit(workspace, actor, 'Manual entry' if manual else 'Candidate import')
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        pool = [store.decode(r) for r in conn.execute(select(candidates).where(candidates.c.workspace == workspace)).mappings()]
        if fingerprint(pool) != plan['fingerprint']:
            raise ConflictError('Candidates changed after this preview. Prepare a fresh preview before importing.')
        by_id = {r['id']: r for r in pool}
        for item in rows:
            old = by_id.get(item['id'])
            values = changed_contact(old or {}, item['changes'])
            email = {}
            if values.get('email'):
                if 'declared_email_source' in item['changes']:
                    email['email_origin'] = EMAIL_ORIGINS[norm(values['declared_email_source'])]
                if 'declared_email_verification' in item['changes']:
                    email.update(email_fields.verification_fields(values['declared_email_verification'], method='import'))
            values.update(email)
            if evidence and manual:
                values.update(evidence)
            if workspace == 'judges':
                eligibility = _imported_judge(values, item['changes'],
                    supplied_relevant_experience=item.get('supplied_relevant_experience', False))
                eligibility.update(judge_history.choose(old or {}, values.get('judge_history'), 'import'))
            else:
                eligibility = {}
            eligibility.update(eligibility_profile.save_import(workspace, old or {}, {**values, **eligibility},
                item['changes'], hold_blank=bool(evidence)))
            values.update(eligibility)
            if add_to_outreach and not manual:
                missing = missing_required(values)
                if missing:
                    labels = ', '.join(field_label(field) for field in missing)
                    raise ValueError(f'Row {item["row"]}: missing required fields: {labels}. No candidates were imported.')
                if not valid_email(values.get('email')):
                    raise ValueError(f'Row {item["row"]}: a valid email is required for the outreach list. No candidates were imported.')
                values.update(outreach_import_reviewed_at=now(), outreach_import_reviewed_by=actor)
            identity_changed = old and any(k in item['changes'] for k in ('name', 'organization'))
            if identity_changed:
                values.update(qualification='review', ownership_status='unknown', ownership_evidence='')
            from .provenance import import_origin, source_info, preserve_source
            values['id'] = item['id']
            if manual:
                values['import_origin'] = 'Manual entry'
            else:
                values.update(imported_at=now(), import_filename=plan['filename'],
                              import_origin=import_origin(old or {}) or 'File import')
            if add_to_outreach and not manual and any(source_info(values).values()):
                values = preserve_source(values, old)
                values.update(source_review_required=False, source_review_reason='', source_reviewed_at=now(), source_reviewed_by=actor)
            if not old:
                values.update(qualification='review', ownership_status='unknown', verification_status='not_checked')
                values.update(email)
                if TEST_MODE or (manual and is_test_instance()):
                    values['fictitious'] = True
            member = conn.execute(select(outreach).where(outreach.c.workspace == workspace, outreach.c.id == item['id'])).mappings().first()
            values = assess(workspace, values)
            store._put(conn, candidates, workspace, values, expected=item['revision'], replace_source=add_to_outreach,
                       audit_change=audit_change)
            if member and not store.immediate_outreach:
                ready = store.decode(member)
                changed = changed_contact(ready, {**item['changes'], **eligibility, **email})
                if add_to_outreach:
                    changed.update(outreach_import_reviewed_at=values['outreach_import_reviewed_at'],
                                   outreach_import_reviewed_by=actor)
                    for field in ('source_review_required', 'source_review_reason', 'source_reviewed_at', 'source_reviewed_by'):
                        if field in values:
                            changed[field] = values[field]
                    changed = preserve_source(changed, values)
                if identity_changed:
                    changed.update(qualification='review', ownership_status='unknown', ownership_evidence='')
                store._put(conn, outreach, workspace, assess(workspace, changed), expected=ready['_revision'],
                           replace_source=add_to_outreach, audit_change=audit_change)
            elif add_to_outreach and not member:
                from .readiness import admissible
                if admissible(values):
                    if conflict := store._try_add_outreach(conn, workspace, values, audit_change):
                        counts['outreach_excluded'] += 1
                        counts['outreach_email_conflicts'].append(describe_email_conflict(values, conflict.names))
                    else:
                        counts['outreach_added'] += 1
                else:
                    counts['outreach_excluded'] += 1
            counts['updated' if old else 'added'] += 1
        audit_change.write(conn)
        if manual:
            store._put(conn, activity, workspace, {'id': str(uuid.uuid4()), 'actor': actor, 'at': now(),
                'title': 'Candidate added manually', 'detail': rows[0]['name'], 'candidate_id': rows[0]['id']})
            return counts
        receipt = {'id': str(uuid.uuid4()), 'filename': plan['filename'], 'sha256': plan['checksum'], 'actor': actor,
                   'at': now(), 'reviewed_for_outreach': bool(add_to_outreach), **counts}
        receipt['changes'] = [{'id': row['id'], 'file_row': row['row'], 'before': row['before'], 'after': row['changes']} for row in rows]
        store._put(conn, imports, workspace, receipt)
        store._put(conn, activity, workspace, {**receipt, 'id': str(uuid.uuid4()), 'title': 'Candidates imported',
                   'detail': f"{counts['added']} added; {counts['updated']} updated; {counts['skipped']} skipped · {plan['filename']}"})
    return counts
