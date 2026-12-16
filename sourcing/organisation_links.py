"""Reuse recorded organisation websites without inferring URLs from emails."""
from urllib.parse import urlsplit

from .domain import norm, web_url
from .provenance import metadata

URL_FIELDS = ('organization_url', 'organisation_url', 'organization_website', 'official_domain')


def organisation_url(row):
    original = row.get('outreach_original') or {}
    for data in (row, metadata(original.get('source_metadata')), metadata(row.get('source_metadata')), original):
        for field in URL_FIELDS:
            value = str(data.get(field) or '').strip()
            if norm(value) in {'', 'nan', 'n a', 'none', 'null', 'unknown', 'not available'}:
                continue
            url = web_url(value)
            try:
                parsed = urlsplit(url)
                if url and parsed.hostname and not any(c.isspace() for c in parsed.hostname):
                    parsed.port  # Reject malformed port/scheme-like values.
                    return url
            except ValueError:
                continue
    return ''


def unambiguous_url(urls):
    if not urls:
        return ''
    hosts = {(urlsplit(url).hostname or '').removeprefix('www.') for url in urls}
    parent = min(hosts, key=len)
    if not all(host == parent or host.endswith('.' + parent) for host in hosts):
        return ''
    return min(urls, key=lambda url: (len(url), url))


def link_organisations(records, known=()):
    by_organisation, by_country = {}, {}
    for row in [*known, *records]:
        organization = norm(row.get('organization'))
        url = organisation_url(row)
        if organization and url:
            by_organisation.setdefault(organization, set()).add(url)
            by_country.setdefault((organization, norm(row.get('country'))), set()).add(url)
    result = []
    for row in records:
        organization = norm(row.get('organization'))
        regional = by_country.get((organization, norm(row.get('country'))), set()) if row.get('country') else set()
        url = organisation_url(row) or unambiguous_url(regional or by_organisation.get(organization, set()))
        result.append({**row, 'organization_url': url})
    return result
