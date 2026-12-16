"""Personal response link settings and public response page."""
import uuid

import streamlit as st
from sqlalchemy.exc import SQLAlchemyError
from prism import responses as data

LINK_FIELDS = ('enabled', 'base_url', 'local_testing')


def sending_settings(store, engine, workspace, member):
    """The shared default sender and the response links in new invitations."""
    from outreach.state import SENDER_DEFAULT_KEY, default_sender, save_default_sender, sender_address
    from prism.settings_form import Draft

    config = data.settings(engine)
    draft = Draft('prism:settings:sending', {'sender': default_sender(store), **{key: config[key] for key in LINK_FIELDS}})
    sender_token, links_token = (store.pref_snapshot(key)[1] for key in (SENDER_DEFAULT_KEY, data.SETTINGS_KEY))
    with st.container(border=True, gap='small'):
        st.markdown('**Default sender**')
        st.caption('Used for Outlook desktop app send records in both workspaces. Choose the matching From account in Outlook. '
                   'Outlook Classic uses the account selected in Outlook instead.')
        draft.field(st.container(width=560), 'text_input', 'Default sender email address', 'sender')
    with st.container(border=True, gap='small'):
        with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
            st.markdown('**Personal response links**', width='content')
            st.link_button('Preview response page', '?preview-response=1', icon=':material/open_in_new:',
                           help='Open a sample invitation response page in a new tab.')
        draft.field(st, 'checkbox', 'Include a personal response link in new invitations', 'enabled')
        draft.field(st.container(width=560), 'text_input', 'Response-page address', 'base_url',
                    placeholder='https://your-prism-response-page.run.app',
                    help='The response page must use the same PRISM database and signing key. A general website home page cannot '
                         'receive these responses.')
        draft.field(st, 'checkbox', 'Local testing only', 'local_testing',
                    help='Allows a localhost address for testing. These links cannot be used by candidates on other computers.')
        if not config['enabled']:
            st.caption('Links are off until a response-page address is configured. Manual recording is available in Track replies.')
        elif config['local_testing']:
            st.info('Local testing links work on this computer only. Turn off local testing and use a published address before '
                    'inviting candidates.')

    def save(values):
        from prism.access import require_admin
        require_admin()
        # Check everything first, so that one invalid value does not leave the page half saved.
        values['sender'] = sender_address(values['sender'])
        if values['base_url']:
            values['base_url'] = data.validate_base_url(values['base_url'], local_testing=values['local_testing'])
        if values['enabled'] and not values['base_url']:
            raise ValueError('Enter the response-page address before enabling links.')
        if values['sender'] != draft.saved['sender']:
            save_default_sender(store, values['sender'], expected=sender_token)
            store.log(workspace, 'Default sender changed', values['sender'], member)
        if any(values[key] != draft.saved[key] for key in LINK_FIELDS):
            store.save_pref(data.SETTINGS_KEY, {key: values[key] for key in LINK_FIELDS}, expected=links_token)
            store.log('founders', 'Response-link settings changed', actor=member)
        return values

    draft.finish('Sender & response links', save, typed=True, effect='Applies to new invitations in both workspaces.')


def _page_heading():
    st.title('LKYGBPC 2027')
    st.subheader('Respond to your invitation')


def _response_form(view, *, saved=False, preview=False):
    st.text('Invitation for ' + view['name'])
    st.caption('Your response and message will be shared with the LKYGBPC organising team.')
    if saved:
        st.success('Thank you. Your response has been received. You may update it below.')
    with st.form('response:public_form:' + view['id']):
        decision = st.radio('Your response', data.PUBLIC_OUTCOMES, index=None,
            key='response:choice:' + view['id'], persist_state='session',
            format_func=lambda value: {'Interested': 'I am interested', 'Declined': 'I am unable to participate', 'Question received': 'I have a question'}[value])
        notes = st.text_area('Message (optional unless asking a question)', max_chars=4000,
            key='response:message:' + view['id'], persist_state='session')
        submit = st.form_submit_button('Submit response', type='primary', width='stretch', disabled=preview)
    return decision, notes, submit


def render_preview():
    _page_heading()
    st.info('Sample invitation. Submission is disabled in this preview.')
    _response_form({'id': 'preview', 'name': 'Sample candidate'}, preview=True)


def render_public(engine, token):
    _page_heading()
    from prism.testing import is_test_instance
    if is_test_instance():
        st.caption('Test invitation · Your response is saved in PRISM Test only.')
    try:
        view = data.public_invitation(engine, token)
    except ValueError:
        st.info('This response link is invalid, expired or no longer available. Please contact the organising team.')
        return
    except Exception:
        st.error('The response page is temporarily unavailable. Please try again later.')
        return
    state_key = 'response:public:' + view['id']
    state = st.session_state.setdefault(state_key, {'revision': view['revision'], 'request_id': str(uuid.uuid4())})
    decision, notes, submit = _response_form(view, saved=state.get('saved', False))
    if submit:
        try:
            if decision is None:
                raise ValueError('Choose your response before submitting.')
            revision = data.record(engine, view['id'], reply_status='Replied', outcome=decision, notes=notes,
                follow_up=decision == 'Question received', request_id=state['request_id'],
                expected_revision=state['revision'], public_token=token)
        except ValueError as exc:
            st.error(str(exc))
            if 'newer response' in str(exc):
                state['stale'] = True
        except SQLAlchemyError:
            st.error('Your response could not be saved. Please try again.')
        else:
            state.update(revision=revision, request_id=str(uuid.uuid4()), saved=True)
            st.rerun()
    if state.get('stale') and st.button('Refresh response form'):
        st.session_state.pop(state_key, None)
        st.rerun()
