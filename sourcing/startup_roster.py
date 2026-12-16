"""Structured portfolio extraction, bounded source sections and source-country policy."""
from __future__ import annotations

import re
from hashlib import sha256
from urllib.parse import urljoin, urlsplit

from .domain import norm, now, stable_id, web_url
from .founder_discovery import company_name, contains, missing_founder
from .legacy import qualify

UNIVERSITY = re.compile(r'universit|college|polytechnic|institute of technology|\b(?:smu|nus|ntu)\b', re.I)


def source_link(base, href):
    href = str(href or '').strip()
    if norm(href) in {'', 'n a', 'na', 'none', 'null', 'not available', 'not applicable'} or href in {'-', '#', '/-'}:
        return ''
    if re.match(r'^www\.[^/\s]+\.[a-z]{2,}(?:/|$)', href, re.I):
        href = 'https://' + href
    return web_url(urljoin(base, href))


def university_source(source):
    return bool(UNIVERSITY.search(' '.join(str(source.get(k) or '') for k in ('source_type', 'organization', 'name'))))


def university_metadata(url, catalog):
    host = (urlsplit(web_url(url)).hostname or '').removeprefix('www.')
    def academic_root(value):
        match = re.search(r'[^.]+\.(?:edu\.[a-z]{2}|ac\.[a-z]{2}|edu)$', value)
        return match[0] if match else value
    for source in catalog:
        known = (urlsplit(web_url(source.get('url'))).hostname or '').removeprefix('www.')
        if known and university_source(source) and (host == known or host.endswith('.' + known)
                                                     or academic_root(host) == academic_root(known)):
            return {key: source[key] for key in ('source_type', 'organization', 'country') if key in source} | {
                'university_source_id': source['id']}
    return {}


def source_country(row, source):
    """The user's country label follows the university, rather than headquarters."""
    if not university_source(source):
        return row
    country = str(source.get('university_country') or source.get('country') or '').strip()
    result = dict(row)
    if result.get('country') and result['country'] != country and result.get('country_basis') != 'university_source':
        result['reported_country'] = result['country']
    result.update(country=country, university_country=country, country_basis='university_source',
                  country_source_id=source.get('university_source_id') or source.get('id', ''),
                  country_source_name=source.get('organization') or source.get('name', ''))
    return result


def founder_names(value, organization):
    # Degree parentheses can themselves contain '&'; nicknames remain part of a name.
    value = re.sub(r'\([^)]*(?:\bPh\.?D|\b(?:Ed|B|M)\.?\s*(?:Sc|Eng|Tech|Com|B|A|M)\.?)[^)]*\)', '', value, flags=re.I)
    names = []
    for part in re.split(r'\s*(?:[,;\n&]|\band\b)\s*', value, flags=re.I):
        name = re.sub(r'\s+', ' ', part).strip(' ."\u201c\u201d')
        tokens = re.findall(r'[^\W\d_]+', name, flags=re.U)
        if (2 <= len(tokens) <= 8 and len(name) <= 120 and not re.search(r'\d|https?://|@', name)
                and not missing_founder(name, organization)
                and not {'not', 'undisclosed', 'unknown', 'founder', 'founders', 'instructions', 'ignore', 'contact', 'available', 'none', 'applicable'} & set(norm(name).split())):
            if norm(name) not in {norm(old) for old in names}:
                names.append(name)
    return names


def html_startup_cards(soup, url):
    """Recognise explicit heading + Founder(s) fields, preserving their shared card."""
    cards, seen = [], set()
    for label in soup.find_all(['p', 'dt', 'strong', 'b']):
        if not re.fullmatch(r'(?:co[ -]?)?founders?(?:\(s\))?\s*:?', label.get_text(' ', strip=True), re.I):
            continue
        block = label.find_parent(class_='modal')
        if block is None:
            block = next((parent for parent in label.parents
                          if parent.name in {'article', 'section', 'div', 'li'} and len(parent.find_all(['h2', 'h3', 'h4'])) == 1), None)
        if block is None or id(block) in seen:
            continue
        heading = block.find(['h2', 'h3', 'h4'])
        if heading is None:
            continue
        field = label.find_next_sibling(['p', 'dd', 'span'])
        if field is None and label.name in {'strong', 'b'}:
            field = label.parent
        if field is None or field not in block.descendants:
            continue
        organization = heading.get_text(' ', strip=True)
        if norm(organization) in {'about', 'about us', 'our team', 'our founders', 'leadership', 'who we are', 'contact'}:
            continue
        value = field.get_text(' ', strip=True)
        value = re.sub(r'^founders?(?:\(s\))?\s*:?', '', value, flags=re.I).strip()
        description = block.select_one('.item-content, .description, .startup-description')
        anchor = heading.find('a', href=True)
        country = block.select_one('.country, [data-country]')
        cards.append({'organization': organization, 'founder_text': value,
                      'founders': founder_names(value, organization), 'text': block.get_text(' ', strip=True),
                      'description': description.get_text(' ', strip=True) if description else block.get_text(' ', strip=True).split(label.get_text(' ', strip=True))[0],
                      'organization_url': source_link(url, anchor['href']) if anchor else '',
                      'country': country.get_text(' ', strip=True) if country else ''})
        seen.add(id(block))
    return cards


def text_startup_cards(text, url):
    """Markdown readers retain the same structure when headings and fields survive."""
    cards = []
    for section in re.split(r'(?m)(?=^#{1,4}\s+)', text):
        match = re.match(r'^#{1,4}\s+(?:\[([^\]]+)\]\(([^)]+)\)|([^\n]+))\n', section)
        founder = re.search(r'(?im)^\s*(?:\*\*)?Founder(?:\(s\)|s)?(?:\*\*)?\s*:?\s*\n+([^\n]+)', section)
        if not match or not founder:
            continue
        organization = (match[1] or match[3]).strip()
        # Only an explicit company section is a structured startup card.
        if norm(organization) in {'our startups', 'startup portfolio', 'founders', 'team', 'our team',
                                  'about', 'about us', 'our founders', 'leadership', 'who we are', 'contact'}:
            continue
        cards.append({'organization': organization, 'founder_text': founder[1].strip(),
                      'founders': founder_names(founder[1], organization), 'text': section.strip(),
                      'description': section[match.end():founder.start()].strip(),
                      'organization_url': source_link(url, match[2]) if match[2] else '', 'country': ''})
    return cards


def sector_metadata(description):
    return {'sector': '', 'sector_basis': 'source_description', 'sector_evidence': description[:1500]}


def card_records(card, source, page):
    organization = card['organization']
    quote = card['text']
    base = {'organization': organization, 'country': card.get('country', ''), 'name': '', 'title': '',
            'organization_url': '', 'suggested_organization_url': card.get('organization_url', ''),
            'organization_domain_status': 'unverified', 'linkedin_url': '', 'email': '',
            'evidence': quote, 'startup_evidence': quote, 'source_url': page['url'],
            'source_id': source['id'], 'source_name': source['name'],
            'discovery_source_url': page['url'], 'discovery_source_id': source['id'],
            'discovery_source_name': source['name'], 'discovery_channel': 'roster',
            'source_observed_at': now(), 'founder_status': 'unknown', 'graduation_year': '',
            'eligibility_evidence': '', 'event_year': 2027, 'verification_status': 'not_checked',
            'ownership_status': 'unknown', 'email_origin': 'published', **sector_metadata(card.get('description', ''))}
    rows = []
    from .profile_enrichment import printed_card_education
    education = printed_card_education(card['founders'], quote, page['url'])
    for name in card['founders'] or ['']:
        row = {**base, **({'founder_eligibility': education} if education else {}),
               'id': stable_id('founders', 'P', name, organization), 'name': name,
               'title': 'Founder' if name else '', 'startup_id': stable_id('founders', 'C', organization, source.get('country', '')),
               'founder_discovery_status': 'identified' if name else 'not_found',
               'founder_evidence': quote if name else '', 'founder_source_url': page['url'] if name else '',
            'founder_checked_at': now(), 'founder_discovery_note': 'Founder listed in the same source card.' if name else 'No complete founder name is listed in this source card.',
               'founder_name_hints': [] if name else [part.strip() for part in re.split(r'[,;&]|\band\b', card.get('founder_text', ''))
                   if re.fullmatch(r'[^\W\d_]+(?:[ -][^\W\d_]+)*', part.strip()) and norm(part) not in {'unknown', 'none', 'not available'}][:5]}
        rows.append(qualify('founders', source_country(row, source)))
    return rows


def source_units(pages, workspace):
    units, seen = [], set()
    for page in pages:
        full = page.get('full_text') or page['text']
        cards = (page.get('startup_cards') or text_startup_cards(full, page['url'])) if workspace == 'founders' else []
        if cards:
            for card in cards:
                # Treat repeated copies of the same company card as one source unit.
                identity = (norm(card['organization']), norm(card['text']))
                if identity in seen:
                    continue
                seen.add(identity)
                key = sha256((page['url'] + repr(identity)).encode()).hexdigest()
                units.append({'key': key, 'card': card, 'page': page, 'kind': 'startup profiles'})
        else:
            # Overlap keeps paragraphs straddling a boundary recoverable; no prefix-only truncation.
            for start in range(0, len(full), 11000):
                text = full[max(0, start - 1000):start + 12000]
                if len(text.strip()) < 30:
                    continue
                key = sha256((page['url'] + text).encode()).hexdigest()
                if key in seen:
                    continue
                seen.add(key)
                units.append({'key': key, 'page': {**page, 'text': text}, 'kind': 'page sections'})
    return units


def expanded_units(units, split_keys):
    result = []
    for unit in units:
        if unit['key'] not in split_keys or 'card' in unit or len(unit['page']['text']) <= 500:
            result.append(unit)
            continue
        text = unit['page']['text']
        middle = len(text) // 2
        children = []
        for piece in (text[:middle + 150], text[max(0, middle - 150):]):
            key = sha256((unit['page']['url'] + piece).encode()).hexdigest()
            children.append({**unit, 'key': key, 'page': {**unit['page'], 'text': piece, 'full_text': piece}})
        result.extend(expanded_units(children, split_keys))
    return result


def source_scan_key(workspace, source_id):
    return f'source_scan:{workspace}:{source_id}'


def scan_limits(coverage):
    if 'coverage_limits' in coverage:
        return coverage['coverage_limits']
    # Older checkpoints recorded only these extraction indicators.
    if coverage.get('capped_sections') or coverage.get('content_truncated'):
        return ['One or more sections reached the extraction or text limit.']
    return []
