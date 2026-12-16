"""Selection-aware rich editor for outreach templates."""
from .formatted_message import BODY_FONT_STYLE, formatted_body


EDITOR_HTML = '''
<div class="template-editor">
  <span id="message-label">Message</span>
  <div class="toolbar" role="group" aria-label="Message formatting">
    <select data-command="fontName" aria-label="Font family">
      <option value="" selected disabled>Font</option>
      <option>Aptos Display</option><option>Aptos</option><option>Arial</option><option>Calibri</option>
      <option>Cambria</option><option>Georgia</option><option>Tahoma</option><option>Times New Roman</option><option>Verdana</option>
    </select>
    <select data-command="fontSize" aria-label="Font size">
      <option value="" selected disabled>Size</option>
      <option>8</option><option>9</option><option>10</option><option>11</option><option>12</option><option>14</option>
      <option>16</option><option>18</option><option>20</option><option>24</option><option>28</option><option>36</option><option>48</option>
    </select>
    <button type="button" data-command="bold" aria-label="Bold" title="Bold"><strong>B</strong></button>
    <button type="button" data-command="italic" aria-label="Italic" title="Italic"><em>I</em></button>
    <button type="button" data-command="underline" aria-label="Underline" title="Underline"><u>U</u></button>
    <button type="button" data-command="insertUnorderedList" aria-label="Bulleted list" title="Bulleted list">• List</button>
    <button type="button" data-command="insertOrderedList" aria-label="Numbered list" title="Numbered list">1. List</button>
    <button type="button" data-action="link" title="Select words or place the cursor, then insert a link (Ctrl+K).">Insert link</button>
  </div>
  <div class="link-panel" role="group" aria-label="Insert link" hidden>
    <label>Text to display<input data-field="label" type="text" autocomplete="off"></label>
    <label>Address<input data-field="url" type="text" placeholder="https://example.com" autocomplete="off"></label>
    <p role="alert" class="error" hidden></p>
    <div class="actions">
      <button type="button" data-action="apply">Insert</button>
      <button type="button" data-action="remove" hidden>Remove link</button>
      <button type="button" data-action="cancel">Cancel</button>
    </div>
  </div>
  <div class="message" contenteditable="true" role="textbox" aria-labelledby="message-label" aria-multiline="true" spellcheck="true"></div>
</div>
'''

EDITOR_CSS = '''
.template-editor {font:inherit; color:var(--st-text-color);}
.toolbar,.actions {display:flex; align-items:center; gap:.6rem; flex-wrap:wrap;}
.toolbar {gap:.35rem; margin:.35rem 0 .5rem;}
button,select,input,.message {font:inherit; color:inherit; border:1px solid var(--st-border-color); border-radius:var(--st-base-radius);}
button,select {min-height:2.125rem; padding:.3rem .55rem; background:var(--st-background-color); cursor:pointer;}
button[aria-pressed="true"] {border-color:var(--st-primary-color); color:var(--st-primary-color);}
button:focus-visible,select:focus-visible,input:focus-visible,.message:focus-visible {outline:2px solid var(--st-primary-color); outline-offset:2px;}
.message {min-height:340px; padding:.75rem; background:var(--st-secondary-background-color); line-height:1; overflow-wrap:anywhere;}
.message p {margin:0 0 .8rem;} .message p:last-child {margin-bottom:0;}
a {color:var(--st-link-color,var(--st-primary-color)); text-decoration:underline; cursor:text;}
.link-panel {padding:.8rem; margin-bottom:.6rem; border:1px solid var(--st-border-color); border-radius:var(--st-base-radius);}
.link-panel[hidden], [hidden] {display:none;}
label {display:block; margin-bottom:.65rem;}
input {display:block; box-sizing:border-box; width:100%; padding:.45rem; margin-top:.2rem; background:var(--st-background-color);}
.error {color:var(--st-red-color,#c0392b); margin:.4rem 0;}
'''

EDITOR_JS = r'''
export default function ({parentElement, data, setStateValue}) {
  const root = parentElement.querySelector('.template-editor');
  const editor = root.querySelector('.message');
  const panel = root.querySelector('.link-panel');
  const display = panel.querySelector('[data-field="label"]');
  const address = panel.querySelector('[data-field="url"]');
  const error = panel.querySelector('[role="alert"]');
  const insert = panel.querySelector('[data-action="apply"]');
  const remove = panel.querySelector('[data-action="remove"]');
  const toolbar = root.querySelector('[data-action="link"]');
  const formatControls = [...root.querySelectorAll('[data-command]')];
  const cancel = panel.querySelector('[data-action="cancel"]');
  // The editor key changes when a different document is loaded. While this
  // editor is mounted, its DOM owns the caret and any edits newer than Python.
  if (root._body === undefined) {
    editor.innerHTML = data.html;
    root._body = root._original = data.body;
    root._opened = undefined;
    root._range = null;
    root._anchor = null;
    panel.hidden = true;
  }

  function selection() {
    return editor.getRootNode().getSelection?.() || document.getSelection();
  }
  function capture() {
    const selected = selection();
    if (selected?.rangeCount) {
      const range = selected.getRangeAt(0);
      if (editor.contains(range.commonAncestorContainer)) root._range = range.cloneRange();
    }
  }
  function currentRange() {
    if (root._range && editor.contains(root._range.commonAncestorContainer)) return root._range;
    const range = document.createRange();
    range.selectNodeContents(editor); range.collapse(false);
    return range;
  }
  function focusRange(range) {
    editor.focus();
    const selected = selection();
    selected.removeAllRanges(); selected.addRange(range);
    root._range = range.cloneRange();
  }
  function normalizeUrl(value) {
    let raw = value.trim();
    if (/[\s<>\u0000-\u001f\u007f]/.test(raw)) throw Error('Enter a valid website or email address.');
    if (/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(raw)) raw = 'mailto:' + raw;
    else if (!/^[a-z][a-z0-9+.-]*:/i.test(raw)) raw = 'https://' + raw;
    const url = new URL(raw);
    if (['http:','https:'].includes(url.protocol) && url.hostname && !url.username && !url.password) {
      return url.href.replaceAll('{','%7B').replaceAll('}','%7D');
    }
    if (url.protocol === 'mailto:' && /^[^@\s?]+@[^@\s?]+\.[^@\s?]+$/.test(url.pathname) && !url.search && !url.hash) return url.href;
    throw Error('Use an http, https or email address.');
  }
  function linkText(label, url) {
    return '[' + label.replace(/([\\[\]])/g,'\\$1').replace(/\r?\n/g,' ') + '](<' + url + '>)';
  }
  function layout(node) {
    const word = node.getAttribute('data-prism-word') || '';
    if (/^\d{1,4},\d{1,4},\d{1,4},(auto|exact|atLeast),\d{1,4},-?\d{1,4},(left|center|right|justify)$/.test(word)) {
      return '[!word:' + word + ']';
    }
    const value = node.getAttribute('data-prism-layout') || '';
    return /^[0-9]{1,4},[0-9]{1,4},[0-9]{1,4}$/.test(value) ? '[!layout:' + value + ']' : '';
  }
  const blockTags = new Set(['P', 'DIV', 'UL', 'OL']);
  function fontSettings(node, inherited) {
    const font = {...inherited};
    const {style, tagName} = node;
    const family = (style.fontFamily || node.getAttribute('face') || '').split(',')[0].trim().replace(/^['"]|['"]$/g, '');
    if (/^[\p{L}\p{N}_ .-]{1,64}$/u.test(family)) font.family = family;
    const size = /^([\d.]+)(pt|px)$/.exec(style.fontSize);
    if (size) font.size = Math.max(2, Math.min(999, Math.round(Number(size[1]) * (size[2] === 'pt' ? 2 : 1.5))));
    if (['STRONG', 'B'].includes(tagName)) font.bold = true;
    if (['EM', 'I'].includes(tagName)) font.italic = true;
    if (tagName === 'U') font.underline = true;
    if (['S', 'STRIKE'].includes(tagName)) font.strike = true;
    if (style.fontWeight) font.bold = /^(bold|bolder|[6-9]00)$/.test(style.fontWeight);
    if (style.fontStyle) font.italic = /^(italic|oblique)/.test(style.fontStyle);
    const decoration = style.textDecorationLine;
    if (decoration) {
      font.underline = decoration.includes('underline');
      font.strike = decoration.includes('line-through');
    }
    const color = /^rgb\((\d+),\s*(\d+),\s*(\d+)\)$/.exec(style.color);
    if (color) font.color = color.slice(1).map(value => Number(value).toString(16).padStart(2, '0')).join('');
    return font;
  }
  function content(nodes, inherited = {}) {
    if (nodes.length === 1 && nodes[0].nodeName === 'BR') return '';
    const runs = [];
    function visit(node, font, url) {
      if (node.nodeType === Node.TEXT_NODE) {
        const text = node.textContent.replace(/\u00a0/g, ' ').replace(/\r\n?|\n/g, '[!br]');
        if (!text) return;
        const flags = (font.bold ? 'b' : '') + (font.italic ? 'i' : '') + (font.underline ? 'u' : '') + (font.strike ? 's' : '');
        const metadata = [font.family || '', font.size || 0, flags, font.color || ''].join(',');
        const last = runs.at(-1);
        if (last?.metadata === metadata && last.url === url) last.text += text;
        else runs.push({text, url, metadata});
        return;
      }
      if (node.nodeType !== Node.ELEMENT_NODE || ['SCRIPT','STYLE','IFRAME'].includes(node.tagName)) return;
      if (node.tagName === 'BR') {
        runs.push({text: '[!br]'});
        return;
      }
      if (blockTags.has(node.tagName)) {
        runs.push({text: serialize(node)});
        return;
      }
      if (node.tagName === 'A') {
        try { url = normalizeUrl(node.getAttribute('href') || ''); }
        catch (_) { url = ''; }
      }
      const next = fontSettings(node, font);
      for (const child of node.childNodes) visit(child, next, url);
    }
    for (const node of nodes) visit(node, inherited, '');
    return runs.map(({text, url, metadata}) => {
      if (url) text = text.split('[!br]').map(part => part ? linkText(part, url) : '').join('[!br]');
      if (!metadata || metadata === ',0,,') return text;
      if (metadata === ',0,b,') return text.replace(/\S(?:.*\S)?/g, value => '**' + value + '**');
      return `[!font:${metadata}]${text}[/!font]`;
    }).join('');
  }
  function serialize(node, listLayout = '') {
    if (node.tagName === 'UL' || node.tagName === 'OL') {
      const start = Number(node.getAttribute('start')) || 1;
      const alphabetic = node.getAttribute('type') === 'a';
      return [...node.children].filter(child => child.tagName === 'LI').map((item, index) => {
        const number = start + index;
        const marker = node.tagName === 'UL' ? '• ' : (alphabetic ? String.fromCharCode(96 + number) : number) + '. ';
        const indent = layout(item) || listLayout.replace(/,(auto|exact|atLeast),0,/, ',$1,720,');
        return indent + marker + content(item.childNodes, fontSettings(item, {})) + '\n';
      }).join('');
    }
    if (node.tagName === 'P' || node.tagName === 'DIV') {
      // Chromium can nest the list created by a toolbar action inside its original paragraph.
      if (node.childNodes.length === 1 && ['UL','OL'].includes(node.firstChild.tagName)) {
        return serialize(node.firstChild, layout(node));
      }
      return layout(node) + content(node.childNodes, fontSettings(node, {})) + '\n';
    }
    return content([node]);
  }
  function read() { return content(editor.childNodes).replace(/\n$/, ''); }
  // Reading the editor can write the same formatting differently. That alone is not an edit.
  if (root._opened === undefined) root._opened = read();
  function publish() {
    const current = read(), body = current === root._opened ? root._original : current;
    if (body === root._body) return;
    root._body = body;
    setStateValue('body',body);
  }
  function normalizeFontSize() {
    if (!root._newFontSize) return;
    for (const element of editor.querySelectorAll('span[style], font[size]')) {
      if (['xxx-large', '-webkit-xxx-large'].includes(element.style.fontSize) || element.getAttribute('size') === '7') {
        element.style.fontSize = root._newFontSize + 'pt';
        element.removeAttribute('size');
      }
    }
  }
  function refreshFormatControls() {
    for (const control of formatControls) {
      if (control.tagName === 'BUTTON') {
        control.setAttribute('aria-pressed', String(document.queryCommandState(control.dataset.command)));
      }
    }
  }
  function format(command, value = null) {
    focusRange(currentRange());
    document.execCommand('styleWithCSS', false, true);
    if (command === 'fontSize') {
      root._newFontSize = value;
      value = '7';
    }
    document.execCommand(command, false, value);
    normalizeFontSize();
    capture();
    refreshFormatControls();
    publish();
  }
  for (const control of formatControls) {
    if (control.tagName === 'BUTTON') {
      control.onmousedown = event => { capture(); event.preventDefault(); };
      control.onclick = () => format(control.dataset.command);
    } else {
      control.onpointerdown = capture;
      control.onchange = () => {
        if (control.value) format(control.dataset.command, control.value);
        control.value = '';
      };
    }
  }
  function dismiss() {
    panel.hidden = true; error.hidden = true;
    focusRange(currentRange()); root._anchor = null;
  }
  function openLink() {
    capture();
    const range = currentRange();
    const start = range.startContainer.nodeType === Node.ELEMENT_NODE ? range.startContainer : range.startContainer.parentElement;
    const anchor = start.closest?.('a');
    root._anchor = anchor && editor.contains(anchor) ? anchor : null;
    if (root._anchor) {
      range.selectNode(root._anchor); root._range = range.cloneRange();
      display.value = root._anchor.textContent;
      address.value = root._anchor.getAttribute('href');
    } else { display.value = range.toString(); address.value = ''; }
    insert.textContent = root._anchor ? 'Update link' : 'Insert';
    remove.hidden = !root._anchor;
    error.hidden = true; panel.hidden = false;
    (display.value ? address : display).focus();
  }
  toolbar.onmousedown = event => { capture(); event.preventDefault(); };
  toolbar.onclick = openLink;
  editor.onmouseup = () => { capture(); refreshFormatControls(); };
  editor.onkeyup = () => { capture(); refreshFormatControls(); };
  editor.oninput = () => { normalizeFontSize(); capture(); refreshFormatControls(); publish(); };
  editor.onblur = () => { if (panel.hidden) capture(); publish(); };
  editor.onclick = event => {
    if (event.target.closest('a')) event.preventDefault();
    capture();
  };
  editor.onkeydown = event => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') { event.preventDefault(); openLink(); }
  };
  // Paste as text so images, scripts and arbitrary HTML cannot enter the editor.
  editor.onpaste = event => {
    event.preventDefault(); capture();
    const range = currentRange(); range.deleteContents();
    const text = document.createTextNode(event.clipboardData.getData('text/plain'));
    range.insertNode(text); range.setStartAfter(text); range.collapse(true);
    focusRange(range); publish();
  };
  insert.onclick = () => {
    try {
      const label = display.value.trim().replace(/\r?\n/g,' ');
      if (!label) throw Error('Enter the text to display.');
      const url = normalizeUrl(address.value);
      const range = currentRange();
      if (root._anchor && editor.contains(root._anchor)) range.selectNode(root._anchor);
      const link = document.createElement('a'); link.textContent = label; link.href = url;
      range.deleteContents(); range.insertNode(link); range.setStartAfter(link); range.collapse(true);
      root._range = range.cloneRange(); root._anchor = null;
      panel.hidden = true; error.hidden = true;
      focusRange(range); publish();
    } catch (problem) { error.textContent = problem.message || 'Enter a valid address.'; error.hidden = false; }
  };
  remove.onclick = () => {
    if (!root._anchor || !editor.contains(root._anchor)) return;
    const text = document.createTextNode(root._anchor.textContent);
    root._anchor.replaceWith(text);
    const range = document.createRange(); range.setStartAfter(text); range.collapse(true);
    root._range = range; root._anchor = null; dismiss(); publish();
  };
  cancel.onclick = dismiss;
  panel.onkeydown = event => {
    if (event.key === 'Escape') { event.preventDefault(); dismiss(); }
    if (event.key === 'Enter') { event.preventDefault(); insert.click(); }
  };
  return () => {
    for (const node of [toolbar,editor,insert,remove,cancel,panel,...formatControls]) {
      for (const name of ['onmousedown','onpointerdown','onclick','onmouseup','onkeyup','oninput','onblur','onkeydown','onpaste','onchange']) node[name] = null;
    }
  };
}
'''


def message_editor(initial, *, key):
    import streamlit as st
    state = st.session_state.get(key, {})
    body = state.get('body', initial)
    component = st.components.v2.component('outreach_template_message_editor',
        html=EDITOR_HTML, css=EDITOR_CSS + f'\n.message {{{BODY_FONT_STYLE}}}', js=EDITOR_JS)
    result = component(key=key, data={'body': body, 'html': formatted_body(body)},
        default={'body': initial}, on_body_change=lambda: None)
    return result.body if isinstance(result.body, str) else initial
