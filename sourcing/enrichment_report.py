"""Run-specific information snapshots and discovery counts, independent of later edits."""
import json
from copy import deepcopy

from .domain import valid_email, web_url
from .eligibility import reported_experience_label
from .judge_types import judge_type_label
from prism.policies.judge.config import canonical_category
from .enrichment_quality import equivalent, useful_title, title_parts, value_key


PROFILE_LABELS = {'title': 'Job title', 'organization': 'Organisation', 'sector': 'Sector',
    'country': 'Country/region', 'organization_url': 'Organisation website', 'linkedin_url': 'LinkedIn profile'}
SUMMARY_LABELS = {'email': 'Emails found', 'sector': 'Sector details found',
    'eligibility': 'Eligibility details found', 'experience': 'Experience details found',
    'category': 'Judge categories found', 'profile': 'Other profile details found',
    'founder': 'Founder identities found', 'inferred_email': 'Emails inferred',
    'verification': 'Email checks completed'}


def _key(value):
    if isinstance(value, dict):
        return json.dumps({k: _key(v) for k, v in value.items()}, sort_keys=True)
    return ' '.join(str(value or '').split()).casefold()


def information_found(base, result, saved, action, *, identity_changed=False):
    """Capture only the current action's results, marking pre-existing facts explicitly."""
    findings = []

    def add(kind, field, value, item, known, status):
        if not value:
            return
        findings.append({'kind': kind, 'field': field, 'label': PROFILE_LABELS.get(field, field),
            'value': str(value), 'new': not known and not identity_changed,
            'status': 'Not applied · candidate identity changed' if identity_changed else 'Already known' if known else status,
            'source_url': web_url(item.get('source_url')), 'evidence': item.get('evidence', ''), 'record': deepcopy(item)})

    if action == 'Profile research':
        for item in result.get('profile_findings') or []:
            field, value = item.get('field'), item.get('value')
            if field not in PROFILE_LABELS or not value:
                continue
            if field == 'title' and not useful_title(value):
                continue
            known = equivalent(field, base.get(field), value) or any(
                old.get('field') == field and equivalent(field, old.get('value'), value)
                for old in base.get('profile_findings') or [])
            if field == 'title' and base.get(field):
                known = known or set(title_parts(value)).issubset(set(title_parts(base[field])))
            status = 'Saved' if equivalent(field, saved.get(field), value) else 'Needs review · existing value kept'
            add('sector' if field == 'sector' else 'profile', field, value, item, known, status)

    groups = []
    if action in {'Profile research', 'Eligibility & experience'}:
        groups.append(('founder_relationships', 'founder', 'Founder identity', ('name', 'organization')))
    if action == 'Eligibility & experience':
        groups.extend([
            ('founder_eligibility', 'eligibility', 'Eligibility evidence',
             ('name', 'university', 'status', 'graduation_year', 'graduation_date', 'student_event_year')),
            ('judge_experience', 'experience', 'Experience evidence',
             ('category', 'role', 'organization', 'start_date', 'end_date', 'ongoing', 'reported_years', 'experience_scope'))])
    if action == 'Judge category':
        groups.append(('category_suggestions', 'category', 'Judge category', ('category',)))
    for field, kind, label, keys in groups:
        for item in result.get(field) or []:
            known = any(all(_key(old.get(k)) == _key(item.get(k)) for k in keys)
                for old in base.get(field) or [])
            if kind == 'category':
                category = item.get('category', '')
                value = judge_type_label(category, category)
                known = known or canonical_category(base.get('judge_category')) == canonical_category(category)
                status = 'Needs review' if canonical_category(saved.get('judge_category')) == canonical_category(category) else 'Needs review · existing category kept'
            elif kind == 'eligibility':
                status_label = {'current_student': 'Current student', 'graduated': 'Graduated'}.get(item.get('status'), '')
                graduation = item.get('graduation_date') or item.get('graduation_year')
                value = ' · '.join(str(v) for v in (item.get('name'), item.get('university'),
                    status_label + (' ' + str(graduation) if graduation else ''),
                    'Student in ' + str(item['student_event_year']) if item.get('student_event_year') else '') if v)
                status = 'Needs review'
            elif kind == 'experience':
                dates = ' – '.join(str(v) for v in (item.get('start_date'),
                    item.get('end_date') or ('present' if item.get('ongoing') else '')) if v)
                years = (f"{reported_experience_label(item['reported_years'])} reported "
                         f"({item.get('experience_scope') or 'relevant'})") if item.get('reported_years') else ''
                value = ' · '.join(str(v) for v in (item.get('role'), item.get('organization'), dates, years) if v)
                status = 'Needs review'
            else:
                value = ' · '.join(str(v) for v in (item.get('name'), item.get('organization')) if v)
                status = 'Saved' if saved.get('name') == item.get('name') else 'Needs review'
            if not value:
                continue
            add(kind, label, value, item, known, status)
            if kind == 'founder':
                from .founder_discovery import missing_founder
                findings[-1]['identity_discovery'] = missing_founder(base.get('name', ''), base.get('organization', ''))
                if not findings[-1]['identity_discovery']:
                    findings[-1].update(new=False, context=True, label='Founder relationship', status='Supporting evidence')

    address = str(result.get('email') or '').strip()
    if action in {'Search email', 'Infer email'} and valid_email(address):
        changed = _key(base.get('email')) != _key(address)
        proof_fields = ('email_source_url', 'contact_source_url', 'source_observed_at', 'ownership_evidence', 'contact_evidence')
        fresh_proof = any(result.get(k) and result.get(k) != base.get(k) for k in proof_fields)
        if changed or fresh_proof:
            inferred = action == 'Infer email' or result.get('email_origin') == 'inferred'
            status = ('Inferred · unverified' if inferred else 'Saved · check email verification') if _key(saved.get('email')) == _key(address) else 'Not applied · existing email kept'
            add('inferred_email' if inferred else 'email', 'Inferred email' if inferred else 'Email', address,
                {'source_url': result.get('email_source_url') or result.get('contact_source_url'),
                 'evidence': result.get('ownership_evidence') or result.get('contact_evidence') or
                    ('Pattern: ' + result['inference_pattern'] if result.get('inference_pattern') else '')}, not changed, status)
    if action == 'Verify email' and valid_email(address) and (
            result.get('verified_at') and result.get('verified_at') != base.get('verified_at') or
            result.get('verification_status') != base.get('verification_status')):
        raw_status = str(result.get('verification_status') or 'unknown')
        verification = {'smtp_verified': 'SMTP verified', 'provider_verified': 'Provider verified', 'unknown': 'Inconclusive',
            'accept_all': 'Domain valid (catch-all)', 'mx_valid_unverified': 'Mailbox unconfirmed'}.get(
                raw_status, raw_status.replace('_', ' ').capitalize())
        applied = _key(saved.get('email')) == _key(address) and saved.get('verification_status') == result.get('verification_status')
        add('verification', 'Email verification', address + ' · ' + verification,
            {'evidence': ' · '.join(str(result.get(k) or '') for k in ('verification_method', 'verification_detail') if result.get(k))},
            False, 'Saved' if applied else 'Not applied · existing email kept')
    return findings


def discovery_counts(results):
    """Count each candidate/type/value once, including repeated sources or actions."""
    seen = {kind: set() for kind in SUMMARY_LABELS}
    for result in results:
        for item in result.get('findings') or []:
            kind = item.get('kind')
            if kind == 'verification' or kind == 'founder' and not item.get('identity_discovery'):
                continue
            if kind == 'profile' and item.get('field') == 'title' and not useful_title(item.get('value')):
                continue
            if item.get('new') and kind in seen:
                seen[kind].add((result['id'], item.get('field', ''), value_key(item.get('field', ''), item.get('value'))))
    return {kind: len(values) for kind, values in seen.items()}
