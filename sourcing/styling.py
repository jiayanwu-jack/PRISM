"""Presentation shared by the two sourcing workspaces.

Theme tokens live in config.toml. These scoped rules reproduce the approved
mockup's application chrome and whole-card navigation using native widgets.
"""
from pathlib import Path

import streamlit as st
from prism.labels import tokens as label_tokens
from .theme_toggle import render as theme_toggle
from .button_tooltips import render as button_tooltips


def apply():
    # CCv2 supplies --st-* variables inside its shadow roots, while ordinary
    # st.html content needs the same tokens bridged from the active theme.
    dark = st.context.theme.type == 'dark'
    mode = 'dark' if dark else 'light'
    defaults = {'backgroundColor': '#101720' if dark else '#ffffff',
                'secondaryBackgroundColor': '#19232f' if dark else '#f5f7fa',
                'textColor': '#edf2f8' if dark else '#172b45',
                'primaryColor': '#3875d5' if dark else '#2459bb',
                'borderColor': '#334155' if dark else '#e1e7ef',
                'greenColor': '#83d9b5' if dark else '#197352',
                'orangeColor': '#e8bd7f' if dark else '#946018'}
    names = {'backgroundColor': 'background-color', 'secondaryBackgroundColor': 'secondary-background-color',
             'textColor': 'text-color', 'primaryColor': 'primary-color', 'borderColor': 'border-color', 'greenColor': 'green-color',
             'orangeColor': 'orange-color'}
    tokens = []
    tokens.extend([f'--sourcing-sidebar-muted:{"#adbacb" if dark else "#64748b"};',
                   f'--sourcing-sidebar-selected:{"#243959" if dark else "#eaf1fe"};',
                   f'--sourcing-sidebar-accent:{"#8eb6ff" if dark else "#2459bb"};'])
    for option, name in names.items():
        value = st.get_option(f'theme.{mode}.{option}') or st.get_option(f'theme.{option}') or defaults[option]
        tokens.append(f'--st-{name}:{value};')
    tokens.append(label_tokens(dark))
    st.html('<style>:root{' + ''.join(tokens) + '}</style>')
    st.html(Path(__file__).with_name('style.css'))
    theme_toggle()
    button_tooltips()
