"""Recover saved discovery provenance without web calls or guessed company links."""
from __future__ import annotations

import csv
import json
import uuid
from collections import defaultdict

from sqlalchemy import insert, select, update

from prism.runtime import legacy_data_dir

from .config import PROJECT_DIR
from .domain import norm, now, web_url
from .provenance import FIELDS, import_origin, source_view
from .store import activity, candidates, jobs, locks, outreach, preferences, sources

MARKER = 'source_provenance_repair_v1'


def read_csv(path):
    if not path.is_file():
        return []
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


class LegacySources:
    def __init__(self, project_dir=PROJECT_DIR):
        root = legacy_data_dir('task1_startup_sourcing_system', project_dir)
        self.people, self.ids, self.companies, self.seeds = (defaultdict(list) for _ in range(4))
        for number, row in enumerate(read_csv(root / 'founders.csv'), 2):
            self.people[(norm(row.get('founder_name')), norm(row.get('startup_name')))].append((number, row))
            if row.get('founder_id'):
                self.ids[row['founder_id']].append((number, row))
        for number, row in enumerate(read_csv(root / 'candidates.csv'), 2):
            self.companies[norm(row.get('startup_name'))].append((number, row))
        for row in read_csv(root / 'seed_sources.csv'):
            if row.get('ID'):
                self.seeds[row['ID']].append(row)

    def recover(self, row, catalog):
        identity = norm(row.get('name')), norm(row.get('organization'))
        if not all(identity):
            return {}, 'A name and organisation are needed to identify the original record.'
        people = self.ids.get(row['legacy_id'], []) if row.get('legacy_id') else self.people.get(identity, [])
        if len(people) != 1 or (norm(people[0][1].get('founder_name')), norm(people[0][1].get('startup_name'))) != identity:
            return {}, 'The saved Task 1 person and organisation could not be matched uniquely.'
        companies = self.companies.get(identity[1], [])
        if len(companies) != 1:
            return {}, 'The saved startup has no unique discovery record; review its original source.'
        number, company = companies[0]
        label = str(company.get('source_org') or '').strip()
        if not label or norm(label) in {'unknown', 'not recorded', 'n a', 'none', 'web', 'search'}:
            return {}, 'The original startup record does not identify a discovery organisation.'
        seed_id = company.get('source_id') or ''
        seed_rows = self.seeds.get(seed_id, []) if seed_id else []
        if seed_id and (len(seed_rows) != 1 or norm(seed_rows[0].get('Organization / University')) != norm(label)):
            return {}, 'The saved seed ID and source organisation conflict or cannot be mapped uniquely.'
        seed = seed_rows[0] if seed_rows else {}
        url = web_url(seed.get('Seed URL'))
        matches = [source for source in catalog if seed_id and source.get('legacy_id') == seed_id
                   and web_url(source.get('url')).rstrip('/') == url.rstrip('/')]
        if len(matches) > 1:
            return {}, 'Several current sources match the original seed; select the source manually.'
        source = matches[0] if matches else {}
        recovered = dict(zip(FIELDS, (source.get('name') or seed.get('Program / Source Page') or label,
            url, source.get('id', ''))))
        recovered.update(source_recovery_method='Exact saved founder identity and unique startup discovery record',
            source_recovery_evidence={'founders_file': 'task1_startup_sourcing_system/data/founders.csv',
                'founders_row': people[0][0], 'candidates_file': 'task1_startup_sourcing_system/data/candidates.csv',
                'candidates_row': number, 'legacy_seed_id': seed_id, 'source_organisation': label},
            source_recovered_at=now(), source_review_required=False, source_review_reason='')
        # A saved university source supplies the user's country label, even
        # when the old export retained only the organisation and no page URL.
        from .startup_roster import source_country
        university = source or {'name': seed.get('Program / Source Page') or label, 'organization': label,
                                'source_type': seed.get('Source Type', ''), 'country': seed.get('Country', '')}
        if not university.get('country'):
            countries = {item.get('country') for item in catalog
                         if norm(item.get('organization')) == norm(label) and item.get('country')}
            if len(countries) == 1:
                university = {**university, 'country': countries.pop()}
        if university.get('country'):
            labelled = source_country({**row, **recovered}, university)
            recovered.update({key: value for key, value in labelled.items()
                if key in {'country', 'reported_country', 'country_basis', 'university_country', 'country_source_id', 'country_source_name'}})
        return recovered, ''


def repair_sources(store, project_dir=PROJECT_DIR, actor='local', *, apply=False):
    """One-time, transactional repair. Callers back up the local DB before apply."""
    legacy = LegacySources(project_dir)
    summary = {}
    with store.engine.begin() as conn:
        if apply:
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        saved = conn.execute(select(preferences.c.payload).where(preferences.c.id == MARKER)).scalar_one_or_none()
        if saved:
            return {**json.loads(saved), 'already_applied': True}
        if apply and conn.execute(select(jobs.c.id).where(jobs.c.status.in_(['queued', 'running'])).limit(1)).first():
            raise ValueError('Wait for active searches to finish before repairing candidate sources.')
        for workspace in ('founders', 'judges'):
            def load(table):
                return [store.decode(row) for row in conn.execute(select(table).where(table.c.workspace == workspace)).mappings()]
            catalog, pool, ready = load(sources), load(candidates), load(outreach)
            ready_by_id = {row['id']: row for row in ready}
            counts = {'missing_before': 0, 'recovered': 0, 'unresolved': 0, 'outreach_review': 0}
            for row in pool:
                if row.get('deleted_at') or source_view(row, catalog)['discovery_source_label'] != 'Not recorded':
                    continue
                counts['missing_before'] += 1
                recovered, reason = legacy.recover(row, catalog) if workspace == 'founders' else ({}, 'No original discovery source is recorded.')
                member = ready_by_id.get(row['id'])
                review = {'source_review_required': True, 'source_review_reason': reason or
                    'The source was restored from saved Task 1 records. Confirm it before further outreach.'} if member or not recovered else {}
                changes = {**recovered, **review, 'import_origin': import_origin(row)}
                counts['recovered' if recovered else 'unresolved'] += 1
                if member:
                    counts['outreach_review'] += 1
                if apply:
                    store._put(conn, candidates, workspace, {**row, **changes}, expected=row['_revision'], replace_source=True)
                    if member:
                        # Preserve independent contact information, tracking identity and correspondence.
                        known = source_view(member, catalog)['discovery_source_label'] != 'Not recorded'
                        member_changes = {**review, 'import_origin': import_origin(member) or import_origin(row)}
                        if not known:
                            member_changes.update(recovered)
                            member_changes.update(review)
                        store._put(conn, outreach, workspace, {**member, **member_changes}, expected=member['_revision'], replace_source=True)
            summary[workspace] = counts
            if apply and counts['missing_before']:
                store._put(conn, activity, workspace, {'id': str(uuid.uuid4()), 'at': now(), 'actor': actor,
                    'title': 'Discovery sources repaired', 'detail': f"{counts['recovered']} restored; {counts['unresolved']} need a source; "
                        f"{counts['outreach_review']} existing outreach entries flagged for source review. Contact history retained."})
        if apply:
            conn.execute(insert(preferences).values(id=MARKER, payload=json.dumps({**summary, 'at': now()})))
    return summary
