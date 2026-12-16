"""Import Word correspondence into PRISM's portable rich-text format."""

from io import BytesIO
from itertools import groupby
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
from zlib import error as DecompressionError

from .message_links import safe_link_url


WORD_TEMPLATE = Path(__file__).resolve().parents[1] / 'assets' / 'outreach-template.docx'
MAX_UPLOAD_MB = 5
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
FIELD_LINK = re.compile(r'\bHYPERLINK\s+(?:"([^"\r\n]+)"|([^\s\\]+))', re.IGNORECASE)
SUBJECT = re.compile(r'^Subject\s*:', re.IGNORECASE)
MAIL_HEADER = re.compile(r'^(?:From|To|Cc)\s*:', re.IGNORECASE)
LEGACY_RECIPIENT = re.compile(r'\[(?:Founder|IJP_Name|Past_IJP_Name|Startup_Founder)\]')


def _word_path(path):
    return '/'.join(W + part for part in path.split('/'))


def _value(node, path, default=''):
    child = node.find(_word_path(path)) if node is not None else None
    return child.get(W + 'val', default) if child is not None else default


def _xml(archive, name):
    try:
        data = archive.read(name)
    except KeyError:
        return ET.Element('missing')
    # Word parts are Unicode XML. Reject DTDs before parsing, including UTF-16 parts.
    if b'<!DOCTYPE' in data.replace(b'\x00', b'').upper():
        raise ValueError('The Word document contains unsupported XML.')
    return ET.fromstring(data)


def _number(value, default, minimum=0, maximum=9999):
    try:
        return max(minimum, min(maximum, int(value)))
    except (TypeError, ValueError):
        return default


def _properties(layers):
    values = {}
    for layer in layers:
        if layer is None:
            continue
        for child in layer:
            name = child.tag.removeprefix(W)
            attributes = {key.removeprefix(W): value for key, value in child.attrib.items() if key.startswith(W)}
            if name in {'spacing', 'ind'}:
                values.setdefault(name, {}).update(attributes)
            else:
                values[name] = attributes
    return values


def _layout(properties, list_indent=0):
    spacing = properties.get('spacing', {})
    indent = properties.get('ind', {})
    before = _number(spacing.get('before'), 0)
    after = _number(spacing.get('after'), 0)
    line = _number(spacing.get('line'), 240, minimum=1)
    rule = spacing.get('lineRule', 'auto')
    if rule not in {'auto', 'exact', 'atLeast'}:
        rule = 'auto'
    left = _number(indent.get('start', indent.get('left')), list_indent)
    first = -_number(indent.get('hanging'), 0) if 'hanging' in indent else _number(indent.get('firstLine'), 0)
    align = {'start': 'left', 'end': 'right', 'both': 'justify', 'distribute': 'justify',
             'right': 'right', 'center': 'center'}.get(properties.get('jc', {}).get('val'), 'left')
    return f'[!word:{before},{after},{line},{rule},{left},{first},{align}]'


def _font(layers, theme):
    properties = _properties(layers)
    fonts = properties.get('rFonts', {})
    family = fonts.get('ascii') or fonts.get('hAnsi')
    if not family:
        reference = fonts.get('asciiTheme') or fonts.get('hAnsiTheme') or ''
        family = theme.get(reference[:5], '')
    if not re.fullmatch(r'[\w .-]{1,64}', family or ''):
        family = 'Aptos Display'
    size = _number(properties.get('sz', {}).get('val'), 22, minimum=2, maximum=999)
    flags = ''.join(flag for name, flag in [('b', 'b'), ('i', 'i'), ('u', 'u'), ('strike', 's')]
                    if name in properties and properties[name].get('val') not in {'0', 'false', 'off', 'none'})
    color = properties.get('color', {}).get('val', '')
    if not re.fullmatch(r'[0-9a-fA-F]{6}', color):
        color = ''
    return f'{family},{size},{flags},{color}'


def _link(text, url):
    if not text.strip() or not url:
        return text
    label = re.sub(r'([\\\[\]])', r'\\\1', text)
    return f'[{label}](<{url.replace("{", "%7B").replace("}", "%7D")}>)'


def _field_link(instruction):
    match = FIELD_LINK.search(instruction)
    address = (match[1] or match[2]) if match else ''
    return address if safe_link_url(address) else ''


def _runs(paragraph, links):
    """Read visible runs, including both forms of Word hyperlinks."""
    field_code = None
    field_url = ''
    for child in paragraph:
        if child.tag in {W + 'hyperlink', W + 'fldSimple'}:
            url = links.get(child.get(R + 'id'), '') if child.tag == W + 'hyperlink' else _field_link(child.get(W + 'instr', ''))
            for run in child.findall(W + 'r'):
                yield run, url
        if child.tag != W + 'r':
            continue
        field = child.find(W + 'fldChar')
        if field is not None:
            kind = field.get(W + 'fldCharType')
            if kind == 'begin':
                field_code, field_url = '', ''
            elif kind == 'separate' and field_code is not None:
                field_code, field_url = None, _field_link(field_code)
            elif kind == 'end':
                field_code, field_url = None, ''
        elif field_code is not None:
            field_code += child.findtext(W + 'instrText', '')
        else:
            yield child, field_url


def _run_text(run, break_text):
    breaks = {W + 'br': break_text, W + 'cr': break_text, W + 'tab': '\t', W + 'noBreakHyphen': '‑'}
    return ''.join((part.text or '') if part.tag == W + 't' else breaks.get(part.tag, '') for part in run)


class _WordTemplate:
    def __init__(self, archive):
        styles = _xml(archive, 'word/styles.xml')
        self.styles = {style.get(W + 'styleId'): style for style in styles.findall(W + 'style')}
        self.default_style = next((key for key, style in self.styles.items()
                                   if style.get(W + 'type') == 'paragraph' and style.get(W + 'default') == '1'), 'Normal')
        self.default_paragraph = styles.find(_word_path('docDefaults/pPrDefault/pPr'))
        self.default_run = styles.find(_word_path('docDefaults/rPrDefault/rPr'))
        theme = _xml(archive, 'word/theme/theme1.xml')
        self.theme = {}
        for key in ('major', 'minor'):
            font = theme.find(f'.//{A}{key}Font/{A}latin')
            if font is not None:
                self.theme[key] = font.get('typeface', '')
        relationships = _xml(archive, 'word/_rels/document.xml.rels')
        self.links = {rel.get('Id'): rel.get('Target') for rel in relationships
                      if rel.get('Type', '').endswith('/hyperlink') and rel.get('TargetMode') == 'External'
                      and safe_link_url(rel.get('Target', ''))}
        numbers = _xml(archive, 'word/numbering.xml')
        self.numbering = {node.get(W + 'numId'): node for node in numbers.findall(W + 'num')}
        self.abstract = {node.get(W + 'abstractNumId'): node for node in numbers.findall(W + 'abstractNum')}
        self.counters = {}

    def _style_chain(self, style_id, property_name):
        chain, visited = [], set()
        while style_id in self.styles and style_id not in visited and len(visited) < 32:
            visited.add(style_id)
            style = self.styles[style_id]
            chain.append(style.find(W + property_name))
            style_id = _value(style, 'basedOn')
        return chain[::-1]

    def _list_marker(self, paragraphs):
        number, level = '', '0'
        for properties in paragraphs:
            number = _value(properties, 'numPr/numId', number)
            level = _value(properties, 'numPr/ilvl', level)
        numbering = self.numbering.get(number)
        abstract = self.abstract.get(_value(numbering, 'abstractNumId'))
        if abstract is None:
            return '', 0
        definition = next((node for node in abstract.findall(W + 'lvl') if node.get(W + 'ilvl') == level), None)
        override = next((node for node in numbering.findall(W + 'lvlOverride') if node.get(W + 'ilvl') == level), None)
        if override is not None and override.find(W + 'lvl') is not None:
            definition = override.find(W + 'lvl')
        style = _value(definition, 'numFmt')
        indent = definition.find(_word_path('pPr/ind')) if definition is not None else None
        left = _number(indent.get(W + 'left') if indent is not None else None, 360)
        if style == 'bullet':
            return '• ', left
        if style not in {'lowerLetter', 'decimal'}:
            return '', 0
        start = _number(_value(override, 'startOverride', _value(definition, 'start')), 1, minimum=1, maximum=999)
        key = number, level
        count = self.counters.get(key, start - 1) + 1
        self.counters[key] = count
        marker = chr(96 + count) if style == 'lowerLetter' and count <= 26 else str(min(count, 999))
        return f'{marker}. ', left

    def _paragraph(self, paragraph):
        direct = paragraph.find(W + 'pPr')
        style = _value(direct, 'pStyle', self.default_style)
        paragraphs = [self.default_paragraph, *self._style_chain(style, 'pPr'), direct]
        paragraph_font = [self.default_run, *self._style_chain(style, 'rPr')]
        marker, indent = self._list_marker(paragraphs)
        text_runs = []
        for run, url in _runs(paragraph, self.links):
            text = _run_text(run, '[!br]')
            if not text:
                continue
            direct_font = run.find(W + 'rPr')
            character_style = _value(direct_font, 'rStyle')
            font = _font([*paragraph_font, *self._style_chain(character_style, 'rPr'), direct_font], self.theme)
            text_runs.append(((font, url), text))
        chunks = []
        for (font, url), runs in groupby(text_runs, key=lambda item: item[0]):
            text = LEGACY_RECIPIENT.sub('{name}', ''.join(value for _, value in runs))
            content = '[!br]'.join(_link(part, url) for part in text.split('[!br]'))
            chunks.append(f'[!font:{font}]{content}[/!font]')
        return _layout(_properties(paragraphs), indent) + marker + ''.join(chunks)

    def invitation(self, document):
        paragraphs = document.findall(_word_path('body/p'))
        plain = [''.join(_run_text(run, ' ') for run, _ in _runs(paragraph, self.links)).strip() for paragraph in paragraphs]
        header = next((index for index, line in enumerate(plain) if line and not MAIL_HEADER.match(line)), None)
        if header is None or not SUBJECT.match(plain[header]):
            raise ValueError('Start the Word document with a Subject: line.')
        subject = plain[header].split(':', 1)[1].strip()
        start = header + 1
        if not subject and start < len(plain):
            start = next((index for index in range(start, len(plain)) if plain[index]), len(plain))
            subject = plain[start] if start < len(plain) else ''
            start += 1
        if not subject or not any(plain[start:]):
            raise ValueError('Enter a subject and a message in the Word document.')
        return subject, '\n'.join(self._paragraph(paragraph) for paragraph in paragraphs[start:])


def import_word_template(data):
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise ValueError(f'Choose a Word document under {MAX_UPLOAD_MB} MB.')
    try:
        with ZipFile(BytesIO(data)) as archive:
            parts = archive.infolist()
            if len(parts) > 512 or sum(part.file_size for part in parts) > 20 * 1024 * 1024:
                raise ValueError('The Word document is too large to import.')
            document = _xml(archive, 'word/document.xml')
            if document.tag != W + 'document':
                raise ValueError('Choose a valid Word .docx document.')
            return _WordTemplate(archive).invitation(document)
    except (BadZipFile, DecompressionError, ET.ParseError, OSError, RuntimeError, NotImplementedError) as exc:
        raise ValueError('PRISM could not read this Word document. Save it as .docx and try again.') from exc
