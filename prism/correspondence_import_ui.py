"""Import preview, Copilot prompt and match review for Track replies."""
from collections import Counter
from hashlib import sha256
from html import escape
import re

import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from prism import correspondence_import as importer
from prism.full_screen import full_screen_table, reset


PROMPT = '''Find the full LKYGBPC invitation correspondence in the Outlook folder [folder name] and in Sent Items for the same mailbox. For each invitation thread, find the original sent invitation, all candidate replies and all organiser replies or follow-ups. Check Sent Items for the original invitation even when the folder contains only replies. Include sent invitations that have no replies. Use only messages you can access and do not reconstruct missing emails from quotes.

Export a downloadable Excel workbook. Use one row per actual email, in chronological order within each thread. Include emails filed in both places only once. Keep the header as the first row, with these exact column names.

Candidate name, Candidate email, Original invitation subject, Message date and time with time zone, Message type, Suggested outreach status, Brief evidence, Internet Message-ID, Outlook message link

Use these message types and outreach status rules.
- Sent invitation → Invited
- Candidate reply → Accepted for an explicit yes, Declined for an explicit no, or Needs follow-up for a question or conditional reply. Leave the status blank for an unclear reply.
- Sent follow-up → Use this for any later message from the organiser, including a response to the candidate. Leave the status blank.
- Automatic reply or Delivery failed → leave the status blank.

Use the invitation recipient’s email on every row in that thread, including sent mail. Repeat the exact original invitation subject on replies and follow-ups. Use each email’s own sent or received timestamp as text in ISO 8601 format with its UTC offset, for example 2026-11-24T16:30:00+08:00.

Put each email’s new message text in Brief evidence. Leave out repeated quoted history. If the text exceeds 4,000 characters, shorten it while retaining the invitation details or the candidate’s own wording for any decision. Include the actual Internet Message-ID and Outlook message link when available. Leave them blank when unavailable.'''

COPY_JS = '''export default function ({parentElement, data}) {
  const button = parentElement.querySelector('button');
  const status = parentElement.querySelector('[role="status"]');
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(data.prompt);
      status.textContent = 'Prompt copied.';
    } catch (_) {
      status.textContent = 'Select the prompt below and copy it manually.';
    }
  };
  return () => { button.onclick = null; };
}'''


def _prompt(key):
    display = re.sub(r'\[[^\]\n]+\]', lambda match: f'<strong class="placeholder">{match[0]}</strong>', escape(PROMPT))
    component = st.components.v2.component('prism_copy_correspondence_prompt',
        html='<button type="button">Copy Copilot prompt</button><p role="status" aria-live="polite"></p>'
             f'<pre aria-label="Copilot prompt">{display}</pre>',
        css='''button{font:inherit;padding:.5rem .85rem;color:var(--st-text-color);
          background:var(--st-background-color);border:1px solid var(--st-widget-border-color);
          border-radius:var(--st-button-radius);cursor:pointer}
          [role="status"]:empty{display:none}
          pre{white-space:pre-wrap;overflow:auto;max-height:15rem;padding:.85rem;margin-top:.65rem;
          background:var(--st-secondary-background-color);border-radius:var(--st-button-radius);font:inherit;font-size:.9rem}
          .placeholder{color:#d0444c;font-weight:700}
          @media(prefers-color-scheme:dark){.placeholder{color:#ff737b}}''', js=COPY_JS)
    component(data={'prompt': PROMPT}, key=key)


def render(engine, workspace, audience, request, on_complete):
    token = request['token']
    full_key = 'reply:import:' + token
    with st.expander('Copilot prompt', expanded=True):
        st.caption('Switch Copilot to **Think deeper** mode before pasting this prompt.')
        _prompt('reply:copilot_prompt:' + token)
    upload = st.file_uploader('Correspondence file', type=['csv', 'xlsx'], max_upload_size=importer.MAX_UPLOAD_MB,
                              key='reply:import:file:' + token)
    if upload is None:
        reset(full_key)
        request.pop('preview', None)
        return
    fingerprint = sha256(upload.getbuffer()).hexdigest()
    if fingerprint != request.get('file'):
        request.pop('preview', None)
    if st.button('Preview import', key='reply:import:preview:' + token):
        request.pop('preview', None)
        try:
            request['preview'] = importer.preview(engine, workspace, audience, importer.read_file(upload))
            request['file'] = fingerprint
        except ValueError as exc:
            st.error(str(exc))
        except SQLAlchemyError:
            st.error('PRISM could not prepare the preview. Try again.')
    planned = request.get('preview')
    if not planned:
        reset(full_key)
        return
    counts = Counter(item['state'] for item in planned)
    summary = (f"{counts['Ready']:,} ready · {counts['Needs attention']:,} to review · "
               f"{counts['Duplicate']:,} duplicates · {counts['Invalid']:,} invalid")
    with full_screen_table(full_key, summary) as height:
        st.dataframe([{'Row': item['record']['row'], 'Candidate': item['record']['name'], 'Candidate email': item['record']['email'],
            'Invitation subject': item['record']['subject'], 'Message date (UTC)': item['record']['date'],
            'Message type': item['record']['kind'].capitalize(), 'Suggested status': item['record']['status'],
            'Current status': item.get('invitation', {}).get('contact_status', ''), 'Preview': item['state'],
            'Evidence': item['record']['notes'], 'Details': item['reason']} for item in planned],
            hide_index=True, width='stretch', height=height)
    st.caption('Review the suggested statuses before importing. Rows with uncertain matches go to Needs attention.')
    if st.button('Import previewed rows', type='primary', key='reply:import:save:' + token,
                 disabled=not (counts['Ready'] or counts['Needs attention'])):
        try:
            result = importer.commit(engine, workspace, audience, planned)
        except ValueError as exc:
            st.error(str(exc))
        except SQLAlchemyError:
            st.error('PRISM could not save the file. Try again.')
        else:
            on_complete(result)
