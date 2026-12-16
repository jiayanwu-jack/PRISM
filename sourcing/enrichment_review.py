"""Candidate comparisons and explicit, atomic decisions on enrichment proposals."""
from copy import deepcopy
import hashlib
import json
import uuid

from sqlalchemy import select

from .candidate_columns import pool_columns
from .judge_history import pool_label as judge_history_label
from .contact_actions import MAILBOX_FIELDS
from .domain import candidate_status, changed_contact, now, valid_email, norm
from .eligibility import assess, validate_evidence, whole_experience_years
from .enrichment_report import PROFILE_LABELS
from .enrichment_quality import (equivalent, useful_title, missing, title_addition,
    verification_resolution, grouped_findings, value_key)
from .founder_discovery import missing_founder
from .judge_types import judge_type_label
from .profile_enrichment import append_evidence, merge_enrichment
from .provenance import source_view
from .store import activity, candidates, jobs, sources, ConflictError
from .table import email_reliability, table_rows
from outreach.reliability import email_value_tooltips


FIELD_COLUMNS = {'title': 'name', 'linkedin_url': 'name', 'organization_url': 'organization',
    'organization': 'organization', 'country': 'country', 'sector': 'sector'}
TERMINAL = {'completed', 'partial', 'failed', 'cancelled'}


def proposal_id(candidate_id, kind, field, value):
    key = json.dumps([candidate_id, kind, field, ' '.join(str(value).split()).casefold()], ensure_ascii=False)
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def _change(candidate_id, finding, result, prospective):
    kind, field, value = finding['kind'], finding['field'], finding['value']
    if field == 'sector':
        from .sectors import mapped_labels
        value = '; '.join(mapped_labels(value)) or str(value or '').strip()
        if not value:
            return None
    record = deepcopy(finding.get('record') or {})
    change = {'candidate_id': candidate_id, 'value': value, 'label': finding['label']}
    if kind in {'sector', 'profile'} and field in PROFILE_LABELS:
        change.update(kind='field', field=field, column=FIELD_COLUMNS[field], payload={field: value}, record=record)
    elif kind in {'email', 'inferred_email', 'verification'}:
        address = str(result.get('email') or '').strip().casefold()
        if not valid_email(address):
            return None
        mailbox = kind != 'verification' or address != str(result.get('_pool_email') or '').casefold()
        change.update(kind='mailbox' if mailbox else 'verification', field='email' if mailbox else 'verification_status',
            column='email' if mailbox else 'reliability_verification', address=address,
            value=address if mailbox else value,
            payload={key: deepcopy(prospective[key]) for key in MAILBOX_FIELDS if key in prospective})
    elif kind in {'eligibility', 'experience'} and record:
        field = 'founder_eligibility' if kind == 'eligibility' else 'judge_experience'
        change.update(kind='evidence', field=field, column='eligibility_label' if kind == 'eligibility' else 'experience_label', record=record)
        if kind == 'experience' and record.get('experience_scope') == 'total':
            change['column'] = 'total_experience_label'
    elif kind == 'category' and record.get('category'):
        change.update(kind='category', field='judge_category', column='judge_category_label', record=record)
    elif kind == 'founder' and record.get('name'):
        change.update(kind='founder', field='founder_relationships', column='name', record=record)
    else:
        return None
    identity_value = finding['value'] if field == 'sector' else change.get('address', change['value'])
    change['id'] = proposal_id(candidate_id, change['kind'], change['field'], identity_value)
    return change


def _evidence_conflict(current, change):
    incoming, field = change['record'], change['field']
    for old in current.get(field) or []:
        if field == 'founder_eligibility':
            if norm(old.get('name')) != norm(incoming.get('name')):
                continue
            if old.get('university') and incoming.get('university') and norm(old['university']) != norm(incoming['university']):
                continue
            keys = ('status', 'graduation_year', 'graduation_date', 'student_event_year')
            old_year = str(old.get('graduation_date') or old.get('graduation_year') or '')[:4]
            new_year = str(incoming.get('graduation_date') or incoming.get('graduation_year') or '')[:4]
            if old_year and new_year and old_year != new_year:
                return True
        else:
            if any(norm(old.get(k)) != norm(incoming.get(k)) for k in ('role', 'organization', 'category')):
                continue
            keys = ('start_date', 'end_date', 'reported_years')
            if old.get('ongoing') and incoming.get('end_date'):
                return True
        if any(not missing(old.get(k)) and not missing(incoming.get(k)) and str(old[k]) != str(incoming[k]) for k in keys):
            return True
    return False


def nonconflicting(workspace, current, base, change):
    kind, field = change['kind'], change['field']
    if kind == 'field':
        if field == 'sector' and current.get('sector_manual'):
            return False
        if current.get(field) != base.get(field):
            return False
        return missing(current.get(field)) or field == 'title' and title_addition(current.get(field), change['value'])
    if kind == 'mailbox':
        return not str(current.get('email') or '').strip() and current.get('email') == base.get('email')
    if kind == 'category':
        return missing(current.get(field)) and not current.get('judge_category_reviewed') and current.get(field) == base.get(field)
    if kind == 'founder':
        return missing_founder(current.get('name', ''), current.get('organization', '')) and current.get('name') == base.get('name')
    if kind == 'evidence':
        if current.get(field) != base.get(field) or _evidence_conflict(current, change):
            return False
        future = apply_change(workspace, current, change)
        old_status = current.get('eligibility_status') or current.get('qualification')
        return old_status not in {'qualified', 'not_qualified'} or future['eligibility_status'] == old_status
    return False


def stage_enrichment(workspace, current, base, result, action, *, job_id, previous_results=()):
    """Save compatible facts automatically and retain genuine conflicts for review."""
    prospective, event = merge_enrichment(workspace, current, base, result, action, job_id=job_id)
    event['review_version'] = 2
    event['changes'] = []
    saved = deepcopy(current)
    identity_changed = any(norm(current.get(k)) != norm(base.get(k)) for k in ('name', 'organization'))
    email_changed = current.get('email', '') != base.get('email', '')
    seen_proofs = {(item['kind'], item['field'], value_key(item['field'], item['value']), p.get('source_url'), p.get('evidence'))
        for item in grouped_findings(previous_results) if item['candidate_id'] == current['id']
        for p in item.get('corroborating_sources', [])}
    event['findings'] = grouped_findings([{'id': current['id'], 'name': current.get('name'), 'findings': event['findings']}])
    event['findings'] = [item for item in event['findings'] if not item.get('context') or any(
        (item['kind'], item['field'], value_key(item['field'], item['value']), p.get('source_url'), p.get('evidence')) not in seen_proofs
        for p in item.get('corroborating_sources', []))]
    if not identity_changed:
        for finding in event['findings']:
            if finding['kind'] == 'founder' and finding.get('context'):
                saved['founder_relationships'] = append_evidence(saved.get('founder_relationships'), finding.get('supporting_records') or [finding['record']])
    candidates_for_change = []
    for finding in event['findings']:
        if finding.get('new') and finding['kind'] != 'verification' and not identity_changed and not (email_changed and finding['kind'] in {'email', 'inferred_email'}):
            change = _change(current['id'], finding, {**result, '_pool_email': current.get('email', '')}, prospective)
            if change:
                finding['proposal_id'] = change['id']
                candidates_for_change.append((finding, change))
    for finding, change in candidates_for_change:
        alternatives = {value_key(change['field'], other['value']) for _, other in candidates_for_change if other['field'] == change['field']}
        try:
            ambiguous = len(alternatives) > 1 and change['kind'] in {'field', 'category', 'mailbox', 'founder'}
            evidence_conflict = change['kind'] == 'evidence' and (_evidence_conflict(saved, change) or any(
                _evidence_conflict({change['field']: [other['record']]}, change)
                for _, other in candidates_for_change if other is not change and other['kind'] == 'evidence' and other['field'] == change['field']))
            automatic = not ambiguous and not evidence_conflict and nonconflicting(workspace, current, base, change)
            if automatic:
                auto = deepcopy(change)
                if auto['kind'] == 'evidence':
                    auto['record'].update(reviewed_by='Automatic enrichment', reviewed_at=now(), review_basis='Non-conflicting source-backed information')
                saved = apply_change(workspace, saved, auto)
                change['resolution'] = 'automatic'
            finding['status'] = 'Updated automatically' if automatic else 'Awaiting your decision'
        except ValueError:
            finding['status'] = 'Needs review in Edit'
        event['changes'].append(change)
    if action == 'Verify email' and result.get('email'):
        check_finding = next((f for f in event['findings'] if f['kind'] == 'verification'), {})
        resolution = verification_resolution(current.get('verification_status'), result.get('verification_status'))
        if identity_changed or email_changed or any(current.get(k) != base.get(k) for k in ('verification_status', 'verified_at')):
            resolution = 'history'
        same_address = str(result['email']).casefold() == str(current.get('email') or '').casefold()
        payload = {k: deepcopy(result[k]) for k in MAILBOX_FIELDS if k in result}
        check = {'address': result['email'], 'verification_status': result.get('verification_status', 'unknown'),
            'method': result.get('verification_method', ''), 'at': result.get('verified_at') or now(),
            'detail': result.get('verification_detail', ''), 'value': check_finding.get('value', result['email']),
            'disposition': 'Recorded check'}
        if same_address and resolution in {'automatic', 'refresh'}:
            verification = {'kind': 'verification', 'payload': payload}
            saved = apply_change(workspace, saved, verification)
            check['disposition'] = 'Saved automatically' if resolution == 'automatic' else 'Check date refreshed automatically'
            if result.get('verification_status') not in {'unknown', 'verification_failed'} and not equivalent('verification_status', current.get('verification_status'), result.get('verification_status')) and check_finding:
                change = _change(current['id'], check_finding, {**result, '_pool_email': current.get('email')}, prospective)
                change['resolution'] = 'automatic'
                event['changes'].append(change)
                check_finding.update(proposal_id=change['id'], status='Updated automatically')
        elif same_address and resolution == 'conflict' and check_finding:
            change = _change(current['id'], check_finding, {**result, '_pool_email': current.get('email')}, prospective)
            event['changes'].append(change)
            check_finding.update(proposal_id=change['id'], status='Awaiting your decision')
            check.update(proposal_id=change['id'], disposition='Conflicting result needs review')
        elif not same_address and not identity_changed and not email_changed and check_finding:
            # The check belongs to a proposed replacement email. Keep it bundled
            # with that address, never apply it to the existing mailbox.
            change = _change(current['id'], check_finding, {**result, '_pool_email': current.get('email')}, prospective)
            event['changes'].append(change)
            check['disposition'] = 'With proposed email'
            check_finding['proposal_id'] = change['id']
        else:
            check['disposition'] = 'Previous result retained; retry was inconclusive or less informative'
        attempts = deepcopy(current.get('email_verification_attempts') or [])
        for attempt in result.get('email_verification_attempts') or [payload]:
            entry = {k: attempt.get(k) for k in ('verification_method', 'verification_status', 'verification_detail', 'verified_at')}
            entry['email'] = result['email']
            if entry not in attempts:
                attempts.append(entry)
        saved['email_verification_attempts'] = attempts[-100:]
        saved['last_email_verification_attempt'] = check
        event['verification_attempt'] = check
        if check_finding:
            check_finding.update(new=False, context=True)
            if not check_finding.get('proposal_id'):
                check_finding['status'] = check['disposition']
    event['automatic_identity'] = {k: saved.get(k) for k in ('name', 'organization', 'email') if saved.get(k) != current.get(k)}
    if action == 'Profile research' and event['findings'] and not identity_changed:
        saved['profile_research_completed'] = True
    if action == 'Profile research' and (website := result.get('website_check')):
        event['website_check'] = {key: value for key, value in website.items() if key != 'website_research_state'}
        if not identity_changed and current.get('organization_url') == base.get('organization_url'):
            if 'website_research_state' in website:
                saved['website_research_state'] = website['website_research_state']
            if website.get('organization_domain_status') != 'confirmed' and not saved.get('organization_url'):
                saved.update(event['website_check'])
            elif match := next((item for item in result.get('profile_findings', []) if item.get('website_confirmed')
                               and item['value'] == saved.get('organization_url')), None):
                saved.update(organization_domain_status='confirmed', website_discovery_note='',
                             organization_url_source=match['source_url'], organization_url_evidence=match['evidence'],
                             organization_url_checked_at=match['collected_at'])
    pending = sum(c.get('resolution') != 'automatic' for c in event['changes'])
    event['conflicts'] = [message for message in event.get('conflicts', []) if 'edited during research' in message]
    event['conflicts'].extend(dict.fromkeys(c['label'] + ' needed a decision when this search finished.'
        for c in event['changes'] if c.get('resolution') != 'automatic'))
    event['outcome'] = ('Conflicting information needs review' if pending else 'New information saved automatically' if event['changes']
        else 'Email check recorded' if event.get('verification_attempt') else 'Supporting evidence recorded' if event['findings'] else 'No new information found')
    saved['profile_enrichment_history'] = [*(current.get('profile_enrichment_history') or []), event][-100:]
    saved['profile_enrichment_summary'] = event
    return saved, event


def changes_for_run(run, records):
    """Coalesce email discovery and its subsequent verification into one decision."""
    merged = {}
    for result in run.get('enrichment_results') or []:
        current = records.get(result['id'])
        if not current:
            continue
        changes = result.get('changes')
        if changes is None:
            # Historical scalar discoveries are still reviewable. Do not invent
            # structured education/career evidence from a display sentence.
            changes = []
            for finding in result.get('findings') or []:
                if not finding.get('new'):
                    continue
                finding = deepcopy(finding)
                evidence_fields = {'eligibility': ('founder_eligibility', 'eligibility_label'),
                    'experience': ('judge_experience', 'experience_label'),
                    'category': ('category_suggestions', 'judge_category_label'),
                    'founder': ('founder_relationships', 'name')}
                if finding['kind'] in evidence_fields and not finding.get('record'):
                    target, column = evidence_fields[finding['kind']]
                    finding['record'] = next((deepcopy(old) for old in current.get(target) or []
                        if old.get('source_url') == finding.get('source_url') and old.get('evidence') == finding.get('evidence')), {})
                payload = {'email': finding['value'], 'email_origin': 'inferred' if finding['kind'] == 'inferred_email' else 'published',
                    'email_source_url': finding.get('source_url', ''), 'verification_status': 'not_checked'}
                prospective = changed_contact(current, {'email': payload['email']})
                prospective.update(payload)
                change = _change(result['id'], finding, {**payload, '_pool_email': current.get('email', '')}, prospective)
                if change:
                    change['historical'] = True
                    changes.append(change)
                elif finding['kind'] in evidence_fields or finding['kind'] == 'verification':
                    column = evidence_fields.get(finding['kind'], ('verification_status', 'reliability_verification'))[1]
                    changes.append({'id': proposal_id(result['id'], 'reference', finding['field'], finding['value']),
                        'candidate_id': result['id'], 'kind': 'reference', 'field': finding['field'],
                        'column': column, 'value': finding['value'], 'label': finding['label'], 'historical': True})
        for change in changes:
            if change['kind'] == 'field' and change.get('field') == 'sector':
                from .sectors import mapped_labels
                raw_value = change.get('payload', {}).get('sector', change['value'])
                value = '; '.join(mapped_labels(raw_value)) or str(raw_value or '').strip()
                if not value:
                    continue
                # Keep the saved proposal ID and decisions for old runs.
                change = {**deepcopy(change), 'value': value,
                          'payload': {**change.get('payload', {}), 'sector': value}}
            decision = (run.get('review_decisions') or {}).get(change['id'], {}).get('decision')
            automatic = change.get('resolution') == 'automatic'
            if change['kind'] == 'field':
                if change['field'] == 'title' and not useful_title(change['value']):
                    continue
                if not automatic and not decision and equivalent(change['field'], current.get(change['field']), change['payload'][change['field']]):
                    continue
            if change['kind'] == 'founder' and not automatic and not missing_founder(current.get('name', ''), current.get('organization', '')):
                continue
            if change['kind'] == 'verification' and not automatic and not decision and verification_resolution(
                    current.get('verification_status'), change.get('payload', {}).get('verification_status')) in {'refresh', 'history'}:
                continue
            previous = merged.get(change['id'], {})
            merged[change['id']] = {**previous, **deepcopy(change),
                'payload': {**previous.get('payload', {}), **deepcopy(change.get('payload', {}))}}
    return list(merged.values())


def apply_change(workspace, row, change):
    updated = deepcopy(row)
    kind = change['kind']
    if kind == 'field':
        field = change['field']
        if field not in PROFILE_LABELS:
            raise ValueError('This profile field cannot be updated from research.')
        updated[field] = change['payload'][field]
        if change.get('record'):
            if field == 'organization_url' and change['record'].get('website_confirmed'):
                proof = change['record']
                updated.update(organization_domain_status='confirmed', website_discovery_note='',
                               organization_url_source=proof['source_url'], organization_url_evidence=proof['evidence'],
                               organization_url_checked_at=proof['collected_at'])
            findings = deepcopy(updated.get('profile_findings') or [])
            if not any(all(old.get(k) == change['record'].get(k) for k in ('field', 'value', 'source_url')) for old in findings):
                findings.append(deepcopy(change['record']))
            updated['profile_findings'] = findings
        updated['profile_research_completed'] = True
    elif kind in {'mailbox', 'verification'}:
        payload = change['payload']
        if not valid_email(payload.get('email')):
            raise ValueError('The proposed email address is invalid.')
        if kind == 'verification' and str(updated.get('email') or '').casefold() != payload['email'].casefold():
            raise ConflictError('The email address changed. Reopen the results before applying its verification.')
        if kind == 'mailbox':
            updated = changed_contact(updated, {'email': payload['email']})
        allowed = MAILBOX_FIELDS if kind == 'mailbox' else ('verification_status', 'verified_at', 'verification_method', 'verification_detail', 'email_verification_attempts')
        updated.update({key: deepcopy(value) for key, value in payload.items() if key in allowed})
    elif kind == 'evidence':
        field = change['field']
        if field != ('founder_eligibility' if workspace == 'founders' else 'judge_experience'):
            raise ValueError('This evidence does not belong to the current workspace.')
        evidence = {**deepcopy(change['record']), 'reviewed': True}
        existing = deepcopy(updated.get(field) or [])
        # The same source may already be saved as unreviewed evidence.
        matching = next((old for old in existing if all(old.get(k) == evidence.get(k)
            for k in ('name', 'role', 'organization', 'source_url', 'evidence'))), None)
        if matching is not None:
            matching.update(evidence)
            updated[field] = existing
        else:
            updated[field] = append_evidence(existing, [evidence])
    elif kind == 'category':
        updated.update(judge_category=change['record']['category'], judge_category_reviewed=True)
        updated['category_suggestions'] = append_evidence(updated.get('category_suggestions'), [change['record']])
    elif kind == 'founder':
        record = change['record']
        updated['profile_research_completed'] = True
        updated['founder_relationships'] = append_evidence(updated.get('founder_relationships'), [record])
        if missing_founder(updated.get('name', ''), updated.get('organization', '')):
            updated.update(name=record['name'], founder_evidence=record.get('evidence', ''),
                founder_source_url=record.get('source_url', ''), founder_discovery_status='identified')
    else:
        raise ValueError('This older finding needs review in Edit or a fresh enrichment run.')
    validate_evidence(workspace, updated)
    return assess(workspace, updated)


def review_change(store, workspace, job_id, proposal, decision, actor, expected_revision):
    from prism.candidate_audit import CandidateAudit
    if decision not in {'update', 'reject'}:
        raise ValueError('Choose Update or Reject.')
    with store.engine.begin() as conn:
        raw = conn.execute(select(jobs).where(jobs.c.workspace == workspace, jobs.c.id == job_id)).mappings().first()
        if not raw:
            raise ValueError('This research run is no longer available.')
        run = store.decode(raw)
        if run.get('actor') != actor or run.get('status') not in TERMINAL:
            raise ValueError('Only your finished research runs can be reviewed here.')
        decisions = dict(run.get('review_decisions') or {})
        if proposal in decisions:
            if decisions[proposal]['decision'] == decision:
                return  # Retransmitted component event: never apply twice.
            raise ValueError('This finding already has a saved decision.')
        ids = {result['id'] for result in run.get('enrichment_results') or []}
        records = {r['id']: r for r in (store.decode(row) for row in conn.execute(select(candidates).where(
            candidates.c.workspace == workspace, candidates.c.id.in_(ids))).mappings()) if not r.get('deleted_at')}
        change = next((item for item in changes_for_run(run, records) if item['id'] == proposal), None)
        if not change:
            raise ValueError('This finding or candidate is no longer available.')
        if change.get('resolution') == 'automatic':
            raise ValueError('This non-conflicting finding was already saved automatically.')
        current = records[change['candidate_id']]
        if decision == 'update':
            if current['_revision'] != expected_revision:
                raise ConflictError('This candidate changed after the comparison was shown. Review the refreshed values and try again.')
            updated = apply_change(workspace, current, change)
            if change.get('field') == 'sector':
                updated['sector_manual'] = True
            audit_change = CandidateAudit(workspace, actor, 'Profile enrichment review', run_id=job_id)
            store._put(conn, candidates, workspace, updated, expected=expected_revision, audit_change=audit_change)
            audit_change.write(conn)
        decisions[proposal] = {'decision': decision, 'actor': actor, 'at': now(),
            'candidate_id': current['id'], 'field': change['field'], 'value': change['value']}
        run['review_decisions'] = decisions
        store._put(conn, jobs, workspace, run, expected=run['_revision'], status=run['status'], actor=run['actor'])
        store._put(conn, activity, workspace, {'id': str(uuid.uuid4()), 'actor': actor, 'at': now(),
            'title': 'Enrichment finding ' + ('updated' if decision == 'update' else 'rejected'),
            'detail': (current.get('name') or current['id']) + ' · ' + change['label']})


def pool_view(workspace, row, catalog=()):
    result = source_view(assess(workspace, row), catalog)
    result['readiness'] = candidate_status(result)
    result['judge_category_label'] = judge_type_label(result.get('judge_category'))
    result['judge_history_label'] = judge_history_label(result) if workspace == 'judges' else ''
    result['experience_label'] = whole_experience_years(result.get('relevant_experience_months') or None)
    result['total_experience_label'] = whole_experience_years(result.get('total_experience_months') or None)
    return result


def comparison_rows(store, workspace, run):
    ids = list(dict.fromkeys([*(run.get('result_ids') or []), *(r['id'] for r in run.get('enrichment_results') or [])]))
    records = {r['id']: r for r in store.list(candidates, workspace, ids=ids)}
    catalog = store.list(sources, workspace, include_deleted=True)
    columns = pool_columns(workspace, email_source_column=True)
    rows = table_rows([pool_view(workspace, row, catalog) for row in records.values()], columns)
    by_id = {row['id']: row for row in rows}
    changes = changes_for_run(run, records)
    decisions = run.get('review_decisions') or {}
    for change in changes:
        current, row = records[change['candidate_id']], by_id[change['candidate_id']]
        decision = decisions.get(change['id'], {}).get('decision')
        validation_error = ''
        try:
            prospective = current if change['kind'] == 'reference' or change.get('resolution') == 'automatic' else apply_change(workspace, current, change)
        except ValueError as exc:
            prospective, validation_error = current, str(exc)
        view = pool_view(workspace, prospective, catalog)
        column = change['column']
        value = change['value']
        if change['kind'] == 'field' and change['field'] not in columns.values():
            value = change['label'] + ': ' + value
        elif change['kind'] == 'evidence':
            summary = view.get(column)
            value = str(summary if summary not in (None, '') else 'Needs review') + ' · ' + value
        elif change['kind'] == 'category':
            value = view['judge_category_label']
        elif change['kind'] == 'verification':
            value = email_reliability(prospective)[1]
        status = {'update': 'Updated', 'reject': 'Rejected'}.get(decision,
            'Updated automatically' if change.get('resolution') == 'automatic' else '')
        if validation_error and not status:
            status = 'Needs Edit: ' + validation_error
        if change['kind'] == 'reference':
            status = status or 'Review in Edit'
        if change.get('historical') and not status and change['kind'] == 'field' and current.get(change['field']) == change['payload'][change['field']]:
            status = 'Already in pool'
        if change.get('historical') and not status and change['kind'] == 'mailbox' and current.get('email', '').casefold() == change['address']:
            status = 'Already in pool'
        prospective_source, prospective_check = email_reliability(prospective)
        explanations = email_value_tooltips(prospective_source, prospective_check, prospective.get('verification_status', ''))
        item = {'id': change['id'], 'value': value, 'status': status, 'controls': not status,
                'tooltip': explanations.get(column, '')}
        row.setdefault('_proposals', {}).setdefault(column, []).append(item)
        if change['kind'] == 'mailbox':
            email_source, email_check = email_reliability(prospective)
            for extra_column, extra_value in (('reliability_source', email_source), ('reliability_verification', email_check)):
                if extra_value and str(row.get(extra_column) or '') != extra_value:
                    row['_proposals'].setdefault(extra_column, []).append({**item, 'value': extra_value, 'controls': False,
                        'status': status or 'With proposed email', 'tooltip': explanations.get(extra_column, '')})
    return rows, columns, {id: row['_revision'] for id, row in records.items()}, changes
