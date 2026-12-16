"""Three-field form. Attribution comes from the server, never an editable input."""
from urllib.parse import quote
import uuid

import streamlit as st

from prism import feedback

PROJECT_WEBSITE_URL = feedback.DEFAULT_PROJECT_WEBSITE


def support_contact(store):
    """The address is shown as well, for anyone without a mail app to open."""
    from prism.access import is_admin
    address = feedback.support_email(store)
    if not address and not is_admin():
        return
    with st.container(border=True, key='it_support', gap='xsmall'):
        st.markdown('**Contact IT support**')
        if address:
            with st.container(horizontal=True, vertical_alignment='center', gap='small'):
                st.link_button('Email IT support', 'mailto:' + quote(address, safe='@'), icon=':material/mail:',
                               help='Opens a new email in your mail app.')
                st.code(address, language=None, width='content')
        else:
            st.caption('No IT support email is set, so members do not see this section.')
            st.button('Add IT support email', icon=':material/settings:', key='prism:add_it_support', on_click=_open_support_settings)


def _open_support_settings():
    from sourcing.ui import set_destination
    st.session_state['prism:settings_section'] = 'IT support'
    set_destination('Settings')


def support_settings(store):
    """The administrator's settings for the contact and links on the Feedback page."""
    from prism.settings_form import Draft
    st.title('IT support')
    draft = Draft('prism:settings:support', {'email': feedback.support_email(store),
                                             'website': str(store.pref(feedback.PROJECT_WEBSITE_KEY, '') or '')})
    email_token, website_token = (store.pref_snapshot(key)[1] for key in (feedback.SUPPORT_EMAIL_KEY, feedback.PROJECT_WEBSITE_KEY))
    with st.container(border=True, gap='small', width=640):
        st.markdown('**IT support contact**')
        st.caption('The IT support email appears on the Send feedback page for everyone who uses PRISM. Leave it blank to hide it.')
        draft.field(st, 'text_input', 'IT support email address', 'email', placeholder='support@example.org')
    with st.container(border=True, gap='small', width=640):
        st.markdown('**Project website**')
        st.caption('The project website link appears on the Send feedback page. The User guide buttons open the guide at '
                   + feedback.USER_GUIDE_PATH.split('#')[0] + ' on this website. Leave it blank to use the default.')
        draft.field(st, 'text_input', 'Project website link', 'website', placeholder=feedback.DEFAULT_PROJECT_WEBSITE)
        current_url = feedback.project_website(store)
        st.link_button('Open current website', current_url, type='tertiary', icon=':material/open_in_new:', help=current_url)

    def save(values):
        # Check both first, so that one invalid value does not leave the page half saved.
        values = {'email': feedback.support_address(values['email']), 'website': feedback.website_link(values['website'])}
        if values['email'] != draft.saved['email']:
            feedback.save_support_email(store, values['email'], expected=email_token)
        if values['website'] != draft.saved['website']:
            feedback.save_project_website(store, values['website'], expected=website_token)
        return values

    draft.finish('IT support', save, typed=True, effect='Shown on the Send feedback page to everyone who uses PRISM.')

    st.subheader('Project website', anchor=False)
    st.caption('The project website link appears on the Send feedback page. The User guide buttons open the guide at '
               + feedback.USER_GUIDE_PATH.split('#')[0] + ' on this website. Leave it blank to use the default.')
    website_baseline = st.session_state.setdefault('project_website_baseline',
                                                   store.pref_snapshot(feedback.PROJECT_WEBSITE_KEY)[1])
    saved = str(store.pref(feedback.PROJECT_WEBSITE_KEY, '') or '')
    with st.form('prism:project_website_settings', width=560):
        url = st.text_input('Project website link', value=saved, key='prism:project_website_input',
                            placeholder=feedback.DEFAULT_PROJECT_WEBSITE)
        if st.form_submit_button('Save website link', type='primary'):
            try:
                result = feedback.save_project_website(store, url, expected=website_baseline)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state.pop('project_website_baseline', None)
                st.success('Project website saved: ' + result if url.strip() else 'Project website reset to the default.')
    current_url = feedback.project_website(store)
    st.link_button('Open current website', current_url, type='tertiary', icon=':material/open_in_new:',
                   help=current_url)


def render(engine, store=None):
    feedback_form(engine)
    if store is not None:
        support_contact(store)
    website = feedback.project_website(store) if store is not None else PROJECT_WEBSITE_URL
    st.link_button('Visit the project website', website, type='tertiary', icon=':material/open_in_new:',
                   help='Opens in a new tab.')


def feedback_form(engine):
    st.title('Send feedback')
    st.caption('Your signed-in Google account is recorded with your feedback for follow-up.')
    if receipt := st.session_state.get('prism:feedback_receipt'):
        st.success('Thank you. Your feedback has been submitted.')
        st.caption('Reference: ' + receipt)
        if st.button('Submit another item', key='prism:feedback_another'):
            st.session_state.pop('prism:feedback_receipt', None)
            st.session_state['prism:feedback_request'] = str(uuid.uuid4())
            st.rerun()
        return
    request_id = st.session_state.setdefault('prism:feedback_request', str(uuid.uuid4()))
    with st.form('prism:feedback:' + request_id, enter_to_submit=False):
        report_type = st.selectbox('Type of report', feedback.TYPES, index=None, placeholder='Choose a report type',
            key='prism:feedback_type:' + request_id)
        description = st.text_area('Description', height=180, max_chars=10000, key='prism:feedback_description:' + request_id,
            placeholder='Describe the issue or your suggestion. For a bug, explain what you did and what happened.')
        screenshot = st.file_uploader('Screenshot (optional)', type=['png','jpg','jpeg','webp'], max_upload_size=5,
            key='prism:feedback_image:' + request_id,
            help='Upload one PNG, JPG or WEBP image, up to 5 MB. Omit API keys and unnecessary personal information.')
        submitted = st.form_submit_button('Submit feedback', type='primary')
    if screenshot is not None:
        try:
            feedback.image_type(screenshot.getvalue())
            st.image(screenshot.getvalue(), width=600, alt='Feedback screenshot preview')
        except ValueError as error:
            st.error(str(error))
            return
    if submitted:
        context = st.session_state.get('prism:feedback_context', {})
        try:
            result = feedback.submit(engine, report_type, description,
                screenshot=screenshot.getvalue() if screenshot else b'',
                workspace=context.get('workspace',''), page=context.get('page','Home'), request_id=request_id)
        except ValueError as error:
            st.error(str(error))
        except Exception:
            st.error('Your feedback could not be saved. Your entries are retained. Please try again.')
        else:
            st.session_state['prism:feedback_receipt'] = result
            st.rerun()


def review(engine):
    from prism.access import require_admin
    from prism.activity_controls import PAGE_SIZE, table_footer
    from prism.downloads import prepare_download
    from prism.table_controls import clear_filters_button
    from sourcing.config import WORKSPACES
    from sourcing.table import readonly_table

    require_admin()
    st.title('Feedback records')
    st.caption('Feedback submitted across this PRISM instance.')
    key = 'prism:feedback_records'
    query_key, type_key, workspace_key = (key + ':filter:' + field for field in ('query', 'type', 'workspace'))
    with st.container(key='activity_filter_bar', horizontal=True, vertical_alignment='bottom', gap='small'):
        query = st.text_input('Keyword search', type='search', key=query_key, placeholder='User, description, page, or reference')
        with st.popover('Filters', icon=':material/filter_list:', key=key + ':filter_menu'):
            report_type = st.selectbox('Type of report', [None, *feedback.TYPES], key=type_key,
                                       format_func=lambda value: value or 'All report types')
            workspace_labels = {None: 'All workspaces', '': 'Outside a workspace', **WORKSPACES}
            workspace = st.selectbox('Workspace', list(workspace_labels), key=workspace_key,
                                     format_func=workspace_labels.__getitem__)
        clear_filters_button(key=key, reset={query_key: '', type_key: None, workspace_key: None})
    filters = dict(query=query, report_type=report_type, workspace=workspace)
    if st.session_state.get(key + ':filters') != filters:
        st.session_state.update({key + ':filters': filters, key + ':offset': 0})
    offset = st.session_state.get(key + ':offset', 0)
    rows, total = feedback.list_reports(engine, limit=PAGE_SIZE, offset=offset, include_total=True, **filters)
    if offset and offset >= total:
        st.session_state[key + ':offset'] = 0
        st.rerun()
    if rows:
        readonly_table([{**row, 'workspace': workspace_labels.get(row['workspace'], row['workspace'])} for row in rows],
            {'Time': 'created_at', 'User': 'actor', 'Type': 'report_type', 'Workspace': 'workspace',
             'Page': 'page', 'Description': 'description', 'Reference': 'id'}, key=key, label='Feedback records')
    else:
        st.info('No feedback reports match these filters.' if query.strip() or report_type or workspace is not None
                else 'No feedback has been submitted.')

    def download():
        prepare_download('Download feedback records CSV', lambda: feedback.export_reports_csv(engine, **filters),
            file_name='prism-feedback.csv', mime='text/csv', key='prism:download_feedback',
            help='Download all retained feedback that matches these filters. Select a report to download its screenshot.')

    table_footer(key=key, offset=offset, shown=len(rows), total=total, download=download,
                 noun='report' if total == 1 else 'reports')
    if not rows:
        return
    selected = st.selectbox('View feedback', rows, width=380, key=key + ':detail',
                            format_func=lambda r: r['created_at'][:16] + ' · ' + r['report_type'] + ' · ' + r['id'])
    st.text(selected['description'])
    if selected['screenshot']:
        try:
            image = feedback.screenshot_bytes(selected)
            st.image(image, width=800, alt='Submitted feedback screenshot')
            st.download_button('Download screenshot', image, file_name=feedback.screenshot_filename(selected),
                mime=selected['screenshot_type'], key='prism:download_feedback_image:' + selected['id'])
        except Exception:
            st.error('The attachment could not be loaded. Check private screenshot storage permissions.')
