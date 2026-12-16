"""Portable named links stored in template text, with safe HTML/plain-text output."""
import re
from urllib.parse import urlsplit


LINK_PATTERN = re.compile(r'\[((?:\\.|[^\]\\\n])*)\]\(<([^<>\r\n]+)>\)')
BOLD_PATTERN = re.compile(r'\*\*([^*\n]+)\*\*')
LAYOUT_PATTERN = re.compile(r'\[!layout:(\d{1,4}),(\d{1,4}),(\d{1,4})\]')
WORD_LAYOUT_PATTERN = re.compile(r'\[!word:(\d{1,4}),(\d{1,4}),(\d{1,4}),(auto|exact|atLeast),'
                                 r'(\d{1,4}),(-?\d{1,4}),(left|center|right|justify)\]')
FONT_PATTERN = re.compile(r'\[!font:([\w .-]{0,64}),(\d{1,3}),(b?i?u?s?),([A-Fa-f0-9]{6}|)\](.*?)\[/!font\]')


def safe_link_url(value):
    value = str(value).strip()
    if not value or re.search(r'[\s<>"\x00-\x1f\x7f]', value):
        return False
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() in {'http', 'https'}:
            return bool(parsed.hostname and not parsed.username and not parsed.password)
        if parsed.scheme.lower() == 'mailto':
            return bool(re.fullmatch(r'[^@\s?]+@[^@\s?]+\.[^@\s?]+', parsed.path)
                        and not parsed.query and not parsed.fragment)
    except ValueError:
        pass
    return False


def link_values(match):
    label = re.sub(r'\\([\\\[\]])', r'\1', match.group(1))
    return label, match.group(2)


def plain_body(body):
    def replace(match):
        label, url = link_values(match)
        if not safe_link_url(url):
            return match.group()
        return label if label in {url, url.removeprefix('mailto:')} else f'{label} ({url})'
    normalized = str(body).replace('\r\n', '\n').replace('\r', '\n')
    lines = []
    for line in normalized.split('\n'):
        layout = LAYOUT_PATTERN.match(line)
        if layout:
            line = line[layout.end():]
        line = WORD_LAYOUT_PATTERN.sub('', line, count=1) if line.startswith('[!word:') else line
        line = FONT_PATTERN.sub(r'\5', line).replace('[!br]', '\n')
        lines.append(BOLD_PATTERN.sub(r'\1', LINK_PATTERN.sub(replace, line)))
        if layout and int(layout[1]) >= 100:
            lines.append('')
    return '\n'.join(lines)
