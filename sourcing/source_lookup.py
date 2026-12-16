"""Describe a URL and count the candidate entries identified on that page."""
from urllib.parse import urlsplit

from .domain import norm, now, stable_id, web_url
from .research import research_page
from .source_names import prepare_source
from .providers import UsageLimitReached
from .budgets import usage_feature
from .founder_discovery import contains, founder_proof, company_domain
from .startup_roster import source_units


def candidate_keys(rows, page, workspace):
    """Count grounded identities, never totals claimed by a page or model."""
    if not isinstance(rows, list):
        raise ValueError('The candidate list could not be read.')
    found = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        name, organization, evidence = (str(row.get(key) or '').strip()
                                       for key in ('name', 'organization', 'evidence'))
        if not evidence or not contains(page['text'], evidence):
            continue
        if workspace == 'founders':
            if not organization or not contains(evidence, organization):
                continue
            if not founder_proof(name, organization, evidence, page,
                                 official=company_domain(page['url'], organization)):
                name = ''
        else:
            if not name or not contains(evidence, name):
                continue
            # Multiple appointments on this page still identify the same person.
            organization = ''
        found.add((norm(name), norm(organization)))
    return found


@usage_feature('Source inspection')
def inspect_source(url, workspace, providers):
    page = research_page(url, providers)
    from .source_quality import source_issue
    issue = source_issue(page, workspace)
    if issue:
        source = prepare_source({'id': stable_id(workspace, 'S', url), 'url': web_url(url),
            'name': page.get('title') or (urlsplit(page['url']).hostname or ''), 'organization': '',
            'source_type': 'Research publication', 'country': '', 'resolved_url': page['url'],
            'source_review_required': True, 'source_review_reason': issue,
            'candidate_count': {'count': 0, 'complete': True, 'scope': 'Inspected source URL', 'note': issue}})
        return source, page, issue
    host = (urlsplit(page['url']).hostname or '').removeprefix('www.')
    title = str(page.get('title') or '').strip()
    units = source_units([page], workspace)
    found = set()
    sections = []
    for unit in units:
        if 'card' in unit:
            card = unit['card']
            found.update((norm(name), norm(card['organization'])) for name in card['founders'] or [''])
        else:
            sections.append(unit['page'])
    structured = bool(units) and not sections
    subject = ('startups and their explicitly named founders; include a startup even if no founder is named '
               '(use an empty name)' if workspace == 'founders' else 'senior judge prospects with current titles and expertise')
    description, note, complete = {}, '', not page.get('content_truncated', False)
    # A structured roster needs only its source description. Otherwise enumerate
    # the entire inspected text in overlapping sections, without following links
    # or doing the founder, website and contact research reserved for stage 2.
    for index, current in enumerate(sections or [page]):
        prompt = ('Describe this source page for a sourcing catalogue. Return '
                  '{"source":{"name":"meaningful page name", "organization":"page owner", '
                  '"country":"", "source_type":""}, "candidates":[{"name":"", "organization":"", "evidence":"exact source quote"}]}. '
                  'Use the page title and supplied text. Do not invent an organisation or country; leave unknown values empty. '
                  'Use a concise descriptive source type, such as Startup portfolio, Incubator or Faculty directory. '
                  + ('The candidate entries are already counted from structured cards; return an empty candidates list. ' if structured else
                     'List all ' + subject + ' actually present in this text. Every name and supporting quote must appear in the text. '
                     'Do not infer entries from a stated total or navigation links. Return an empty candidates list if none are present. ')
                  + f'Workspace: {workspace}. URL: {current["url"]}. Title: {title}\nPAGE:\n{current["text"][:30000]}')
        try:
            result = providers.extract(prompt)
            if index == 0:
                description = result
            if not structured:
                found.update(candidate_keys(result.get('candidates'), current, workspace))
        except UsageLimitReached:
            note = 'A model usage limit prevented full source inspection. Basic page details and candidates counted so far remain available.'
            complete = structured and not page.get('content_truncated', False)
            break
        except ValueError:
            note = 'Some source details or candidate entries could not be read. Review the source URL or retry inspection.'
            complete = structured and not page.get('content_truncated', False)
            break
    raw = description.get('source', {})
    if not isinstance(raw, dict):
        raw = {}
    evidence = norm(title + ' ' + page['text'])
    fields = {key: str(raw.get(key) or '').strip()[:300]
              for key in ('name', 'organization', 'country', 'source_type')}
    for key in ('organization', 'country'):
        if fields[key] and norm(fields[key]) not in evidence:
            fields[key] = ''
    fields['name'] = fields['name'] or title or host
    fields['source_type'] = fields['source_type'] or 'Source page'
    if workspace == 'founders':
        # A startup without a named founder is one candidate only until named
        # founders for that same startup have been identified in another section.
        named = {organization for name, organization in found if name}
        found = {(name, organization) for name, organization in found if name or organization not in named}
    count = len(found) if complete or found else None
    source = prepare_source({**fields, 'id': stable_id(workspace, 'S', url), 'url': web_url(url),
                             'resolved_url': page['url'], 'source_observed_at': now(),
                             'candidate_count': {'count': count, 'complete': complete, 'scope': 'Inspected source URL',
                                 'note': 'Candidate entries identified on this page. Stage 2 researches candidates and may follow additional links.'}})
    return source, page, note
