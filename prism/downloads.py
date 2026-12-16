"""Serve downloads from the current Streamlit session."""
import base64
from io import BytesIO

import streamlit as st

XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def prepare_download(label, create, *, file_name, mime, key, help=None, disabled=False):
    """Generate expensive exports only on an authenticated script rerun.

    Keeping generation in the normal button flow, instead of a deferred
    background callable, preserves PRISM's current-account access checks.
    """
    if st.button('Prepare ' + label.removeprefix('Download ').lower(),
                 icon=':material/download:', key=key + ':prepare', help=help, disabled=disabled):
        with st.spinner('Preparing file…'):
            data = create()
        st.download_button(label, data, file_name=file_name, mime=mime, key=key,
                           on_click='ignore', help=help)


def table_xlsx(rows, headings, *, sheet_name):
    """Write the visible fields of the filtered grid to a single worksheet."""
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(sheet_name)
    sheet.freeze_panes = 'A2'
    header = []
    for index, (title, field) in enumerate(headings, 1):
        longest = max((len(str(row.get(field) or '')) for row in rows), default=0)
        sheet.column_dimensions[get_column_letter(index)].width = min(48, max(18, len(title) + 4, longest + 2))
        cell = WriteOnlyCell(sheet, value=title)
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='2459BB')
        header.append(cell)
    sheet.append(header)

    for row in rows:
        cells = []
        for _, field in headings:
            value = row.get(field)
            if value is not None and not isinstance(value, (int, float)):
                cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub('', str(value)))
                cell.data_type = 's'  # Candidate data is text even when it starts with '='.
            else:
                cell = WriteOnlyCell(sheet, value=value)
            cells.append(cell)
        sheet.append(cells)
    sheet.auto_filter.ref = f'A1:{get_column_letter(len(headings))}{len(rows) + 1}'
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def prepare_table_export(rows, headings, *, sheet_name, file_name, key):
    prepare_download('Download Excel export', lambda: table_xlsx(rows, headings, sheet_name=sheet_name),
                     file_name=file_name, mime=XLSX_MIME, key=key, disabled=not rows,
                     help='Export all rows matching the current filters using only the columns shown.')


DOWNLOAD_JS = """
export default function ({parentElement, data}) {
  const button = parentElement.querySelector('button');
  const status = parentElement.querySelector('[role="status"]');
  button.textContent = data.label;
  button.title = data.help;
  button.onclick = () => {
    let url = null;
    const anchor = document.createElement('a');
    try {
      const bytes = Uint8Array.from(atob(data.content_b64), char => char.charCodeAt(0));
      if (data.expected_prefix.some((byte, index) => bytes[index] !== byte)) throw Error('Invalid download');
      url = URL.createObjectURL(new Blob([bytes], {type: data.mime}));
      anchor.href = url;
      anchor.download = data.filename;
      parentElement.appendChild(anchor);
      anchor.click();
      status.textContent = data.success;
    } catch (_) {
      status.textContent = 'The download could not start. Check browser download permissions and try again.';
    } finally {
      anchor.remove();
      if (url) setTimeout(() => URL.revokeObjectURL(url), 60000);
    }
  };
  return () => { button.onclick = null; };
}
"""


def render_download(label, contents, *, filename, mime, key, help='', success='Download started.', expected_prefix=b''):
    component = st.components.v2.component('prism_session_download',
        html='<button type="button"></button><p role="status" aria-live="polite"></p>',
        css='''
        button { font: inherit; color: var(--st-text-color); background: var(--st-background-color);
          border: 1px solid var(--st-border-color); border-radius: var(--st-base-radius);
          padding: .5rem .85rem; cursor: pointer; }
        button:hover { border-color: var(--st-primary-color); color: var(--st-primary-color); }
        button:focus-visible { outline: 2px solid var(--st-primary-color); outline-offset: 3px; }
        p { font: inherit; font-size: .85rem; margin: .5rem 0; }
        p:empty { display: none; }
        ''', js=DOWNLOAD_JS)
    return component(data={'label': label, 'filename': filename, 'mime': mime, 'help': help, 'success': success,
                           'content_b64': base64.b64encode(contents).decode('ascii'),
                           'expected_prefix': list(expected_prefix)}, key=key, width='content')
