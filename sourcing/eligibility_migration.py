"""Restore omitted legacy evidence without treating old assessments as proof."""
import json
from collections import defaultdict

from sqlalchemy import select, update, insert

from prism.runtime import legacy_data_dir

from .config import PROJECT_DIR
from .domain import norm, now
from .eligibility import EVIDENCE_FIELDS, LEGACY_IMPORT_APPROVAL, POLICY, assess, extracted_founder
from .legacy import read_rows
from .store import candidates, outreach, locks, preferences

MIGRATION_KEY = 'eligibility_evidence_2027_v1'


def _legacy_index(project_dir):
    people, teams = defaultdict(list), defaultdict(list)
    root = legacy_data_dir('task1_startup_sourcing_system', project_dir)
    for raw in read_rows(root / 'founders.csv'):
        if norm(raw.get('founder_name')) and norm(raw.get('startup_name')):
            people[norm(raw['founder_name']), norm(raw['startup_name'])].append(raw)
    for raw in read_rows(root / 'candidates.csv'):
        try:
            founders = json.loads(raw.get('founders') or '[]')
        except (ValueError, TypeError):
            continue
        if not isinstance(founders, list):
            continue
        for person in founders:
            if not isinstance(person, dict) or not norm(person.get('name')):
                continue
            teams[norm(raw.get('startup_name'))].append({
                'name': person['name'], 'university': person.get('university') or '',
                'status': person.get('status') or 'unknown', 'graduation_year': person.get('graduation_year') or '',
                'graduation_date': person.get('graduation_date') or '', 'student_event_year': '',
                'evidence': person.get('evidence') or '', 'source_url': person.get('source_url') or '',
                'reviewed': False, 'restored_from': 'Task 1 candidates.csv'})
    return people, teams


def restore_founder(row, people, teams):
    result = dict(row)
    matches = people.get((norm(row.get('name')), norm(row.get('organization'))), [])
    # Preserve deliberate edits, including an explicitly empty evidence list.
    if 'founder_eligibility' not in result:
        restored = []
        for raw in matches:
            restored.append({**extracted_founder({**raw, 'name': raw['founder_name']}),
                             'restored_from': 'Task 1 founders.csv'})
        if row.get('eligibility_evidence') or row.get('graduation_year') or row.get('founder_status'):
            restored.insert(0, extracted_founder(row))
        restored.extend(teams.get(norm(row.get('organization')), []))
        seen = set()
        result['founder_eligibility'] = []
        for person in restored:
            signature = tuple(str(person.get(k) or '') for k in ('name', 'university', 'status', 'graduation_year', 'graduation_date', 'evidence', 'source_url'))
            if signature not in seen:
                result['founder_eligibility'].append(person)
                seen.add(signature)
    # Restore the direct person's omitted fields only when the originals agree.
    for key in ('founder_status', 'graduation_year', 'university', 'eligibility_evidence'):
        values = {str(raw.get(key) or '').strip() for raw in matches} - {''}
        if not result.get(key) and len(values) == 1:
            result[key] = next(iter(values))
    return result


def _migrate_legacy(store, project_dir=PROJECT_DIR):
    """One transaction, revision checks, and ordinary immediate outreach sync."""
    if store.pref(MIGRATION_KEY):
        store.eligibility_enabled = True
        return 0
    people, teams = _legacy_index(project_dir)
    count = 0
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        if conn.execute(select(preferences.c.id).where(preferences.c.id == MIGRATION_KEY)).first():
            store.eligibility_enabled = True
            return 0
        for workspace in ('founders', 'judges'):
            processed = set()
            for table in (candidates, outreach):
                records = conn.execute(select(table).where(table.c.workspace == workspace)).mappings().all()
                for raw in records:
                    row = store.decode(raw)
                    if row.get('deleted_at') or (table is outreach and row['id'] in processed):
                        continue
                    if table is candidates:
                        processed.add(row['id'])
                    if 'legacy_eligibility_assessment' not in row:
                        row['legacy_eligibility_assessment'] = {k: row.get(k) for k in
                            ('qualification', 'qualification_reason', 'team_eligibility', 'startup_eligibility_status',
                             'startup_eligibility_reason', 'seniority_score', 'seniority_tier') if k in row}
                    if workspace == 'founders':
                        row = restore_founder(row, people, teams)
                    row = assess(workspace, row)
                    store._put(conn, table, workspace, row, expected=raw['revision'])
                    count += 1
        conn.execute(insert(preferences).values(id=MIGRATION_KEY, payload=json.dumps({
            'policy': POLICY, 'at': now(), 'records': count,
            'source': 'Task 1 founders.csv and candidates.csv; exact person/organisation or organisation roster match',
            'restored_evidence_requires_review': True})))
    store.eligibility_enabled = True
    return count


def judge_reassessment_preview(rows, *, today=None):
    """Read-only preview; membership and send/history fields are untouched."""
    return [{
        'id': row['id'], 'name': row.get('name', ''), 'organization': row.get('organization', ''),
        'previous_status': row.get('eligibility_status') or row.get('qualification', ''),
        'previous_policy': row.get('eligibility_policy', ''),
        **{k: value for k, value in assess('judges', row, today=today).items()
           if k.startswith(('eligibility_', 'relevant_experience_', 'total_experience_'))},
        'on_outreach_list': row.get('outreach_list_status') == 'Outreach ready',
    } for row in rows if not row.get('deleted_at')]


def _reassess_import_approvals(store):
    key = 'evidence_only_import_eligibility_v1'
    if store.pref(key):
        return 0
    count = 0
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        if conn.execute(select(preferences.c.id).where(preferences.c.id == key)).first():
            return 0
        for table in (candidates, outreach):
            affected = select(table).where(table.c.payload.contains(f'"{LEGACY_IMPORT_APPROVAL}"', autoescape=True))
            for raw in conn.execute(affected).mappings().all():
                row = store.decode(raw)
                if not row.get(LEGACY_IMPORT_APPROVAL) or row.get('deleted_at'):
                    continue
                store._put(conn, table, raw['workspace'], assess(raw['workspace'], row), expected=raw['revision'])
                count += 1
        conn.execute(insert(preferences).values(id=key, payload=json.dumps({'at': now(), 'records': count})))
    return count


def migrate_eligibility(store, project_dir=PROJECT_DIR):
    count = _migrate_legacy(store, project_dir) + _reassess_import_approvals(store)
    key = 'judge_total_experience_2027_v1'
    if store.pref(key):
        return count
    changes = []
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        if conn.execute(select(preferences.c.id).where(preferences.c.id == key)).first():
            return count
        processed = set()
        for table in (candidates, outreach):
            for raw in conn.execute(select(table).where(table.c.workspace == 'judges')).mappings().all():
                row = store.decode(raw)
                if row.get('deleted_at') or (table is outreach and row['id'] in processed):
                    continue
                if table is candidates:
                    processed.add(row['id'])
                if row.get('eligibility_policy') == POLICY:
                    continue
                updated = assess('judges', row)
                updated['previous_judge_eligibility_assessment'] = {
                    k: row.get(k) for k in ('eligibility_policy', 'eligibility_status', 'eligibility_reason')}
                changes.append({'table': table.name, 'id': row['id'],
                                'previous': row.get('eligibility_status'), 'current': updated['eligibility_status']})
                store._put(conn, table, 'judges', updated, expected=raw['revision'])
        conn.execute(insert(preferences).values(id=key, payload=json.dumps({
            'policy': POLICY, 'at': now(), 'records': len(changes), 'changes': changes})))
    return count + len(changes)
