"""One-time transactional reassessment; identity, membership and history survive."""
import json
from collections import Counter

from sqlalchemy import select, update, insert, bindparam

from .domain import now
from .eligibility import EVIDENCE_FIELDS, POLICY as ELIGIBILITY_POLICY, assess
from .focus_areas import POLICY, classify
from .store import ConflictError, candidates, outreach, pending, locks, preferences

MIGRATION_KEY = POLICY + ':reassessment-v1'
ASSESSMENT_EVIDENCE = {*EVIDENCE_FIELDS, 'focus_review', 'focus_findings'}


def _batch(conn, table, changes):
    if not changes:
        return
    statement = update(table).where(table.c.id == bindparam('_id'),
        table.c.workspace == bindparam('_workspace'), table.c.revision == bindparam('_expected')).values(
        payload=bindparam('_payload'), updated_at=bindparam('_at'), revision=table.c.revision + 1)
    result = conn.execute(statement, changes)
    if result.rowcount != len(changes):
        raise ConflictError('A record changed during reassessment. Retry without overwriting that edit.')


def migrate_competition(store, *, verify=None):
    if store.pref(MIGRATION_KEY):
        return {}
    counts = Counter()
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        if conn.execute(select(preferences.c.id).where(preferences.c.id == MIGRATION_KEY)).first():
            return {}
        if verify:
            verify(conn, 'before')
        at = now()
        migrated_outreach = {}
        for workspace in ('founders', 'judges'):
            pool = {}
            for table in (candidates, outreach, pending):
                changes = []
                records = conn.execute(select(table).where(table.c.workspace == workspace)).mappings().all()
                for raw in records:
                    row = store.decode(raw)
                    if row.get('deleted_at') or table is pending and raw['kind'] != 'candidate':
                        continue
                    if table is outreach and row['id'] in pool:
                        origin = pool[row['id']]
                        if all(row.get(key) == origin.get(key) for key in ('name', 'organization', 'email')):
                            row.update({key: value for key, value in origin.items() if key in ASSESSMENT_EVIDENCE})
                        else:
                            # Retain both identities and assess their own saved
                            # evidence; this migration does not reconcile people.
                            counts[workspace + ':identity_links_for_review'] += 1
                    row.setdefault('previous_competition_assessment', {key: row.get(key) for key in
                        ('sector', 'qualification', 'qualification_reason', 'eligibility_policy', 'score', 'sector_fit_score')})
                    updated = classify(assess(workspace, row))
                    if workspace == 'judges':
                        from .legacy import qualify
                        ranked = qualify(workspace, updated)
                        updated.update({key: ranked[key] for key in ('score', 'sector_fit_score', 'seniority_score', 'seniority_tier')})
                    if table is candidates:
                        pool[row['id']] = updated
                    elif table is outreach:
                        from .readiness import issues, quality
                        reasons = issues(updated)
                        updated.update(outreach_quality=quality(updated), outreach_review_required=bool(reasons),
                            outreach_review_reasons=' '.join(item['reason'] for item in reasons))
                        migrated_outreach[workspace, row['id']] = updated
                    changes.append({'_id': raw['id'], '_workspace': workspace, '_expected': raw['revision'],
                        '_payload': json.dumps({k:v for k,v in updated.items() if not k.startswith('_')}, ensure_ascii=False, default=str), '_at': at})
                    # Report each person once, plus unmatched list-only records.
                    if table is candidates or table is outreach and row['id'] not in pool:
                        counts[workspace + ':records'] += 1
                        counts[workspace + ':focus_' + updated['focus_status']] += 1
                        counts[workspace + ':eligibility_' + updated['eligibility_status']] += 1
                        if row.get('eligibility_status') != updated['eligibility_status']:
                            counts[workspace + ':eligibility_changed'] += 1
                    if table is pending:
                        counts[workspace + ':pending_results'] += 1
                _batch(conn, table, changes)
        if store.immediate_outreach:
            # Update only already-linked current-list contacts. No identity or
            # membership reconciliation, contact creation, or history rewrite.
            from outreach.database import contacts, utcnow
            from .handoff import export_row
            from .outreach_sync import decode_metadata
            from .config import AUDIENCES
            by_audience = {audience: workspace for workspace, audience in AUDIENCES.items()}
            by_id = {(workspace, row.get('outreach_contact_id') or (row.get('outreach_original') or {}).get('contact_id')): row
                for (workspace, _), row in migrated_outreach.items()}
            patches = []
            for raw in conn.execute(select(contacts)).mappings():
                workspace = by_audience.get(raw['contact_type'])
                metadata = decode_metadata(raw.get('source_metadata'))
                candidate_id = metadata.get('prism_candidate_id') or metadata.get('candidate_id')
                row = migrated_outreach.get((workspace, candidate_id)) or by_id.get((workspace, raw['contact_id']))
                if not row or not raw.get('source_queue'):
                    continue
                if str(row.get('email') or '').strip().casefold() != str(raw['email']).strip().casefold():
                    raise ValueError('Current contact and candidate email differ; review before reassessment.')
                record = export_row(workspace, row, raw.get('source_rank') or 0)
                new_metadata = decode_metadata(record['source_metadata'])
                new_metadata['prism_candidate_id'] = row['id']
                fields = ('source_eligibility', 'source_contact_quality', 'qualification_reason', 'judge_suitability',
                          'outreach_tier', 'allowed_purposes', 'tier_reason', 'quality_policy')
                patches.append({'_contact_id': raw['id'], 'source_metadata': json.dumps({**metadata, **new_metadata}, ensure_ascii=False, default=str),
                    'updated_at': utcnow(), **{key: record.get(key) for key in fields}})
            if patches:
                conn.execute(update(contacts).where(contacts.c.id == bindparam('_contact_id')).values(
                    **{key: bindparam(key) for key in patches[0] if key != '_contact_id'}), patches)
        if verify:
            verify(conn, 'after')
        conn.execute(insert(preferences).values(id=MIGRATION_KEY, payload=json.dumps({
            'focus_policy': POLICY, 'eligibility_policy': ELIGIBILITY_POLICY, 'at': at,
            'counts': dict(counts), 'method': 'Saved evidence only; original sector, identity, membership and correspondence retained.'})))
    return dict(counts)
