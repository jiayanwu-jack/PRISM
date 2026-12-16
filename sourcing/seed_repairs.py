"""Narrow, recoverable corrections to inherited seed catalogue entries."""
import json
import uuid

from sqlalchemy import delete, select, update

from .domain import now
from .startup_roster import source_scan_key
from .store import activity, imports, locks, pending, preferences, sources

BIRMINGHAM_OLD_URL = 'https://pure-oai.bham.ac.uk/ws/portalfiles/portal/10388392/New_development.pdf'
BIRMINGHAM_PORTFOLIO_URL = 'https://www.birmingham.ac.uk/collaborate/enterprise/intellectual-property-and-licensing/spin-out-companies'
BIRMINGHAM_SOURCE_NAME = 'University of Birmingham — Spin-out companies'


def repair_birmingham_seed(store):
    """Replace the known paper URL, retaining IDs and a complete repair receipt.

    User-corrected or deleted sources are left alone. Only unapproved results
    actually attributed to the old document are removed from the review queue.
    """
    repaired = 0
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        matches = conn.execute(select(sources).where(sources.c.workspace == 'founders',
            sources.c.payload.contains(BIRMINGHAM_OLD_URL))).mappings().all()
        for raw in matches:
            source = store.decode(raw)
            if (source.get('deleted_at') or source.get('url') != BIRMINGHAM_OLD_URL
                    or source.get('organization') != 'University of Birmingham'):
                continue
            discarded = []
            for result in conn.execute(select(pending).where(pending.c.workspace == 'founders',
                    pending.c.kind == 'candidate')).mappings().all():
                row = store.decode(result)
                if (row.get('source_id') == source['id']
                        and (row.get('discovery_source_url') or row.get('source_url')) == BIRMINGHAM_OLD_URL):
                    discarded.append(row)
                    conn.execute(delete(pending).where(pending.c.id == result['id'],
                                                       pending.c.revision == result['revision']))
            progress_key = source_scan_key('founders', source['id'])
            old_progress = conn.execute(select(preferences.c.payload).where(preferences.c.id == progress_key)).scalar()
            conn.execute(delete(preferences).where(preferences.c.id == progress_key))
            at = now()
            corrected = {**source, 'name': BIRMINGHAM_SOURCE_NAME, 'url': BIRMINGHAM_PORTFOLIO_URL,
                'resolved_url': BIRMINGHAM_PORTFOLIO_URL, 'source_type': 'University spin-offs',
                'source_review_required': False, 'source_review_reason': '', 'source_quality_check_version': 2,
                'source_reviewed_at': at, 'source_reviewed_by': 'PRISM seed correction',
                'source_observed_at': at}
            corrected.pop('candidate_count', None)
            store._put(conn, sources, 'founders', corrected, expected=source['_revision'])
            store._put(conn, imports, 'founders', {'id': str(uuid.uuid4()), 'at': at,
                'kind': 'seed_source_repair', 'source_id': source['id'], 'previous_source': source,
                'replacement_url': BIRMINGHAM_PORTFOLIO_URL, 'discarded_pending_results': discarded,
                'previous_progress': json.loads(old_progress) if old_progress else None})
            store._put(conn, activity, 'founders', {'id': str(uuid.uuid4()), 'at': at, 'actor': 'local',
                'title': 'Birmingham seed source corrected',
                'detail': f'Replaced a research publication with the official spin-out portfolio; '
                          f'{len(discarded)} unrelated unapproved result(s) removed. Previous data retained in the repair receipt.'})
            repaired += 1
    return repaired
