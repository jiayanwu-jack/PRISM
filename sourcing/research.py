from __future__ import annotations

import re
from collections import Counter
from urllib.parse import urlsplit

from .config import contact_providers
from .domain import EMAIL, NEGATIVE, norm, now, personal_email, stable_id, web_url
from .legacy import qualify
from .providers import fetch_page, UsageLimitReached
from .budgets import usage_feature
from .founder_discovery import contains, company_domain, discover_missing_founders, founder_proof, missing_founder
from .startup_roster import (card_records, expanded_units, sector_metadata, source_country, source_units, university_source)


def research_page(url, providers):
    from .crawlers import research_page as read
    return read(url, providers, fetch_page)


@usage_feature('Candidate search')
def page_candidates(source, workspace, providers, *, page=None, follow_links=True, first_result=False, discovery=False):
    # Rendered markdown may omit modal cards. A single public HTML read recovers
    # explicit university cards before spending paid crawler/model requests.
    if workspace == 'founders' and university_source(source) and not (page or {}).get('startup_cards'):
        try:
            check = getattr(providers, 'check_running', None)
            structured = fetch_page(source['url'], check_running=check) if check else fetch_page(source['url'])
            if structured.get('startup_cards'):
                page = {**(page or {}), **structured}
        except ValueError:
            pass
    page = page if page is not None else research_page(source['url'], providers)
    from .source_quality import source_issue
    if issue := source_issue(page, workspace):
        raise ValueError(issue)
    from .roster import roster_pages
    pages = roster_pages(page, providers, lambda url: research_page(url, providers)) if follow_links else [page]
    source_depth = dict(getattr(providers, 'last_source_depth', {})) if follow_links else {}
    original_units = source_units(pages, workspace)
    prior = getattr(providers, 'source_progress', {}).get(source['id'], {})
    restart = bool(providers.config.get('restart_source_scan', False))
    split_keys = set() if restart else set(prior.get('split_keys', []))
    units = expanded_units(original_units, split_keys)
    processed = set() if restart else set(prior.get('processed_keys', []))
    available = [unit for unit in units if unit['key'] not in processed]
    cap = int(providers.config.get('source_batch_size', 30))
    batch, sections = [], 0
    for unit in available:
        if len(batch) >= cap or (unit['kind'] == 'page sections' and sections >= 3):
            break
        batch.append(unit)
        sections += unit['kind'] == 'page sections'
    records, completed_keys, capped_sections, pause_reason = [], [], 0, ''
    coverage_limits = list(source_depth.pop('coverage_limits', []))
    capped_keys = set() if restart else set(prior.get('capped_keys', []))
    from prism.testing import is_test_instance
    for unit in batch:
        if is_test_instance() and len(records) >= 3:
            break
        current = unit['page']
        if 'card' in unit:
            card_rows = card_records(unit['card'], source, current)
            if first_result and card_rows:
                return card_rows[:1]
            records.extend(card_rows)
            completed_keys.append(unit['key'])
            continue
        if len(current['text']) < 120:
            completed_keys.append(unit['key'])
            continue
        subject = ('startups and startup founders; retain a startup even if no founder is named (use an empty name); include student/graduation evidence only when explicitly printed'
                   if workspace == 'founders' else 'senior judge prospects with current titles and expertise')
        from .focus_areas import prompt as focus_prompt
        prompt = ('Find ' + subject + '. ' + focus_prompt() + 'Return {"candidates":[{"name":"person full name", "organization":"", "title":"",'
                  '"country":"", "sector":"", "description_evidence":"exact company description quote", "organization_url":"", "linkedin_url":"", "email":"", "evidence":"exact source quote including company heading and founder field",'
                  '"founder_status":"unknown/current_student/graduated/dropped_out", "graduation_year":null, "eligibility_evidence":"exact quote or empty",'
                  '"founders":[{"name":"","university":"","status":"unknown/current_student/graduated/dropped_out","graduation_year":"","graduation_date":"exact YYYY-MM-DD or empty","dropout_date":"exact YYYY-MM-DD or empty","study_mode":"full_time/part_time/unknown","student_reference_date":"exact YYYY-MM-DD or empty",'
                  '"founder_evidence":"exact quote linking this founder to this startup","evidence":"exact quote naming this founder and education evidence"}],'
                  '"judge_experience":[{"category":"academic/industry/vc/policymaker/tto or empty for other professional work",'
                  '"role":"exact role in quote", "organization":"", "start_date":"YYYY or YYYY-MM or YYYY-MM-DD or empty", "end_date":"same precision or empty",'
                  '"reported_years":"explicit numeric years or empty", "experience_scope":"relevant/total", "ongoing":false, "evidence":"exact person-specific role and date or stated experience quote"}]}]}.'
                  ' Industry includes startup founders and corporate leaders. Judges require both 3 relevant years and 15 total working years. Collect all professional roles across categories, including other roles with an empty category.'
                  ' Use total scope only for explicit total-career statements; these never prove relevant duration. Include dates or stated years only when printed; never infer duration from a title, study or age.'
                  ' Every name and evidence quote must appear in the supplied page. Do not treat a search target as expertise.'
                  f' At most {int(providers.config["max_results_per_source"])} candidates. Source: {current["url"]}\nPAGE:\n{current["text"][:45000]}')
        try:
            extracted = providers.extract(prompt).get('candidates', [])
        except UsageLimitReached:
            pause_reason = 'Shared language-model allowance reached. Completed sections were saved.'
            break  # Save completed sections; the next batch resumes the rest.
        if (not extracted and providers.config.get('browser_retry', False)
                and not current.get('rendered') and not current.get('browser_attempted')):
            from .roster import render_page
            try:
                rendered = render_page(current['url'], check_running=getattr(providers, 'check_running', None),
                                       timeout=int(providers.config.get('browser_timeout_seconds', 20)))
            except ValueError as exc:
                warning = getattr(providers, 'warning', None)
                if warning:
                    warning(f'A source returned no people. {exc}')
                coverage_limits.append('A source page could not be read using the browser fallback.')
            else:
                if rendered['text'] != current['text']:
                    rendered_rows = page_candidates(source, workspace, providers, page=rendered,
                                                    follow_links=False, first_result=first_result)
                    if first_result and rendered_rows:
                        return rendered_rows
                    records.extend(rendered_rows)
                    rendered_scan = getattr(providers, 'source_scan_updates', {}).get(source['id'], {}).get('coverage', {})
                    coverage_limits.extend(rendered_scan.get('coverage_limits', []))
                    if rendered_scan.get('remaining'):
                        coverage_limits.append('The browser-rendered page exceeded the extraction batch limit.')
                    completed_keys.append(unit['key'])
                    continue
        if not isinstance(extracted, list):
            raise ValueError('The language model did not return a candidate list. Retry this source.')
        capped_sections += len(extracted) >= int(providers.config['max_results_per_source'])
        needs_split = len(extracted) >= int(providers.config['max_results_per_source']) and len(current['text']) > 500
        if needs_split:
            split_keys.add(unit['key'])
        elif len(extracted) >= int(providers.config['max_results_per_source']):
            capped_keys.add(unit['key'])
        for raw in extracted[:int(providers.config['max_results_per_source'])]:
            if not isinstance(raw, dict):
                continue
            row = {key: str(raw.get(key) or '').strip() for key in ('name', 'organization', 'title', 'country', 'organization_url', 'linkedin_url',
                                                                   'email', 'evidence', 'founder_status', 'graduation_year', 'eligibility_evidence')}
            # Retain supported startups even when the extracted person is unsupported.
            if not row['evidence'] or not contains(current['text'], row['evidence']):
                continue
            if workspace == 'judges' and (not row['name'] or not contains(current['text'], row['name'])):
                continue
            if not row['organization']:
                row['organization'] = source.get('organization', '') if workspace == 'judges' else ''
            if not row['organization']:
                continue
            if workspace == 'founders' and norm(row['organization']) not in norm(current['text']):
                continue
            if workspace == 'founders':
                supported = founder_proof(row['name'], row['organization'], row['evidence'], current,
                                          official=company_domain(current['url'], row['organization']))
                if supported:
                    row.update(founder_discovery_status='identified', founder_evidence=row['evidence'],
                               founder_source_url=current['url'], founder_checked_at=now(),
                               founder_discovery_note='Founder named on the source page.')
                else:
                    row.update(name='', title='', email='', founder_status='unknown', graduation_year='', eligibility_evidence='',
                               founder_discovery_status='not_found', founder_discovery_note='No founder was identified on the scanned source page.')
            row['id'] = stable_id(workspace, 'P', row['name'], row['organization'])
            row.update(source_url=current['url'], source_id=source['id'], source_name=source['name'], source_observed_at=now(),
                       verification_status='not_checked', ownership_status='unknown', email_origin='published', event_year=2027,
                       discovery_channel='roster', discovery_source_name=source['name'],
                       discovery_source_url=current['url'], discovery_source_id=source['id'])
            row['organization_url'] = web_url(row['organization_url'])
            row['linkedin_url'] = web_url(row['linkedin_url'])
            # A model URL must be a link or literal address on the fetched page.
            known_links = {link['url'].rstrip('/') for link in current['links']}
            for field in ('organization_url', 'linkedin_url'):
                url = row[field]
                if url and url.rstrip('/') not in known_links and url not in current['text']:
                    row[field] = ''
            if (workspace == 'founders' or not discovery) and row['organization_url']:
                row.update(suggested_organization_url=row['organization_url'], organization_url='', organization_domain_status='unverified')
            if row['email'].casefold() not in current['text'].casefold() or not personal_email(row['email']):
                row['email'] = ''
            else:
                quote = person_email_quote(current['text'], row['name'], row['email'])
                if quote:
                    row.update(ownership_status='confirmed', ownership_evidence=quote, email_source_url=current['url'])
                else:
                    row['email'] = ''
            if (not row['eligibility_evidence'] or not contains(current['text'], row['eligibility_evidence'])
                    or workspace == 'founders' and not contains(row['eligibility_evidence'], row['name'])):
                row.update(founder_status='unknown', graduation_year='', eligibility_evidence='')
            from .profile_enrichment import extract_findings
            evidence_raw = dict(raw)
            if workspace == 'founders' and row.get('eligibility_evidence') and not evidence_raw.get('founders'):
                evidence_raw['founders'] = [{'name': row['name'], 'founder_evidence': row['evidence'],
                    'status': row.get('founder_status'), 'graduation_year': row.get('graduation_year'),
                    'university': raw.get('university', ''), 'evidence': row['eligibility_evidence']}]
            findings = extract_findings(workspace, row, evidence_raw, current)
            for field in ('founder_eligibility', 'judge_experience', 'category_suggestions', 'founder_relationships', 'focus_findings'):
                if findings.get(field):
                    row[field] = findings[field]
            description = str(raw.get('description_evidence') or row['evidence'])
            if contains(current['text'], description) and contains(description, row['organization']):
                row.update(sector_metadata(description))
            raw_sector = str(raw.get('sector') or '').strip()
            if raw_sector and contains(description, raw_sector):
                row['sector'] = raw_sector
            if workspace == 'founders':
                row = source_country(row, source)
            qualified = qualify(workspace, row)
            if first_result:
                return [qualified]
            records.append(qualified)
        if not needs_split:
            completed_keys.append(unit['key'])
    if is_test_instance():
        records = list({row['id']: row for row in records}.values())[:3]
    if discovery and not first_result:
        # Web discovery has its own controls for targeted follow-up.
        from .website_discovery import recover_website
        missing = list(dict.fromkeys(norm(row['organization']) for row in records if not row.get('organization_url')))
        allowed = set(missing[:int(providers.config.get('max_organizations_per_source', 10))])
        for index, row in enumerate(records):
            if norm(row['organization']) in allowed:
                try:
                    records[index] = recover_website(row, providers, lambda url: research_page(url, providers), pages, workspace)
                except UsageLimitReached as exc:
                    if warning := getattr(providers, 'warning', None):
                        warning(str(exc))
                    break
        if workspace == 'founders':
            records = discover_missing_founders(records, providers, lambda url: research_page(url, providers), pages)
            records = [source_country(row, source) for row in records]
    units = expanded_units(original_units, split_keys)
    remaining = sum(unit['key'] not in processed | set(completed_keys) for unit in units)
    content_truncated = any(page.get('content_truncated') and not page.get('startup_cards') for page in pages)
    if content_truncated:
        coverage_limits.append('Some source text exceeded the amount PRISM could read.')
    unit_keys = {unit['key'] for unit in units}
    capped_keys &= unit_keys
    if capped_keys:
        coverage_limits.append('One or more sections reached the result cap.')
    if is_test_instance() and remaining and len(records) >= 3:
        coverage_limits.append('The test instance reached its three-candidate limit.')
    coverage = {'source_id': source['id'], 'source_name': source['name'], 'total': len(units),
                'processed': len(units) - remaining, 'processed_this_run': len(completed_keys), 'remaining': remaining,
                'unit_label': 'startup profiles' if units and all('card' in unit for unit in units) else 'source sections',
                'coverage_limits': list(dict.fromkeys(coverage_limits)), 'pause_reason': pause_reason,
                'capped_sections': capped_sections, 'capped_keys': sorted(capped_keys), **source_depth,
                'content_truncated': content_truncated,
                'country_policy': 'university_source' if workspace == 'founders' and university_source(source) else ''}
    if not hasattr(providers, 'source_scan_updates'):
        providers.source_scan_updates = {}
    if not discovery:
        providers.source_scan_updates[source['id']] = {'processed_keys': completed_keys, 'coverage': coverage,
                                                   'split_keys': list(split_keys),
                                                   'unit_keys': [unit['key'] for unit in units], 'restart': restart}
    unique = list({r['id']: r for r in records}.values())
    return unique[:3] if is_test_instance() else unique


def person_email_quote(text, name, email):
    if not norm(name):
        return ''
    at = text.casefold().find(email.casefold())
    if at < 0:
        return ''
    snippet = text[max(0, at - 300):at + len(email) + 300]
    return snippet if norm(name) in norm(snippet) else ''


def same_domain(url, email):
    host = (urlsplit(web_url(url)).hostname or '').removeprefix('www.')
    domain = email.partition('@')[2].casefold()
    return bool(host and domain and (host == domain or host.endswith('.' + domain) or domain.endswith('.' + host)))


def contact_pages(person, providers):
    urls = list(dict.fromkeys(web_url(person.get(k, '')) for k in ('email_source_url', 'founder_source_url', 'organization_url', 'source_url') if web_url(person.get(k, ''))))
    pages, seen = [], set()
    while urls and len(pages) < 4:
        url = urls.pop(0)
        if url in seen:
            continue
        seen.add(url)
        try:
            page = research_page(url, providers)
            pages.append(page)
            if same_domain(url, 'person@' + (urlsplit(web_url(person.get('organization_url'))).hostname or '')):
                for link in page['links']:
                    if link['url'] and urlsplit(link['url']).hostname == urlsplit(url).hostname and re.search(r'team|people|staff|contact|about', link['text'], re.I):
                        urls.append(link['url'])
        except ValueError:
            continue
    return pages


def infer_from_examples(person, pages):
    names = re.sub(r'^(?:prof\.?|dr\.?)\s+', '', person.get('name', ''), flags=re.I).split()
    domain = urlsplit(web_url(person.get('organization_url'))).hostname or ''
    if len(names) < 2 or not domain:
        raise ValueError('Inference needs a full name and a verified organisation website.')
    formats = {'first.last': lambda f, l: f + '.' + l, 'flast': lambda f, l: f[:1] + l,
               'firstl': lambda f, l: f + l[:1], 'first': lambda f, l: f}
    hits = []
    for page in pages:
        if not same_domain(page['url'], 'person@' + domain):
            continue
        for email in set(EMAIL.findall(page['text'])):
            if not personal_email(email) or email.partition('@')[2] != domain:
                continue
            at = page['text'].find(email)
            vicinity = page['text'][max(0, at - 100):at + len(email) + 100]
            for first, last in re.findall(r'\b([A-Z][a-z]{1,25})\s+([A-Z][a-z]{1,25})\b', vicinity):
                for label, function in formats.items():
                    if function(first.lower(), last.lower()) == email.partition('@')[0].lower():
                        hits.append((label, email, page['url']))
    if not hits:
        raise ValueError('No named staff email examples support an organisation email pattern.')
    pattern = Counter(h[0] for h in hits).most_common(1)[0][0]
    first, last = (re.sub(r'[^a-z]', '', n.lower()) for n in (names[0], names[-1]))
    if not first or not last:
        raise ValueError('An evidenced romanised name is required for pattern inference.')
    address = formats[pattern](first, last) + '@' + domain
    return {**person, 'email': address, 'email_origin': 'inferred', 'email_type': 'personal_review', 'mailbox_type': 'person_specific',
            'inference_pattern': pattern, 'ownership_status': 'unknown', 'verification_status': 'not_checked',
            'verified_at': '', 'verification_method': '', 'email_source_url': hits[0][2],
            'ownership_evidence': '', 'contact_evidence': str(hits), 'review_status': 'pending'}


@usage_feature(lambda args: args['operation'])
def research_contact(person, operation, providers):
    if operation == 'Verify email':
        from .email_verification import verify_email
        return verify_email(person, providers)
    if operation == 'Search email':
        from .government_directory import find_government_contact
        from .providers import UsageLimitReached
        try:
            government = find_government_contact(person, providers, lambda url: research_page(url, providers))
            if government:
                return government
        except UsageLimitReached:
            raise
        except ValueError:
            warning = getattr(providers, 'warning', None)
            if warning:
                warning('Government Directory lookup could not complete; continuing with other contact methods.')
    from .website_discovery import recover_website
    person = recover_website(person, providers, lambda url: research_page(url, providers))
    pages = contact_pages(person, providers)
    if missing_founder(person.get('name', ''), person.get('organization', '')):
        for page in pages:
            result = providers.extract('Identify a named founder of ' + person['organization'] +
                                       '. Return {"name":"", "title":"", "evidence":"exact quote"}; leave name empty if unsupported.\nPAGE:\n' + page['text'][:30000])
            name, evidence = str(result.get('name') or ''), str(result.get('evidence') or '')
            if founder_proof(name, person['organization'], evidence, page, official=company_domain(page['url'], person['organization'])):
                person = {**person, 'name': name, 'title': result.get('title', 'Founder'), 'founder_evidence': evidence,
                          'founder_source_url': page['url'], 'founder_discovery_status': 'identified', 'founder_checked_at': now()}
                break
        if missing_founder(person.get('name', ''), person.get('organization', '')):
            return {**person, 'research_note': 'No named founder could be established from the available pages.'}
    if operation == 'Infer email':
        return infer_from_examples(person, pages)
    for page in pages:
        for email in EMAIL.findall(page['text']):
            proof = person_email_quote(page['text'], person['name'], email)
            if personal_email(email) and proof and (same_domain(person.get('organization_url', ''), email) or same_domain(page['url'], email)):
                return {**person, 'email': email.casefold(), 'email_origin': 'published', 'email_type': 'personal', 'mailbox_type': 'person_specific',
                        'ownership_status': 'confirmed', 'ownership_evidence': proof, 'email_source_url': page['url'],
                        'source_observed_at': now(), 'verification_status': 'not_checked', 'verified_at': ''}
    # Search snippets are navigation hints. Fetch exact pages before accepting addresses.
    for page in contact_search_pages(person, providers):
        for email in EMAIL.findall(page['text']):
            proof = person_email_quote(page['text'], person['name'], email)
            if personal_email(email) and proof and same_domain(person.get('organization_url', ''), email):
                return {**person, 'email': email.casefold(), 'email_origin': 'published', 'email_type': 'personal', 'mailbox_type': 'person_specific',
                        'ownership_status': 'confirmed', 'ownership_evidence': proof, 'email_source_url': page['url'],
                        'source_observed_at': now(), 'verification_status': 'not_checked', 'verified_at': ''}
    if providers.config.get('paid_enrichment'):
        for provider, setting in contact_providers(providers.config):
            if not providers.config.get(setting) or not providers.settings.key(provider):
                continue
            try:
                if provider == 'Hunter':
                    data = providers.hunter('email-finder', full_name=person['name'],
                        domain=urlsplit(web_url(person.get('organization_url'))).hostname or '', company=person['organization'])
                    matched = norm(data.get('first_name', '') + ' ' + data.get('last_name', '')) == norm(person['name'])
                else:
                    data = providers.apollo(person)
                    matched = norm(data.get('name')) == norm(person['name'])
            except (ValueError, OSError):
                warning = getattr(providers, 'warning', None)
                if callable(warning):
                    warning(provider + ' email fallback was unavailable; continuing with any remaining selected methods.')
                continue
            if personal_email(data.get('email')):
                return {**person, 'email': data['email'], 'email_type': 'personal', 'mailbox_type': 'person_specific',
                    'email_origin': provider.casefold(), 'ownership_status': 'confirmed' if matched else 'unknown',
                    'ownership_evidence': provider + ' returned matching full name' if matched else '',
                    'email_source_url': '', 'contact_source_url': '', 'source_observed_at': now(),
                    'contact_evidence': provider + ' returned this address in a people/email lookup.',
                    'verification_status': 'not_checked', 'verified_at': ''}
    return {**person, 'research_note': 'No additional supported individual address was found.'}


def contact_search_pages(person, providers):
    name, org = person['name'], person['organization']
    domain = urlsplit(web_url(person.get('organization_url'))).hostname or ''
    config = getattr(providers, 'config', {})
    queries = [f'"{name}" "{org}" email']
    if domain:
        queries.append(f'site:{domain} "{name}" email contact')
    if config.get('pdf_search', True):
        queries.append(f'"{name}" "{org}" filetype:pdf')
    queries.append(f'"{name}" "{org}" contact profile')
    seen, checked, searched = set(), [], []
    for query in queries[:int(config.get('max_contact_queries', 4))]:
        if len(checked) >= int(config.get('max_contact_pages', 6)):
            break
        searched.append(query)
        person['contact_search_queries'] = list(searched)
        try:
            hits = providers.search(query, count=3)
        except UsageLimitReached:
            raise
        except ValueError:
            continue
        for result in hits[:2]:
            url = web_url(result.get('url'))
            if not url or url in seen or len(checked) >= int(config.get('max_contact_pages', 6)):
                continue
            seen.add(url)
            checked.append(url)
            person['contact_checked_urls'] = list(checked)
            try:
                yield research_page(url, providers)
            except UsageLimitReached:
                raise
            except ValueError:
                continue
