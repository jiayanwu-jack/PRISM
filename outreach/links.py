"""Conservative validation for external links shown in contact tables."""

from __future__ import annotations

from functools import lru_cache
import re
import unicodedata
from urllib.parse import parse_qs, unquote, urlparse


def safe_web_url(value: object, *, allow_bare_domain: bool = False) -> str:
    raw = str(value or "").strip()
    if not raw or len(raw) > 2048 or re.search(r"\s", raw):
        return ""
    if allow_bare_domain and "://" not in raw and "/" not in raw and "@" not in raw:
        raw = f"https://{raw}"
    try:
        parsed = urlparse(raw)
        host = parsed.hostname or ""
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or not host or "." not in host:
        return ""
    if parsed.username or parsed.password:
        return ""
    return raw


def _page_key(url: str) -> tuple:
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        return (url,)
    return ((parsed.hostname or '').casefold().removeprefix('www.'),
            None if port in {None, 80, 443} else port,
            parsed.path.rstrip('/'), parsed.query)


def _name_parts(value: object) -> list[str]:
    text = unicodedata.normalize('NFKD', str(value or '')).casefold()
    text = ''.join(c for c in text if not unicodedata.combining(c))
    return [s for s in re.findall(r'[^\W\d_]+', text) if s not in {'dr', 'prof', 'professor', 'mr', 'mrs', 'ms'}]


def _personal_profile(url: str, candidate_name: object) -> bool:
    """Recognise individual profiles without treating discovery evidence as a bio.

    Unknown pages stay unlinked. This is display-time classification of saved
    URLs, not an extra search, page fetch or claim that a profile was verified.
    """
    parsed = urlparse(url)
    host = (parsed.hostname or '').casefold().removeprefix('www.')
    path = unquote(parsed.path).casefold()
    query = parse_qs(parsed.query)
    if host == 'linkedin.com' or host.endswith('.linkedin.com'):
        return bool(re.match(r'^/in/[^/]+(?:/|$)', path) or
                    re.match(r'^/pub/(?!dir(?:/|$))[^/]+/', path))
    if host == 'orcid.org':
        return bool(re.fullmatch(r'/\d{4}-\d{4}-\d{4}-\d{3}[\dx]/?', path))
    if host == 'openalex.org':
        return bool(re.fullmatch(r'/a\d+/?', path))
    if host == 'scholar.google.com':
        return path == '/citations' and bool(query.get('user', [''])[0].strip())
    if host == 'researchgate.net':
        return bool(re.match(r'^/profile/[^/]+(?:/|$)', path))
    if host in {'semanticscholar.org', 'scopus.com'}:
        return bool(re.match(r'^/author/[^/]+/\d+/?$', path)) if host == 'semanticscholar.org' else (
            path == '/authid/detail.uri' and bool(query.get('authorId', [''])[0].strip()))
    segments = [s for s in path.split('/') if s]
    # News mentioning a person, company pages and shared team/directory pages
    # are evidence links, not individual information pages.
    if any(s in {'news', 'newsroom', 'press', 'articles', 'blog', 'stories', 'jobs', 'search'} for s in segments):
        return False
    names = _name_parts(candidate_name)
    if not names:
        return False
    identity = names[:1] + names[-1:] if len(names) > 1 else names

    def names_match(value):
        words = _name_parts(value)
        return all(n in words for n in identity) or ''.join(identity) == ''.join(words)

    markers = {'people', 'person', 'staff', 'faculty', 'researcher', 'researchers', 'profile', 'profiles',
               'speaker', 'speakers', 'member', 'members', 'team', 'bio', 'biography', 'about',
               'leadership', 'management', 'founder', 'founders', 'author', 'authors', 'expert', 'experts'}
    for index, segment in enumerate(segments[:-1]):
        if segment in markers and any(names_match(re.sub(r'\.(?:html?|php|aspx?)$', '', part))
                                     for part in segments[index + 1:]):
            return True
    if segments and host.split('.')[0] in markers and names_match(re.sub(r'\.(?:html?|php|aspx?)$', '', segments[-1])):
        return True
    # An individually named personal website can have its profile at the root.
    return len(names) > 1 and not segments and names_match(host.split('.')[0])


def candidate_profile_url(linkedin_url: object, source_url: object, organization_url: object = '',
                          *, alternative_urls=(), candidate_name: object = '') -> str:
    """Link a name only to a saved personal profile, preferring LinkedIn."""
    return _profile_url(*(str(value or '') for value in (candidate_name, organization_url, linkedin_url, source_url, *alternative_urls)))


@lru_cache(maxsize=20_000)
def _profile_url(candidate_name: str, organization_url: str, *urls: str) -> str:
    """Every table row needs this each time it is shown, so the answer is kept."""
    organization = safe_web_url(organization_url)
    profiles = []
    for value in urls:
        url = safe_web_url(value)
        if (url and (not organization or _page_key(url) != _page_key(organization))
                and _personal_profile(url, candidate_name)):
            profiles.append(url)
    return next((url for url in profiles if (urlparse(url).hostname or '').casefold().removeprefix('www.')
                 == 'linkedin.com' or (urlparse(url).hostname or '').casefold().endswith('.linkedin.com')),
                profiles[0] if profiles else '')
