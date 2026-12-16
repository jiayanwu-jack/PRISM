"""Run-local reader failures; never turn a website block into an empty result."""
from urllib.parse import urlsplit


HARD_BLOCKS = {401, 403, 407, 429, 451, 999}


class SourceHTTPError(ValueError):
    def __init__(self, status_code):
        self.status_code = int(status_code)
        super().__init__(f'The source website returned HTTP {self.status_code}.')


class PageAccessBlocked(ValueError):
    pass


class SourceReadTimeout(ValueError):
    pass


class BrowserReadError(ValueError):
    pass


class HostCooldown(PageAccessBlocked):
    pass


class ResearchFailures:
    """Keep failure counts in a saved search checkpoint."""

    limit = 2

    def __init__(self, saved):
        self.entries = dict(saved or {})

    def exhausted(self, key):
        return self.entries.get(key, {}).get('count', 0) >= self.limit

    def record(self, key, reason, *, permanent=False):
        count = self.entries.get(key, {}).get('count', 0)
        self.entries[key] = {'count': self.limit if permanent else min(self.limit, count + 1), 'reason': reason}

    def clear(self, key):
        self.entries.pop(key, None)

    def page_error(self, key, error, *, fetched):
        if isinstance(error, SourceHTTPError):
            self.record(key, str(error), permanent=error.status_code in {404, 410})
        elif isinstance(error, PageAccessBlocked):
            self.record(key, 'The website blocked automated access.')
        elif isinstance(error, SourceReadTimeout):
            self.record(key, 'The website did not respond in time.')
        elif isinstance(error, BrowserReadError):
            self.record(key, str(error))
        else:
            reason = 'A page could be read but its evidence could not be analysed.' if fetched else 'A page could not be read.'
            self.record(key, reason)


def verification_failure_note(*failures):
    reasons = dict.fromkeys(entry['reason'] for failures_by_key in failures
                            for entry in failures_by_key.entries.values())
    return ' '.join(reasons)


def read_host(url):
    host = (urlsplit(url).hostname or '').casefold().removeprefix('www.')
    return 'linkedin.com' if host.endswith('.linkedin.com') else host


def mark_blocked(providers, url):
    if not hasattr(providers, '_blocked_read_hosts'):
        providers._blocked_read_hosts = set()
    providers._blocked_read_hosts.add(read_host(url))


def check_host(providers, url):
    if read_host(url) in getattr(providers, '_blocked_read_hosts', set()):
        raise HostCooldown('This website blocked earlier reads in this search. Other public sources will be tried; '
                           'the unfinished page can be retried in a new search.')
