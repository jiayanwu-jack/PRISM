"""Deliver the Windows helper from the current browser session."""
from prism.downloads import render_download

from .desktop_helper import HELPER_FILENAME, HELPER_PATH


def render_helper_download(*, key):
    if not HELPER_PATH.is_file():
        import streamlit as st

        st.caption('Build the Windows Outlook helper from source to enable the installer download.')
        return
    return render_download('Download Windows helper', HELPER_PATH.read_bytes(),
        filename=HELPER_FILENAME, mime='application/octet-stream', key=key,
        success=f'Download started. Run {HELPER_FILENAME} to install.', expected_prefix=b'MZ')
