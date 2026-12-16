"""Shared crawler adapters; the local reader remains an independent fallback.

Traversal belongs to roster_pages, so every provider has the same page budget,
pagination rules and source provenance. One adapter request reads one page.
"""
from __future__ import annotations

import asyncio
import os
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit

from .domain import web_url
from .providers import public_url, SearchStopped, UsageLimitReached
from .roster import html_page, read_page, blocked_content, PageAccessBlocked
from .budgets import fallback_context
from .page_access import BrowserReadError, SourceHTTPError, SourceReadTimeout, HARD_BLOCKS, HostCooldown, check_host, mark_blocked, read_host


def markdown_page(url, markdown, links=()):
    from .startup_roster import source_link
    found = [{'url': source_link(url, href), 'text': label}
             for label, href in re.findall(r'\[([^\]]+)\]\(([^\s)]+)\)', markdown)]
    for link in links:
        href = link.get('href', link.get('url', '')) if isinstance(link, dict) else str(link)
        found.append({'url': source_link(url, href),
                      'text': link.get('text', '') if isinstance(link, dict) else ''})
    return {'url': url, 'text': markdown[:100000], 'full_text': markdown[:1000000],
            'content_truncated': len(markdown) > 1000000, 'links': found}


async def _crawl4ai(url, providers):
    os.environ.setdefault('CRAWL4AI_NO_CLOUD_NOTICE', '1')
    from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode
    timeout = int(providers.config.get('crawler_timeout_seconds', 30))
    options = {'headless': True, 'verbose': False, 'enable_stealth': False, 'ignore_https_errors': False}
    async with AsyncWebCrawler(config=BrowserConfig(**options)) as crawler:
        # Crawl4AI creates contexts lazily. Keep the same service-worker policy
        # as the independent Playwright reader so routing cannot be bypassed.
        browser = crawler.crawler_strategy.browser_manager.browser
        create_context = browser.new_context
        async def secure_context(**kwargs):
            return await create_context(**{**kwargs, 'service_workers': 'block'})
        browser.new_context = secure_context
        async def protect(page, context, **kwargs):
            providers.check_running()
            await context.route_web_socket('**/*', lambda socket: socket.close())
            async def route_request(route):
                providers.check_running()
                if route.request.resource_type in {'image', 'media', 'font'}:
                    return await route.abort()
                try:
                    public_url(route.request.url)
                except ValueError:
                    return await route.abort()
                await route.continue_()
            await context.route('**/*', route_request)
            return page
        crawler.crawler_strategy.set_hook('on_page_context_created', protect)
        result = await crawler.arun(url, config=CrawlerRunConfig(
            cache_mode=CacheMode.BYPASS, page_timeout=timeout * 1000,
            wait_until='domcontentloaded', delay_before_return_html=1.0,
            process_iframes=False, verbose=False))
        providers.check_running()
        if result.status_code and result.status_code >= 400:
            raise SourceHTTPError(result.status_code)
        if not result.success:
            raise ValueError('Crawl4AI could not read this page.')
        final = public_url(result.url or url)
        if result.html:
            return html_page(final, result.html)
        return markdown_page(final, getattr(result.markdown, 'raw_markdown', str(result.markdown)))


def crawl_page(url, providers, provider):
    url = public_url(url)
    providers.check_running()
    if provider == 'Firecrawl':
        key = providers.settings.key('Firecrawl')
        if not key:
            raise ValueError('Configure Firecrawl in Settings first.')
        providers.reserve('crawl', 'Firecrawl')
        response = providers.request('POST', 'https://api.firecrawl.dev/v2/scrape', provider='Firecrawl',
            headers={'Authorization': 'Bearer ' + key}, json={
                'url': url, 'formats': ['rawHtml', 'markdown', 'links'], 'onlyMainContent': False,
                'timeout': int(providers.config.get('crawler_timeout_seconds', 30)) * 1000})
        data = response.get('data') or {}
        metadata = data.get('metadata') or {}
        if int(metadata.get('statusCode') or 200) >= 400:
            raise SourceHTTPError(metadata['statusCode'])
        if response.get('success') is False:
            raise ValueError('Firecrawl could not read this page.')
        final = public_url(metadata.get('sourceURL') or metadata.get('url') or url)
        html = data.get('rawHtml') or data.get('html')
        if len(html or data.get('markdown') or '') > 5_000_000:
            raise ValueError('The crawled page exceeds the download limit.')
        page = html_page(final, html) if html else markdown_page(final, data.get('markdown') or '', data.get('links') or [])
    elif provider == 'Crawl4AI':
        # An unavailable optional installation must not consume a request.
        from importlib.util import find_spec
        if find_spec('crawl4ai') is None:
            raise ValueError('Crawl4AI is not installed. Run the sourcing dependency installer.')
        providers.reserve('crawl', 'Crawl4AI')
        try:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                page = asyncio.run(_crawl4ai(url, providers))
            else:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    page = pool.submit(lambda: asyncio.run(_crawl4ai(url, providers))).result()
        except (UsageLimitReached, SearchStopped, SourceHTTPError):
            raise
        except Exception:
            raise ValueError('Crawl4AI could not read this page. Check the browser installation or enable fallback.') from None
    else:
        raise ValueError('Choose a supported crawler.')
    if not page.get('text', '').strip():
        raise ValueError(f'{provider} returned no readable content.')
    return {**page, 'reader': provider}


def research_page(url, providers, fetch):
    check = getattr(providers, 'check_running', None)
    if check:
        check()
    config = getattr(providers, 'config', {})
    primary = config.get('crawler_provider', 'Built-in reader')
    document = urlsplit(url).path.lower().endswith('.pdf')
    if document:
        primary = 'Built-in reader'
    cache = getattr(providers, '_research_page_cache', None)
    if cache is None:
        cache = providers._research_page_cache = {}
    if url in cache:
        return cache[url]
    try:
        check_host(providers, url)
    except HostCooldown:
        if getattr(providers, 'crawl_attempts', None) is not None:
            providers.crawl_attempts.append({'url': url, 'provider': primary, 'status': 'skipped', 'reason': 'host_cooldown'})
        raise
    errors = getattr(providers, '_research_page_errors', None)
    if errors is None:
        errors = providers._research_page_errors = {}
    if url in errors:
        raise ValueError(errors[url])
    order = [primary]
    if config.get('crawler_fallback', True) and not document:
        order += [name for name in ('Built-in reader', 'Crawl4AI') if name != primary]
    free_options = [name for name in order[1:] if name != 'Firecrawl']
    with fallback_context(providers, free_options) as outcome:
        try:
            result = _read_chain(url, providers, fetch, config, order, cache, outcome)
            getattr(providers, '_read_host_failures', {}).pop(read_host(url), None)
            return result
        except (UsageLimitReached, SearchStopped):
            raise
        except ValueError as exc:
            # Only our own sanitised messages leave _read_chain. Never store
            # arbitrary adapter errors which may include request credentials.
            errors[url] = str(exc)
            if isinstance(exc, SourceHTTPError) and exc.status_code in {404, 410}:
                raise
            failures = getattr(providers, '_read_host_failures', None)
            if failures is None:
                failures = providers._read_host_failures = {}
            host = read_host(url)
            failures[host] = failures.get(host, 0) + 1
            if isinstance(exc, PageAccessBlocked) or failures[host] >= 2:
                mark_blocked(providers, url)
            raise


def _read_chain(url, providers, fetch, config, order, cache, outcome):
    attempts = getattr(providers, 'crawl_attempts', None)
    free_only, budget_error, browser_error = False, None, None
    for name in order:
        if free_only and name == 'Firecrawl':
            continue
        # The built-in fetcher validates requests/redirects itself. Delegated
        # crawlers must have their target validated before any attempt.
        if name != 'Built-in reader':
            url = public_url(url)
        try:
            page = (read_page(url, providers, fetch) if name == 'Built-in reader'
                    else crawl_page(url, providers, name))
            if blocked_content(page):
                raise PageAccessBlocked('The website blocked automated access.')
            if (not page.get('text', '').strip()
                    or name != 'Built-in reader' and len(page['text']) < 120):
                raise ValueError('No readable page content.')
            if attempts is not None:
                attempts.append({'url': url, 'provider': name, 'status': 'success'})
            outcome['succeeded_with'] = name
            cache[url] = {**page, 'reader': name}
            return cache[url]
        except UsageLimitReached as exc:
            if not exc.provider or not config.get('crawler_fallback', True):
                raise
            free_only, budget_error = True, exc
            if attempts is not None:
                attempts.append({'url': url, 'provider': name, 'status': 'limit'})
        except SearchStopped:
            raise
        except SourceReadTimeout:
            if attempts is not None:
                attempts.append({'url': url, 'provider': name, 'status': 'failed', 'reason': 'timeout'})
            raise
        except SourceHTTPError as exc:
            if attempts is not None:
                attempts.append({'url': url, 'provider': name, 'status': 'failed', 'http_status': exc.status_code})
            if exc.status_code in HARD_BLOCKS:
                mark_blocked(providers, url)
                raise PageAccessBlocked('The website blocked automated access. Other public sources will be tried; '
                                        'this host is paused for the rest of this search.') from None
            if exc.status_code in {404, 410}:
                raise
        except PageAccessBlocked:
            if attempts is not None:
                attempts.append({'url': url, 'provider': name, 'status': 'failed'})
            mark_blocked(providers, url)
            raise PageAccessBlocked('The website blocked automated access. This host is paused for the rest of this search; '
                                    'use another public source or retry in a new search.') from None
        except BrowserReadError as exc:
            browser_error = exc
            if attempts is not None:
                attempts.append({'url': url, 'provider': name, 'status': 'failed', 'reason': 'browser'})
        except Exception:
            # Library messages can include request headers. Keep diagnostics safe.
            if attempts is not None:
                attempts.append({'url': url, 'provider': name, 'status': 'failed'})
    if budget_error:
        raise budget_error
    if browser_error:
        raise browser_error
    raise ValueError('The configured crawler and page-reading fallbacks could not read this source. Check Settings.') from None
