"""Candidate-only discovery. No source catalogue entries are created."""
from __future__ import annotations

import re
from collections import Counter
from urllib.parse import urlsplit

import pycountry
from prism.policies.judge.config import canonical_category

from .domain import norm, now, stable_id, web_url
from .judge_types import JUDGE_TYPES
from .providers import UsageLimitReached
from .budgets import usage_feature

CHANNELS = {'web': 'Targeted web search', 'openalex': 'OpenAlex', 'speakers': 'Conference speakers'}
ROLE_TERMS = {'industry': '("startup founder" OR "corporate executive")', 'vc': 'venture capital investment partner',
              'academic': 'professor researcher faculty',
              'policymaker': 'government innovation policy director', 'tto': 'technology transfer licensing director'}


def country(value):
    value = str(value or '').strip()
    if not value:
        return '', ''
    try:
        record = pycountry.countries.lookup(value)
        return record.alpha_2, record.name
    except LookupError:
        raise ValueError('Enter a country name or two-letter country code, or leave it empty for worldwide discovery.') from None


def plan(criteria):
    methods = list(dict.fromkeys(criteria.get('methods', [])))
    categories = list(dict.fromkeys(canonical_category(value) for value in criteria.get('categories', [])))
    keywords = str(criteria.get('keywords') or '').strip()
    code, name = country(criteria.get('country'))
    if not methods or any(method not in CHANNELS for method in methods):
        raise ValueError('Select at least one supported discovery method.')
    if not categories or any(category not in JUDGE_TYPES for category in categories):
        raise ValueError('Select at least one judge type.')
    if not keywords or len(keywords) > 200:
        raise ValueError('Enter a sector or keywords, up to 200 characters.')
    if 'openalex' in methods and 'academic' not in categories:
        raise ValueError('Include Academics when using OpenAlex.')
    tasks = []
    for method in methods:
        for category in (['academic'] if method == 'openalex' else categories):
            label = CHANNELS[method] + ' · ' + JUDGE_TYPES[category]
            tasks.append({'id': stable_id('judges', 'D', method, category, code, keywords), 'name': label,
                          'method': method, 'category': category, 'country_code': code,
                          'country': name, 'keywords': keywords})
    return tasks


def warn(providers, message):
    callback = getattr(providers, 'warning', None)
    if callback:
        callback(message)


def check(providers):
    callback = getattr(providers, 'check_running', None)
    if callback:
        callback()


def discover_web(task, providers):
    from .research import page_candidates, research_page
    cap = int(providers.config.get('max_discovery_results', 30))
    page_cap = int(providers.config.get('max_discovery_pages', 5))
    query_cap = int(providers.config.get('max_discovery_queries', 2))
    category = canonical_category(task['category'])
    role, topic, location = ROLE_TERMS[category], task['keywords'], task['country']
    queries = [f'{role} {topic} {location} team leadership profile', f'{role} {topic} {location} experts directory']
    if task['method'] == 'speakers':
        queries = [f'{role} {topic} {location} conference speakers keynote', f'{role} {topic} {location} summit panellists speaker lineup']
    results, seen = {}, set()
    for query in queries[:query_cap]:
        check(providers)
        if len(seen) >= page_cap or len(results) >= cap:
            break
        try:
            hits = providers.search(query, count=min(10, page_cap))
        except ValueError as exc:
            warn(providers, str(exc))
            break
        for hit in hits:
            check(providers)
            url = web_url(hit.get('url'))
            if not url or url.rstrip('/') in seen:
                continue
            if len(seen) >= page_cap or len(results) >= cap:
                break
            seen.add(url.rstrip('/'))
            try:
                # Snippets select pages to read; candidates require fetched evidence.
                page = research_page(url, providers)
                if task['method'] == 'speakers' and not re.search(r'speakers|keynote|panell?ists|speaker line.?up', page['text'], re.I):
                    continue
                source = {'id': task['id'], 'name': page.get('title') or urlsplit(page['url']).hostname, 'url': url}
                rows = page_candidates(source, 'judges', providers, page=page, follow_links=False, discovery=True)
                for row in rows:
                    if canonical_category(row.get('judge_category')) != category:
                        continue
                    if row.get('country') and task['country_code']:
                        try:
                            if country(row['country'])[0] != task['country_code']:
                                continue
                        except ValueError:
                            pass
                    row.update(discovery_channel=task['method'], discovery_query=query,
                               target_country=task['country'], target_sector=topic)
                    if task['country_code'] and not row.get('country'):
                        row.update(qualification='review', qualification_reason='Country requires confirmation from an official profile.')
                    results[row['id']] = row
                    if len(results) >= cap:
                        break
            except UsageLimitReached as exc:
                warn(providers, str(exc))
                return list(results.values())
            except ValueError as exc:
                warn(providers, str(exc))
    return list(results.values())


def discover_academics(task, providers):
    check(providers)
    cap = min(int(providers.config.get('max_openalex_authors', 8)), int(providers.config.get('max_discovery_results', 30)))
    filters = 'authorships.institutions.country_code:' + task['country_code'].lower() if task['country_code'] else ''
    params = {'search': task['keywords'], 'per_page': 25, 'sort': 'cited_by_count:desc'}
    if filters:
        params['filter'] = filters
    data = providers.openalex('works', **params)
    authors, works = Counter(), {}
    for work in data.get('results', []):
        for authorship in work.get('authorships', []):
            author = authorship.get('author') or {}
            author_id = str(author.get('id') or '').rstrip('/').split('/')[-1]
            if re.fullmatch(r'A\d+', author_id):
                authors[author_id] += 1
                works.setdefault(author_id, []).append({'id': work.get('id'), 'title': work.get('display_name', '')})
    rows = []
    for author_id, appearances in authors.most_common(cap):
        check(providers)
        try:
            author = providers.openalex('authors/' + author_id)
        except ValueError as exc:
            warn(providers, str(exc))
            if isinstance(exc, UsageLimitReached):
                break
            continue
        institutions = author.get('last_known_institutions') or []
        if task['country_code']:
            institutions = [i for i in institutions if i.get('country_code', '').upper() == task['country_code']]
        if not author.get('display_name') or not institutions:
            continue
        institution = institutions[0]
        organization = institution.get('display_name') or ''
        if not organization:
            continue
        name = author['display_name']
        rows.append({'id': stable_id('judges', 'P', name, organization), 'name': name, 'organization': organization,
                     'title': '', 'country': country(institution['country_code'])[1] if institution.get('country_code') else '',
                     'judge_category': 'academic', 'sector': task['keywords'], 'email': '',
                     'source_url': 'https://openalex.org/' + author_id, 'source_id': task['id'], 'source_name': 'OpenAlex',
                     'discovery_source_name': 'OpenAlex', 'discovery_source_url': 'https://openalex.org/' + author_id,
                     'discovery_source_id': task['id'],
                     'source_observed_at': now(), 'discovery_channel': 'openalex', 'openalex_id': author_id,
                     'orcid': web_url(author.get('orcid')), 'h_index': (author.get('summary_stats') or {}).get('h_index'),
                     'openalex_works': works[author_id][:5], 'openalex_appearances': appearances,
                     'evidence': name + ' · ' + organization + ' · Research: ' + '; '.join(w['title'] for w in works[author_id][:3]),
                     'qualification': 'review', 'qualification_reason': 'Research profile found. Confirm current appointment, seniority and sector fit on an official profile.',
                     'ownership_status': 'unknown', 'verification_status': 'not_checked', 'event_year': 2027})
    return rows


@usage_feature('Judge discovery')
def discover(task, providers):
    return discover_academics(task, providers) if task['method'] == 'openalex' else discover_web(task, providers)
