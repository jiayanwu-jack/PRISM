"""Bounded public-page reading, with optional JavaScript rendering."""
from __future__ import annotations

import os
import re
from hashlib import sha256
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from .domain import web_url
from .providers import public_url, SearchStopped, UsageLimitReached
from .page_access import BrowserReadError, PageAccessBlocked, SourceHTTPError, SourceReadTimeout, HARD_BLOCKS


ROSTER_LINK = re.compile(r'founder|team|leadership|faculty|portfolio|startup|venture|spin.?out|people|staff|profile|speaker|panel|agenda|programme|about|company|companies|cohort|finalist|directory', re.I)


def blocked_content(page):
    text = str(page.get('text') or '').strip()
    return bool(re.search(r'incapsula incident id|cloudflare ray id|enable javascript|checking your browser', text[:3000], re.I)
                or len(text) < 1500 and re.match(r'request unsuccessful|access denied|just a moment|verify (?:that )?you are human', text, re.I))


def access_wall(page):
    text = str(page.get('text') or '').strip()
    return bool(re.search(r'incapsula incident id|cloudflare ray id', text[:3000], re.I)
                or len(text) < 1500 and re.match(r'request unsuccessful|access denied|just a moment|verify (?:that )?you are human', text, re.I))


def listing_link(link):
    label = str(link.get('text', '')).strip()
    return ('next' in link.get('rel', []) or bool(re.fullmatch(
        r'\d+|next(?: page)?|[›»→]|view all(?: companies| people| speakers)?|full portfolio|load more', label, re.I)))


def html_page(url, html):
    from .startup_roster import html_startup_cards, source_link
    soup = BeautifulSoup(html, 'html.parser')
    for template in soup.select('template'):
        template.replace_with(BeautifulSoup(template.decode_contents(), 'html.parser'))
    next_links = [{'url': web_url(urljoin(url, tag['href'])), 'text': 'Next page', 'rel': ['next']}
                  for tag in soup.select('link[rel~="next"][href]')]
    for tag in soup.select('a[href]'):
        label = tag.get_text(' ', strip=True) or tag.get('aria-label', '')
        link = {'url': web_url(urljoin(url, tag['href'])), 'text': label, 'rel': tag.get('rel', [])}
        if listing_link(link):
            next_links.append(link)
    # Navigation is useful for traversal even though it is excluded from the
    # evidence text. Keep its links before removing repetitive page furniture.
    all_links = [{'url': source_link(url, a['href']),
                  'text': a.get_text(' ', strip=True) or a.get('aria-label', '') or a.get('title', ''),
                  'rel': a.get('rel', [])} for a in soup.select('a[href]')]
    for tag in soup(['script', 'style', 'nav', 'footer', 'header']):
        tag.decompose()
    for image in soup.select('img[alt]'):
        image.replace_with(' ' + image.get('alt', '').strip() + ' ')
    for anchor in soup.select('a[href^="mailto:"]'):
        address = anchor['href'][7:].partition('?')[0]
        if address not in anchor.get_text():
            anchor.append(' ' + address)
    text = soup.get_text(' ', strip=True)
    return {'url': url, 'title': soup.title.get_text(' ', strip=True) if soup.title else '',
            'text': text[:100000], 'full_text': text[:1000000], 'content_truncated': len(text) > 1000000,
            'startup_cards': html_startup_cards(soup, url),
            'links': next_links + all_links}


def render_page(url, *, check_running=None, timeout=20):
    """Fresh browser per retry; validate every outbound request and redirect."""
    try:
        from playwright.sync_api import sync_playwright, Error, TimeoutError
    except ImportError:
        raise BrowserReadError('The sourcing browser runtime is not installed.') from None
    check = check_running or (lambda: None)
    check()
    url = public_url(url)
    launched = False
    try:
        with sync_playwright() as p:
            options = {'headless': True}
            if os.getenv('SOURCING_BROWSER_PATH'):
                options['executable_path'] = os.environ['SOURCING_BROWSER_PATH']
            browser = p.chromium.launch(**options)
            launched = True
            try:
                context = browser.new_context(service_workers='block', accept_downloads=False)
                context.route_web_socket('**/*', lambda socket: socket.close())
                def route_request(route):
                    check()
                    if route.request.resource_type in {'image', 'media', 'font'}:
                        return route.abort()
                    try:
                        public_url(route.request.url)
                    except ValueError:
                        return route.abort()
                    route.continue_()
                context.route('**/*', route_request)
                page = context.new_page()
                page.set_default_timeout(timeout * 1000)
                response = page.goto(url, wait_until='domcontentloaded', timeout=timeout * 1000)
                if response and response.status >= 400:
                    raise SourceHTTPError(response.status)
                # A short bounded wait permits client-rendered directory cards.
                for _ in range(4):
                    check()
                    page.wait_for_timeout(400)
                check()
                return {**html_page(public_url(page.url), page.content()), 'rendered': True}
            finally:
                browser.close()
    except SearchStopped:
        raise
    except Error as exc:
        if not launched:
            raise BrowserReadError('Chromium could not start. Check the sourcing browser installation.') from None
        if isinstance(exc, TimeoutError):
            raise SourceReadTimeout('The website did not load in the browser before the timeout.') from None
        if any(code in str(exc) for code in ('ERR_SSL', 'ERR_CERT')):
            raise BrowserReadError('The website could not establish a secure connection.') from None
        raise BrowserReadError('The browser opened but could not load the website.') from None


def read_page(url, providers, fetch):
    check = getattr(providers, 'check_running', None)
    original = None
    error = None
    try:
        original = fetch(url, check_running=check) if check else fetch(url)
    except ValueError as exc:
        if isinstance(exc, (SourceHTTPError, SourceReadTimeout)):
            raise
        error = exc
    if original and access_wall(original):
        raise PageAccessBlocked('The website blocked automated access.')
    listing_shell = bool(original and not original.get('startup_cards') and len(original.get('text', '')) < 1800
                         and re.search(r'portfolio|companies|directory', str(original.get('title', '')) + ' ' + urlsplit(url).path, re.I))
    weak = original is None or len(original.get('text', '')) < 200 or blocked_content(original) or bool(re.search(
        r'javascript is required', original.get('text', ''), re.I)) or listing_shell
    config = getattr(providers, 'config', {})
    if weak and not (original or {}).get('document') and not urlsplit(url).path.lower().endswith('.pdf') and config.get('browser_retry', False):
        if original is not None:
            original = {**original, 'browser_attempted': True}
        try:
            rendered = render_page(url, check_running=check,
                                   timeout=int(config.get('browser_timeout_seconds', 20)))
            if not blocked_content(rendered) and (original is None or len(rendered['text']) > len(original['text'])):
                return rendered
        except (ValueError, ImportError) as exc:
            if isinstance(exc, SourceHTTPError) and exc.status_code in HARD_BLOCKS:
                raise
            warning = getattr(providers, 'warning', None)
            if warning:
                warning(str(exc))
            if original is None:
                raise ValueError(str(exc)) from None
    if original is None:
        raise error
    if blocked_content(original):
        raise PageAccessBlocked('The website blocked automated access. Use another public source URL or a different configured page reader.')
    return original


def roster_pages(first, providers, fetch):
    """Follow useful directory/profile links breadth-first within the page cap."""
    base_limit = max(1, min(10, int(providers.config['max_pages_per_source'])))
    adaptive = providers.config.get('adaptive_source_depth', True)
    limit = base_limit
    strategy = 'standard' if adaptive else 'fixed'
    def host(url):
        return (urlsplit(url).hostname or '').casefold().removeprefix('www.')
    def key(url):
        parts = urlsplit(url)
        return (host(url), parts.path.rstrip('/'), parts.query)
    origin = host(first['url'])
    def trusted(url):
        # NTUitive's own View All link now points to this verified university
        # portfolio. Do not generalise this exception to arbitrary off-site URLs.
        return host(url) == origin or (origin == 'ntuitive.sg' and host(url) == 'ntu.edu.sg'
                                       and urlsplit(url).path.startswith('/innovates/'))
    def cohort_link(link):
        url = web_url(link.get('url'))
        text = str(link.get('text') or '') + ' ' + urlsplit(url).path
        return bool(url and trusted(url) and urlsplit(url).path.lower().endswith('.pdf')
                    and re.search(r'cohort|booklet|team|lift.off|demo.day|startups?|spin.out|founders?', text, re.I))
    if adaptive and first.get('startup_cards') and not any(listing_link(link) and trusted(web_url(link.get('url')))
            and key(web_url(link.get('url'))) != key(first['url']) for link in first.get('links', [])):
        limit, strategy = 1, 'complete_roster'
    pages, queue, seen = [first], [], {key(first['url'])}
    attempts = 1
    failures = 0
    coverage_limits = []
    hashes = {sha256(first.get('text', '').encode()).hexdigest()}
    priority = {}
    def enqueue(page):
        nonlocal limit, strategy
        if adaptive and any(cohort_link(link) for link in page.get('links', [])):
            limit, strategy = max(base_limit, 5), 'cohort_documents'
        for link in sorted(page.get('links', []), key=lambda link: not listing_link(link)):
            url = web_url(link.get('url'))
            if re.search(r'(?:^|/)(?:privacy|cookies?|terms|legal|login|signin)(?:[_.\-/]|$)', urlsplit(url).path, re.I):
                continue
            if url and trusted(url) and (listing_link(link) or not page.get('startup_cards')
                    and ROSTER_LINK.search(link.get('text', '') + ' ' + urlsplit(url).path) or cohort_link(link)):
                if urlsplit(first['url']).scheme == 'https' and urlsplit(url).scheme == 'http' and host(url) == origin:
                    url = urlunsplit(urlsplit(url)._replace(scheme='https'))
                rank = (0 if listing_link(link) or cohort_link(link) else 1 if re.search(
                    r'portfolio|spin.?out|startup|companies|directory|faculty|people',
                    link.get('text', '') + ' ' + urlsplit(url).path, re.I) else 2)
                priority[url] = min(priority.get(url, rank), rank)
                if key(url) not in seen and not any(key(old) == key(url) for old in queue):
                    queue.append(url)
        queue.sort(key=lambda url: priority.get(url, 2))
    enqueue(first)
    while queue and attempts < limit:
        url = queue.pop(0)
        seen.add(key(url))
        attempts += 1
        try:
            page = fetch(url)
            if not trusted(page['url']):
                failures += 1
                continue
            digest = sha256(page.get('text', '').encode()).hexdigest()
            if digest in hashes:
                continue
            hashes.add(digest)
            seen.add(key(page['url']))
            pages.append(page)
            enqueue(page)
        except UsageLimitReached:
            coverage_limits.append('The shared reading allowance was reached while opening source pages.')
            warning = getattr(providers, 'warning', None)
            if warning:
                warning('The shared research allowance was reached. Pages already read remain available.')
            break
        except ValueError:
            failures += 1
    if failures:
        coverage_limits.append(f'{failures:,} linked source page{"s" if failures != 1 else ""} could not be read.')
    if queue and attempts >= limit:
        coverage_limits.append('Additional linked source pages were outside this scan’s page limit.')
    providers.last_source_depth = {'source_page_limit': limit, 'source_depth_strategy': strategy,
                                   'source_pages_read': len(pages), 'source_page_attempts': attempts,
                                   'coverage_limits': coverage_limits}
    return pages
