"""Reject publication pages masquerading as startup portfolios."""
import re
from urllib.parse import urlsplit


def source_issue(page, workspace):
    if workspace != 'founders' or page.get('startup_cards'):
        return ''
    text = page.get('full_text') or page.get('text', '')
    document = page.get('document') or urlsplit(page.get('url', '')).path.lower().endswith('.pdf')
    publication = bool(re.search(r'citation for published version|document version.{0,80}pre.?print|doi\s*:\s*10\.', text, re.I | re.S))
    if document and publication:
        return ('This URL is a research publication rather than a startup portfolio. '
                'Replace it with the university’s current startup or spin-out portfolio URL before searching candidates.')
    return ''
