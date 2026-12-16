"""Colours for judge types and startup categories, shared by labels and the panel matrix.

Judge types are soft tints; Beta and Infinity are solid pills with a symbol, so the two never look alike. Green, orange
and red are left for status. The name is always written out, because the tints are close for colour-blind readers.
"""
from html import escape

import streamlit as st

# Background and text colour of each label, in light and dark mode.
COLOURS = {
    'Academic': (('#DCE9FF', '#1B4F9C'), ('#1B3A66', '#A9CBFF')),
    'VC': (('#ECE2FD', '#5B21B6'), ('#3B2A66', '#D3BFFF')),
    'Industry': (('#D3F1EC', '#0F5F59'), ('#14463F', '#8FE3D5')),
    'Government': (('#FBDDEB', '#9D174D'), ('#5A2140', '#FFB3D3')),
    'Additional': (('#E6EAF0', '#475569'), ('#323E4E', '#CBD5E1')),
    'Beta': (('#1E3A5F', '#FFFFFF'), ('#A9C4E8', '#101720')),
    'Infinity': (('#8A5A00', '#FFFFFF'), ('#F0C36A', '#101720')),
}
SYMBOLS = {'Beta': 'β', 'Infinity': '∞'}


def is_dark():
    return st.context.theme.type == 'dark'


def tint(name):
    """The background colour of a label in the current mode."""
    return COLOURS[name][is_dark()][0]


def tokens(dark):
    """CSS variables for style.css."""
    return ''.join(f'--prism-{name.lower()}-bg:{pair[dark][0]};--prism-{name.lower()}-fg:{pair[dark][1]};'
                   for name, pair in COLOURS.items()) + f'--prism-remove:{"#ffb4ab" if dark else "#991b1b"};'\
        + f'--prism-fit-good:{"#17402f" if dark else "#dcf3e6"};--prism-fit-weak:{"#4a3614" if dark else "#fdf0cf"};'\
        + f'--prism-fit-never:{"#2a3441" if dark else "#eceff3"};'


def label_html(*names):
    """Labels as HTML; a name without a colour, such as Entrepreneur, is outlined."""
    parts = []
    for name in names:
        kind = name.lower() if name in COLOURS else 'plain'
        symbol = f'<span aria-hidden="true">{SYMBOLS[name]}</span> ' if name in SYMBOLS else ''
        parts.append(f'<span class="prism-label prism-label-{kind}">{symbol}{escape(str(name))}</span>')
    return ' '.join(parts)


def labels(*names, width='content'):
    st.markdown(label_html(*names), unsafe_allow_html=True, width=width)
