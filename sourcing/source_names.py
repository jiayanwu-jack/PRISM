"""Qualify generic page titles using recorded organisations or hostnames."""
from __future__ import annotations

from urllib.parse import urlsplit

from .domain import norm, web_url


GENERIC_WORDS = set('''
a an the our us who we are about all official page pages website homepage web site
source sources directory directories list lists listing listings index team teams
people staff members member personnel faculty professors professor researcher researchers
research academic academics leadership leaders leader senior executive executives management
board boards directors director partner partners investor investors investment investments co
contact contacts information meet find explore discover view search
portfolio portfolios company companies startup startups start up student founders founder venture ventures
spinout spinouts spinoff spinoffs spin out off entrepreneurs entrepreneur entrepreneurship
innovation innovations ecosystem report reports incubation incubator accelerator programme program programmes programs
technology technologies tech transfer licensing commercialisation commercialization translation
intellectual property ip knowledge office offices centre centres center centers services service
guide guides unit units department departments division divisions group groups
strategy policy engineering sustainability climate emerging digital economy responsibilities
of for and or with at in to from new by support opportunities
tto ott tlo kttc
equipo equipa teamet und kontakt notre équipe equipe nuestro nosotros
'''.split())

GENERIC_TITLES = {'who we are', 'singapore partners', 'nordic startup directory'}
TEAM_TITLES = {'team page', 'our team', 'the team', 'meet the team'}


def generic_title(value):
    text = norm(value)
    return not text or text in GENERIC_TITLES or set(text.split()) <= GENERIC_WORDS


def meaningful_source_name(row):
    title = str(row.get('name') or '').strip()
    is_url = title.lower().startswith(('http://', 'https://', 'www.'))
    organisation = str(row.get('organization') or '').strip()
    host = urlsplit(web_url(row.get('url'))).hostname or ''
    if host.startswith('www.'):
        host = host[4:]
    owner = organisation if organisation and not generic_title(organisation) else host
    if title.startswith(owner + ' — ') or (title and not is_url and not generic_title(title)):
        return title
    descriptor = (str(row.get('source_type') or '').strip() or 'Source') if not title or is_url else title
    if norm(descriptor) in TEAM_TITLES:
        descriptor = 'Team'
    if not owner or norm(owner) == norm(descriptor):
        return descriptor
    return f'{owner} — {descriptor}'


def prepare_source(row):
    name = meaningful_source_name(row)
    if name == row.get('name'):
        return row
    return {**row, 'name': name, 'original_source_name': row.get('original_source_name', row.get('name', ''))}


def refresh_source_names(store):
    """Upgrade existing sources once per change, preserving IDs and raw titles."""
    from .config import WORKSPACES
    from .store import sources
    counts = {}
    for workspace in WORKSPACES:
        rows = store.list(sources, workspace)
        changes = [row for row in rows if meaningful_source_name(row) != row.get('name')]
        if changes:
            with store.engine.begin() as conn:
                for row in changes:
                    store._put(conn, sources, workspace, row, expected=row['_revision'])
        counts[workspace] = len(changes)
    return counts
