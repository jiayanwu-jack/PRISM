"""Bounded local protocol requests. No mailbox access, server tickets or sending."""
import base64
import gzip
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import time

from .formatted_message import formatted_body

HELPER_FILENAME = 'PRISM_Outlook_Helper.exe'
HELPER_PATH = Path(__file__).resolve().parents[1] / 'assets' / HELPER_FILENAME
HELPER_MANIFEST = HELPER_PATH.with_name('outlook_helper_manifest.json')
# The installer's fixed location, and the window title every release carries as UTF-16 text.
INSTALLED_HELPER = Path(os.getenv('LOCALAPPDATA') or Path.home()) / 'PRISM' / 'OutlookHelper' / HELPER_FILENAME
VERSION_MARK = re.compile(re.escape('PRISM Outlook Helper '.encode('utf-16-le')) + rb'((?:[0-9.]\x00)+)')
MAX_URI = 24000  # Leave room for the executable path in Windows' command line.
MAX_MESSAGES = 20
MAX_JSON = 524288


def helper_version_parts(version):
    if isinstance(version, str) and re.fullmatch(r'[0-9]{1,7}(?:\.[0-9]{1,7}){2}', version):
        return tuple(map(int, version.split('.')))
    return None


def installed_helper_version():
    """Read the version of the helper installed on this PC, or None when this process cannot tell.

    Only a local PRISM runs on the PC that has the helper. Reading the file reflects an update
    immediately, whereas a reported version stays the same until the helper next contacts PRISM.
    """
    from prism.access import cloud_mode
    if cloud_mode():
        return None
    try:
        found = VERSION_MARK.findall(INSTALLED_HELPER.read_bytes())
    except OSError:
        return None
    versions = [parts for mark in found if (parts := helper_version_parts(_three_parts(mark.decode('utf-16-le'))))]
    return '.'.join(map(str, max(versions))) if versions else None


def _three_parts(version):
    parts = version.split('.')
    return '.'.join([*parts, *['0'] * (3 - len(parts))])


def helper_update_message(device):
    """Describe an available update, only when the helper is known to be older than this release.

    ``device['version']`` is None until the helper reports one, and blank for helpers
    that contacted PRISM before they could report it. Unknown is not outdated.
    """
    installed = installed_helper_version() or device['version']
    if installed is None or not HELPER_MANIFEST.is_file():
        return ''
    latest = json.loads(HELPER_MANIFEST.read_text(encoding='utf-8'))['version']
    if not installed:
        return f'Your Windows helper is out of date. Install version {latest} to update it.'
    if helper_version_parts(installed) < helper_version_parts(latest):
        return f'Your Windows helper is version {installed}. Version {latest} is available.'
    return ''


class _Segments(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.href = None
        self.list_marker = None
        self.list_number = 1

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.href = dict(attrs).get('href')
        elif tag == 'br':
            return  # Within an empty paragraph the block boundary supplies the break.
        elif tag in {'p', 'li'}:
            if self.parts:
                self.handle_data('\n')
            if tag == 'li' and self.list_marker == 'ul':
                self.handle_data('• ')
            elif tag == 'li' and self.list_marker == 'ol':
                self.handle_data(f'{chr(96 + self.list_number)}. ')
                self.list_number += 1
        elif tag in {'ul', 'ol'}:
            self.list_marker = tag
            self.list_number = int(dict(attrs).get('start', 1))

    def handle_endtag(self, tag):
        if tag == 'a':
            self.href = None
        elif tag in {'ul', 'ol'}:
            self.list_marker = None

    def handle_data(self, text):
        if not text:
            return
        part = {'text': text}
        if self.href:
            part['href'] = self.href
        if self.parts and self.parts[-1].get('href') == self.href:
            self.parts[-1]['text'] += text
        else:
            self.parts.append(part)


def helper_message(row):
    """Keep the legacy text segments and attach the restricted rich fragment."""
    html = formatted_body(row['body'])
    parser = _Segments()
    parser.feed(html)
    result = {'to': row['email'], 'subject': row['subject'], 'parts': parser.parts}
    if any(mark in html for mark in ('<strong>', '<ul ', '<ol ', 'data-prism-layout=', 'data-prism-word=', 'data-prism-font=')):
        result['formatted'] = html
    if row.get('invitation_id'):
        result['invitation_id'] = row['invitation_id']
    return result


def helper_uri(rows, *, now=None):
    pending = [row for row in rows if not row.get('sent')]
    if not pending or len(pending) > MAX_MESSAGES:
        return None
    payload = {'version': 2, 'created': int(time.time() if now is None else now),
               'messages': [helper_message(row) for row in pending]}
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(raw) > MAX_JSON:
        return None
    encoded = base64.urlsafe_b64encode(gzip.compress(raw, mtime=0)).decode('ascii').rstrip('=')
    uri = 'prism-outlook://compose/?data=' + encoded
    return uri if len(uri) <= MAX_URI else None
