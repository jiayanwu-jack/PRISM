"""Deterministic fictitious research for the separate sourcing test app."""
from __future__ import annotations

from sqlalchemy import delete

from .config import TEST_MODE, DATABASE_URL
from .domain import now
from .store import sources, candidates, outreach, pending, jobs, activity, snapshots, preferences, usage, imports, outreach_links, source_pages

SOURCE_SEEDS = [
    ('founders', 'Demo Aurora Launchpad', 'aurora-launchpad', 'Singapore', 'Emerging Technologies'),
    ('founders', 'Demo Meadow Ventures Portfolio', 'meadow-ventures', 'United Kingdom', 'Sustainability'),
    ('founders', 'Demo Meridian University Incubator', 'meridian-incubator', 'Canada', 'Healthcare'),
    ('founders', 'Demo Tideway Startup Network', 'tideway-network', 'Australia', 'Financial Services'),
    ('founders', 'Demo Ember Innovation Hub', 'ember-hub', 'Germany', 'Manufacturing'),
    ('judges', 'Demo Summit Expert Directory', 'summit-experts', 'Singapore', 'Emerging Technologies'),
    ('judges', 'Demo Cedar Research Faculty', 'cedar-faculty', 'United Kingdom', 'Healthcare'),
    ('judges', 'Demo Horizon Investor Network', 'horizon-investors', 'Canada', 'Financial Services'),
    ('judges', 'Demo Harbor Industry Council', 'harbor-council', 'Australia', 'Manufacturing'),
    ('judges', 'Demo Solstice Innovation Board', 'solstice-board', 'Germany', 'Sustainability'),
]
FIRST_NAMES = ['Maren', 'Ellis', 'Orla', 'Dorian', 'Ines', 'Callum', 'Ayla', 'Soren', 'Malia', 'Kian',
               'Seren', 'Dara', 'Ivo', 'Nell', 'Ronan']
LAST_NAMES = ['Wren', 'Ashford', 'Bellamy', 'Fenwick', 'Hollis']
STARTUPS = ['Skylark', 'Pebble', 'Seabrook', 'Willow', 'Cobalt', 'Acorn', 'Dune', 'Fern', 'Maple',
            'Ripple', 'Spruce', 'Trillium', 'Violet', 'Wavelength', 'Yarrow']


def require_test_store(store):
    if not TEST_MODE or store.url != DATABASE_URL:
        raise ValueError('Fictitious research is available only in the separate sourcing test database.')


def catalog():
    seed_rows, people = {'founders': [], 'judges': []}, {'founders': [], 'judges': []}
    for index, (workspace, name, slug, country, sector) in enumerate(SOURCE_SEEDS):
        number = index % 5 + 1
        prefix = 'F' if workspace == 'founders' else 'J'
        source_id = f'DEMO-{prefix}-SOURCE-{number:02d}'
        source_url = f'https://{slug}.test/directory'
        seed_rows[workspace].append({'id': source_id, 'name': name, 'organization': name,
            'country': country, 'source_type': 'Fictitious startup portfolio' if workspace == 'founders' else 'Fictitious expert directory',
            'url': source_url, 'fictitious': True})
        for offset in range(3):
            position = (number - 1) * 3 + offset
            first = FIRST_NAMES[position]
            last = LAST_NAMES[(position + (2 if workspace == 'judges' else 0)) % len(LAST_NAMES)]
            organization = f'Demo {STARTUPS[position]} Labs' if workspace == 'founders' else name
            domain = f'{STARTUPS[position].casefold()}-labs.test' if workspace == 'founders' else slug + '.test'
            person_name = first + ' ' + last
            people[workspace].append({'id': f'DEMO-{prefix}-PERSON-{position + 1:03d}', 'name': person_name,
                'organization': organization, 'title': 'Co-founder & CEO' if workspace == 'founders' else ['Professor', 'Investment partner', 'Industry director'][offset],
                'organization_url': 'https://' + domain, 'country': country, 'sector': sector,
                'source_id': source_id, 'source_name': name, 'source_url': source_url + '/' + first.casefold(),
                'email': '', 'verification_status': 'not_checked', 'ownership_status': 'unknown',
                'qualification': 'qualified', 'qualification_reason': 'Fictitious profile, eligible for the test scenario only.',
                'evidence': 'Fictitious profile supplied by the sourcing test catalogue.',
                'team_eligibility': 'self_declared' if workspace == 'founders' else 'unknown',
                'eligibility_evidence': 'Fictitious student-founder eligibility declaration for the 2027 test scenario.',
                'judge_category': ['academic', 'vc', 'industry'][offset] if workspace == 'judges' else '',
                'fictitious': True, 'event_year': 2027, '_demo_offset': offset,
                '_demo_email': first.casefold() + '.' + last.casefold() + '@' + domain})
    return seed_rows, people


def initialise(store):
    require_test_store(store)
    if store.pref('fictitious_catalog_v1'):
        return
    seeds, _ = catalog()
    with store.engine.begin() as conn:
        for workspace, rows in seeds.items():
            for row in rows:
                store._put(conn, sources, workspace, row)
    store.save_pref('fictitious_catalog_v1', True)


def source_from_url(store, workspace, url):
    require_test_store(store)
    seeds, _ = catalog()
    row = next((row for row in seeds[workspace] if row['url'].rstrip('/') == url.rstrip('/')), None)
    if row is None:
        raise ValueError('Use a fictitious source URL from this workspace in the test version.')
    return dict(row)


def discover_judges(store, task):
    require_test_store(store)
    _, people = catalog()
    return [{**{k: v for k, v in row.items() if not k.startswith('_')},
             'discovery_channel': task['method'], 'source_id': task['id'], 'source_name': task['name']}
            for row in people['judges'] if row.get('judge_category') == task['category']
            and (not task['country'] or row.get('country') == task['country'])]


def discover_startups(store, task):
    require_test_store(store)
    from .startup_discovery import STARTUP_SOURCES
    _, people = catalog()
    rows = [row for row in people['founders'] if not task['country'] or row.get('country') == task['country']]
    return [{**{k: v for k, v in row.items() if not k.startswith('_')},
             'discovery_channel': 'web', 'discovery_source_type': STARTUP_SOURCES[task['category']],
             'target_country': task['country'], 'target_sector': task['keywords']} for row in rows[:3]]


def search_candidates(store, workspace, source):
    require_test_store(store)
    seeds, people = catalog()
    if not any(r['id'] == source['id'] and r['url'] == source.get('url') for r in seeds[workspace]):
        raise ValueError('Choose one of the fictitious seed sources in the test catalogue.')
    return [{k: v for k, v in person.items() if not k.startswith('_')}
            for person in people[workspace] if person['source_id'] == source['id']]


def research_contact(store, workspace, person, operation):
    require_test_store(store)
    _, people = catalog()
    fixture = next((r for r in people[workspace] if r['id'] == person['id']), None)
    if fixture is None:
        raise ValueError('Contact research in the test version uses candidates discovered from the fictitious sources.')
    row = {**person, 'fictitious': True}
    if operation == 'Search email':
        if fixture['_demo_offset'] == 2:
            return {**row, 'email': '', 'email_origin': '', 'verification_status': 'not_checked',
                    'evidence': 'Simulated search found no published email. Try Infer email, then Verify email.'}
        verified = fixture['_demo_offset'] == 1
        row.update(email=fixture['_demo_email'], email_type='personal', email_origin='hunter' if verified else 'published',
                   ownership_status='confirmed', verification_status='provider_verified' if verified else 'not_checked',
                   verified_at=now() if verified else '', verification_method='simulated' if verified else '',
                   email_source_url=fixture['source_url'], evidence='Simulated contact discovery from the fictitious source.')
    elif operation == 'Infer email':
        row.update(email=fixture['_demo_email'], email_type='personal_review', email_origin='inferred', ownership_status='unknown',
                   verification_status='not_checked', verified_at='', verification_method='',
                   evidence='Simulated first.last pattern inference. Verify this fictitious address before use.')
    elif operation == 'Verify email':
        if not person.get('email'):
            raise ValueError('Search or infer an email for this candidate before verification.')
        valid = person['email'].casefold() == fixture['_demo_email'].casefold()
        row.update(verification_status='smtp_verified' if valid else 'invalid', verified_at=now(),
                   verification_method='simulated SMTP', ownership_status='confirmed' if valid else 'unknown',
                   evidence='Fictitious SMTP mailbox verification; no mail server or paid provider was contacted.')
    else:
        raise ValueError('Choose Search email, Infer email or Verify email.')
    return row


def enrich_profile(workspace, person, action):
    """Never contact real providers in the separate test app."""
    name = person.get('name') or 'Demo Founder'
    url = person.get('source_url') or 'https://example.org/demo-profile'
    result = {'enrichment_action': action, 'enrichment_sources': [url],
              'enrichment_outcome': 'Simulated evidence found; review required'}
    if action == 'Profile research':
        result['profile_findings'] = [{'field': 'title', 'value': 'Founder' if workspace == 'founders' else 'Professor',
            'evidence': name + ': fictitious demonstration profile.', 'source_url': url}]
    elif action == 'Judge category':
        result['category_suggestions'] = [{'category': person.get('judge_category') or 'academic',
            'evidence': name + ': fictitious academic demonstration.', 'source_url': url}]
    elif workspace == 'founders':
        result['founder_eligibility'] = [{'name': name, 'university': 'Demo University', 'status': 'graduated',
            'graduation_year': '2023', 'graduation_date': '', 'student_event_year': '',
            'source_url': url, 'evidence': name + ' graduated in 2023 (fictitious example).', 'reviewed': False}]
    else:
        result['judge_experience'] = [{'category': person.get('judge_category') or 'academic', 'role': 'Professor',
            'organization': person.get('organization', ''), 'start_date': '2020-12-31', 'end_date': '2025-01-01',
            'ongoing': False, 'source_url': url, 'evidence': name + ' was a professor from 2020 to 2025 (fictitious example).', 'reviewed': False}]
    return result


def reset(store):
    require_test_store(store)
    if any(r['status'] in {'running', 'queued'} for workspace in ('founders', 'judges') for r in store.list(jobs, workspace)):
        raise ValueError('Wait for running test searches to finish before resetting.')
    with store.engine.begin() as conn:
        for table in (pending, jobs, source_pages, activity, imports, snapshots, outreach_links, outreach, candidates, sources, preferences, usage):
            conn.execute(delete(table))
    initialise(store)
