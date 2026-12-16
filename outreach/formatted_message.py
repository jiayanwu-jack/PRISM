"""Safe HTML for editable outreach text and the original Word formatting."""
from html import escape
from itertools import groupby
import re

from .default_templates import DOCUMENT_INVITATIONS
from .message_links import (BOLD_PATTERN, FONT_PATTERN, LAYOUT_PATTERN, LINK_PATTERN, WORD_LAYOUT_PATTERN,
                            link_values, safe_link_url, plain_body)


def _link_text(label, url):
    return label if label.strip() in {url, url.removeprefix('mailto:')} else f'{label} ({url})'


_LINKS = {_link_text(link['text'], link['url']): link for template in DOCUMENT_INVITATIONS.values()
          for link in template.get('links', [])}
_PATTERN = re.compile('|'.join(re.escape(text) for text in sorted(_LINKS, key=len, reverse=True))
                      + r'|https?://[^\s<>()]+')
BODY_FONT_STYLE = "font-family:'Aptos Display',Arial,sans-serif;font-size:11pt"
_LIST_MARKER = re.compile(r'^(•|[a-z]\.|\d{1,3}\.) ')


def has_rich_formatting(body):
    return bool(BOLD_PATTERN.search(body) or LAYOUT_PATTERN.search(body) or LINK_PATTERN.search(body)
                or WORD_LAYOUT_PATTERN.search(body) or FONT_PATTERN.search(body) or '[!br]' in body
                or any(_LIST_MARKER.match(line) for line in body.splitlines()))


def _line(value):
    word = WORD_LAYOUT_PATTERN.match(value)
    layout = word or LAYOUT_PATTERN.match(value)
    if layout:
        value = value[layout.end():]
    marker = _LIST_MARKER.match(value)
    kind = 'p' if not marker else 'ul' if marker[1] == '•' else 'ol'
    text = value[marker.end():] if marker else value
    numbering = '1' if kind == 'ol' and marker[1][0].isdigit() else 'a'
    number = (int(marker[1][:-1]) if numbering == '1' else ord(marker[1][0]) - ord('a') + 1) if kind == 'ol' else 1
    if word:
        before, after, line, rule, left, first, align = word.groups()
        indent = int(left)
        height = f'{int(line) / 2.4:g}%' if rule == 'auto' else f'{int(line) / 20:g}pt'
        margin_left = indent / 20 if kind == 'p' else 0
        style = (f'margin:{int(before) / 20:g}pt 0 {int(after) / 20:g}pt {margin_left:g}pt;'
                 f'line-height:{height};text-indent:{int(first) / 20:g}pt;text-align:{align}')
        metadata = f' data-prism-word="{",".join(word.groups())}"'
        return (kind, indent, numbering), number, f'style="{style}"{metadata}', text
    after, line, indent = map(int, layout.groups() if layout else (0, 240, 0 if kind == 'p' else 720))
    metadata = f' data-prism-layout="{after},{line},{indent}"' if layout else ''
    style = f'style="margin:0 0 {after / 20:g}pt;line-height:{line / 2.4:g}%"'
    return (kind, indent, numbering), number, f'{style}{metadata}', text


def _escaped_text(text):
    return re.sub(r' {2,}', lambda match: ' ' + '&#160;' * (len(match[0])-1),
                  escape(text)).replace('\t', '&#160;' * 4)


def formatted_body(body):
    """Render only escaped text, safe links, and the supported formatting."""
    def plain_text(text):
        output, at = [], 0
        for match in _PATTERN.finditer(text):
            output.append(_escaped_text(text[at:match.start()]))
            value = match.group()
            link = _LINKS.get(value)
            if link:
                label, url, suffix = link['text'], link['url'], ''
            else:
                url = value.rstrip('.,;:!?')
                label, suffix = url, value[len(url):]
            output.append(f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">'
                          + escape(label) + '</a>' + escape(suffix))
            at = match.end()
        output.append(_escaped_text(text[at:]))
        return ''.join(output).replace('[!br]', '<br />')

    def paragraph(text):
        output, at = [], 0
        for match in LINK_PATTERN.finditer(text):
            output.append(plain_text(text[at:match.start()]))
            label, url = link_values(match)
            if safe_link_url(url):
                output.append(f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">'
                              + escape(label) + '</a>')
            else:
                output.append(escape(match.group()))
            at = match.end()
        output.append(plain_text(text[at:]))
        return ''.join(output)

    def formatted_text(text):
        def styled(match):
            family, size, flags, color, content = match.groups()
            styles = []
            if family:
                styles.append(f"font-family:'{family}'")
            if int(size):
                styles.append(f'font-size:{int(size) / 2:g}pt')
            if 'b' in flags:
                styles.append('font-weight:bold')
            if 'i' in flags:
                styles.append('font-style:italic')
            decoration = ' '.join(value for flag, value in (('u', 'underline'), ('s', 'line-through')) if flag in flags)
            if decoration:
                styles.append('text-decoration:' + decoration)
            if color:
                styles.append('color:#' + color)
            metadata = escape(','.join((family, size, flags, color)), quote=True)
            return f'<span style="{";".join(styles)}" data-prism-font="{metadata}">{paragraph(content)}</span>'

        output, start = [], 0
        for match in FONT_PATTERN.finditer(text):
            output.append(paragraph(text[start:match.start()]))
            output.append(styled(match))
            start = match.end()
        output.append(paragraph(text[start:]))
        return ''.join(output)

    output = []
    normalized = str(body).replace('\r\n', '\n').replace('\r', '\n')
    for (kind, indent, numbering), entries in groupby(map(_line, normalized.split('\n')), key=lambda row: row[0]):
        if kind == 'ol':
            entries = list(entries)
            output.append(f'<ol type="{numbering}" start="{entries[0][1]}" style="margin:0;padding-left:{indent / 20:g}pt">')
        elif kind == 'ul':
            output.append(f'<ul style="margin:0;padding-left:{indent / 20:g}pt">')
        tag = 'p' if kind == 'p' else 'li'
        for _, _, attributes, text in entries:
            spans = BOLD_PATTERN.split(text)
            html = ''.join(f'<strong>{formatted_text(span)}</strong>' if index % 2 else formatted_text(span)
                           for index, span in enumerate(spans))
            output.append(f'<{tag} {attributes}>{html or "<br />"}</{tag}>')
        if kind != 'p':
            output.append(f'</{kind}>')
    return ''.join(output)


COPY_MESSAGE_JS = """
export default function ({parentElement, data}) {
  const button = parentElement.querySelector('button');
  const status = parentElement.querySelector('[role="status"]');
  if (!button || !status) return;
  button.onclick = async () => {
    status.textContent = '';
    try {
      if (!navigator.clipboard?.write || typeof ClipboardItem === 'undefined') throw Error('Clipboard unavailable');
      await navigator.clipboard.write([new ClipboardItem({
        'text/html': new Blob([data.html], {type: 'text/html'}),
        'text/plain': new Blob([data.text], {type: 'text/plain'})
      })]);
      status.textContent = 'Formatted message copied. Paste it into the Outlook message body to retain the formatting and links.';
    } catch (_) {
      status.textContent = 'Copy unavailable. Select the formatted preview below and copy it, then paste into Outlook.';
    }
  };
  return () => { button.onclick = null; };
}
"""


def render_formatted_message(body, *, key):
    import streamlit as st
    html = f'<div style="{BODY_FONT_STYLE}">{formatted_body(body)}</div>'
    # Re-register the same stable definition, also supporting AppTest registries.
    component = st.components.v2.component('outreach_copy_formatted_message',
        html='<button type="button">Copy formatted message</button><p role="status" aria-live="polite"></p>',
        js=COPY_MESSAGE_JS)
    component(data={'html': html, 'text': plain_body(body)}, key=key, width='content')
    st.html(html)
