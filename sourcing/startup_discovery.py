"""Discover startup candidates on the public web without adding seed sources."""
from __future__ import annotations

from urllib.parse import urlsplit

from .domain import stable_id, web_url
from .judge_discovery import country, check, warn
from .providers import UsageLimitReached
from .budgets import usage_feature


STARTUP_SOURCES = {'portfolio': 'Startup portfolios', 'accelerator': 'Accelerator and incubator cohorts',
                   'university': 'University spin-offs', 'competition': 'Competition finalists'}
QUERY_TERMS = {
    'portfolio': ('startup portfolio companies founders', 'startup ventures portfolio company profiles'),
    'accelerator': ('startup accelerator incubator cohort founders', 'startup demo day cohort companies teams'),
    'university': ('university spin-offs student startups founders', 'university entrepreneurship startup ventures teams'),
    'competition': ('startup competition finalists founders teams', 'startup pitch competition winners company profiles'),
}


def plan(criteria):
    if list(dict.fromkeys(criteria.get('methods', ['web']))) != ['web']:
        raise ValueError('Startup discovery supports targeted web search.')
    categories = list(dict.fromkeys(criteria.get('categories', [])))
    keywords = str(criteria.get('keywords') or '').strip()
    code, name = country(criteria.get('country'))
    if not categories or any(category not in STARTUP_SOURCES for category in categories):
        raise ValueError('Select at least one supported startup source type.')
    if len(keywords) > 200:
        raise ValueError('Enter up to 200 characters for the sector or keywords.')
    if not code and not keywords:
        raise ValueError('Enter a country or sector/keywords to focus the search.')
    return [{'id': stable_id('founders', 'D', 'web', category, code, keywords),
             'name': 'Web search · ' + STARTUP_SOURCES[category], 'method': 'web', 'category': category,
             'country_code': code, 'country': name, 'keywords': keywords} for category in categories]


@usage_feature('Startup discovery')
def discover(task, providers):
    from .research import page_candidates, research_page
    config = providers.config
    page_cap = int(config.get('max_discovery_pages', 5))
    result_cap = int(config.get('max_discovery_results', 30))
    queries = [f'{terms} {task["keywords"]} {task["country"]}'.strip()
               for terms in QUERY_TERMS[task['category']]][:int(config.get('max_discovery_queries', 2))]
    results, checked = {}, set()
    for query in queries:
        check(providers)
        if len(checked) >= page_cap or len(results) >= result_cap:
            break
        try:
            hits = providers.search(query, count=min(10, page_cap))
        except UsageLimitReached as exc:
            warn(providers, str(exc))
            break
        except ValueError as exc:
            warn(providers, str(exc))
            continue
        for hit in hits:
            check(providers)
            url = web_url(hit.get('url'))
            if not url or url.rstrip('/') in checked:
                continue
            if len(checked) >= page_cap or len(results) >= result_cap:
                break
            checked.add(url.rstrip('/'))
            if callback := getattr(providers, 'progress', None):
                callback(f'Web discovery · {STARTUP_SOURCES[task["category"]]} · Page {len(checked)} of {page_cap}')
            try:
                # Search snippets are only hints. The normal candidate pipeline
                # verifies page evidence and researches missing founder names.
                page = research_page(url, providers)
                source = {'id': task['id'], 'name': page.get('title') or urlsplit(page['url']).hostname,
                          'url': page['url']}
                from .startup_roster import university_metadata
                source.update(university_metadata(page['url'], getattr(providers, 'university_sources', [])))
                rows = page_candidates(source, 'founders', providers, page=page, follow_links=False, discovery=True)
                for row in rows:
                    confirmed_country = False
                    if task['country_code'] and row.get('country'):
                        try:
                            found_code = country(row['country'])[0]
                            if found_code != task['country_code']:
                                continue
                            confirmed_country = True
                        except ValueError:
                            pass
                    row.update(discovery_channel='web', discovery_query=query,
                               discovery_source_type=STARTUP_SOURCES[task['category']],
                               target_country=task['country'], target_sector=task['keywords'])
                    if task['country_code'] and not confirmed_country:
                        row.update(qualification='review', qualification_reason='Country requires confirmation from a public source.')
                    results.setdefault(row['id'], row)
                    if len(results) >= result_cap:
                        break
            except UsageLimitReached as exc:
                warn(providers, str(exc))
                return list(results.values())
            except ValueError as exc:
                warn(providers, str(exc))
    return list(results.values())
