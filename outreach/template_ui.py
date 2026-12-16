"""Template management page shared by the audience workspaces."""

import streamlit as st

from prism import dialogs
from prism.access import is_admin
from prism.settings_form import Draft, leave, picked, remember

from .docx_templates import MAX_UPLOAD_MB, WORD_TEMPLATE, import_word_template
from .message_links import plain_body
from .template_library import delete_message_template, list_message_templates, save_message_template, update_message_template

AUDIENCE = 'prism:settings_template_audience'


def _back_to_send(contact_type: str) -> None:
    prefix = contact_type.casefold()
    if not st.session_state.get(f'{prefix}_selected_contact_ids'):
        return
    from sourcing.ui import set_destination
    set_destination('Send emails')
    workspace = 'founders' if contact_type == 'Founder' else 'judges'
    st.session_state['prism:email_view:' + workspace] = 'Prepare emails'
    st.session_state[f"{prefix}_workspace_tab"] = "Send emails"


def _dismiss_word_import() -> None:
    if st.session_state.pop('open_template_import', None) is not None:
        dialogs.closed()


@dialogs.managed_dialog('Import Word template', on_dismiss=_dismiss_word_import)
def _word_import_dialog(prefix: str, selected: str, draft) -> None:
    if not is_admin() or st.session_state.get(f'{prefix}_manage_template') != selected:
        dialogs.close()
        return
    st.caption('Start with a Subject: line and put the message below it.')
    st.download_button('Download Word template', WORD_TEMPLATE.read_bytes(), file_name=WORD_TEMPLATE.name,
                       mime='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                       icon=':material/download:', on_click='ignore', key=f'{prefix}_download_word_template')
    upload = st.file_uploader('Word document', type=['docx'], max_upload_size=MAX_UPLOAD_MB,
                              key=f'{prefix}_template_word_upload:{dialogs.epoch()}')
    with st.container(horizontal=True, horizontal_alignment='right'):
        cancel = st.button('Cancel', key=f'{prefix}_cancel_word_import')
        submit = st.button('Import', type='primary', disabled=upload is None, key=f'{prefix}_import_word_template')
    if cancel:
        dialogs.close()
        return
    if submit:
        try:
            subject, body = import_word_template(upload.getvalue())
        except ValueError as exc:
            st.error(str(exc))
        else:
            draft.restart({**draft.state['values'], 'subject': subject, 'body': body})
            save_label = 'Create template' if selected == 'new' else 'Save changes'
            st.session_state[f'{prefix}_word_import_feedback'] = (
                f'Word document loaded. Select {save_label} to keep the imported subject and message.'
            )
            _dismiss_word_import()
            st.rerun()


def preview_templates(engine, workspace, workspace_tabs):
    from .formatted_message import formatted_body
    audiences = {'Founder' if key == 'founders' else 'Judge': key for key in workspace_tabs}
    current = 'Founder' if workspace == 'founders' else 'Judge'
    audience = st.segmented_control('Template audience', list(audiences), default=current,
                                   format_func=lambda value: value + 's', required=True,
                                   key='prism:template_preview_audience') if len(audiences) > 1 else current
    templates = list_message_templates(engine, audience)
    if templates:
        selected = st.selectbox('Select template', list(templates), format_func=lambda key: templates[key]['label'],
                                key='prism:template_preview:' + audience, width=300)
        st.text(templates[selected]['subject'])
        st.html(formatted_body(templates[selected]['body']))
    else:
        st.info('No templates are available for this workspace.')


@st.fragment
def render_templates_page(engine, send_audience: str, *, choose_audience: bool = False) -> None:
    if not is_admin():
        st.info('Shared templates are managed by an administrator. You can still select a template and personalise your own drafts.')
        return
    with st.container(horizontal=True, vertical_alignment="bottom", gap="xsmall"):
        contact_type = send_audience
        if choose_audience:
            st.session_state.setdefault(AUDIENCE, send_audience)
            contact_type = st.segmented_control(
                "Template audience", ["Founder", "Judge"],
                format_func=lambda value: f"{value}s", key=AUDIENCE, required=True, persist_state="session",
                on_change=picked, args=(AUDIENCE,),
            )
            remember(AUDIENCE)
        prefix = contact_type.casefold()
        templates = list_message_templates(engine, contact_type)
        choices = [*templates, "new"]
        pending = st.session_state.pop(f"{prefix}_manage_template_pending", None)
        if pending or st.session_state.get(f"{prefix}_manage_template") not in choices:
            st.session_state[f"{prefix}_manage_template"] = pending if pending in choices else choices[0]
        selected = st.selectbox(
            "Select Template", choices,
            format_func=lambda key: "+ Create new template" if key == "new" else templates[key]["label"],
            key=f"{prefix}_manage_template", persist_state="session",
            on_change=picked, args=(f"{prefix}_manage_template",), width=300,
        )
        remember(f"{prefix}_manage_template")
        if st.button('Import Word template', type='primary', key=f'{prefix}_open_word_import'):
            dialogs.opened()
            st.session_state['open_template_import'] = (prefix, selected)
    template = templates.get(selected, {"label": "", "subject": "", "body": ""})
    page = f"prism:settings:template:{prefix}:{selected}"
    seen = st.session_state.get(page, {}).get("saved", {})  # What was on the page, in case it changed elsewhere since.
    draft = Draft(page, {key: template[key] for key in ("label", "subject", "body")})
    feedback_slot = st.empty()
    if feedback := st.session_state.pop(f'{prefix}_manage_template_feedback', None):
        feedback_slot.success(feedback)
    elif feedback := st.session_state.pop(f'{prefix}_word_import_feedback', None):
        feedback_slot.info(feedback)
    if request := st.session_state.get('open_template_import'):
        if request == (prefix, selected):
            _word_import_dialog(prefix, selected, draft)
        else:
            _dismiss_word_import()
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="bottom"):
            draft.field(st, "text_input", "Template name", "label", undo=False)
            draft.field(st, "text_input", "Subject", "subject", undo=False)
        from .template_editor import message_editor
        draft.describe("body", "Message", lambda body: plain_body(body) or "Blank")
        draft.values["body"] = message_editor(draft.start("body", draft.values["body"]), key=draft.prefix + "body")
        st.caption("Personalisation: {first_name}, {name}, {organization}, {country}, {contact_id}")

    def actions():
        st.button("Back to invitations", icon=":material/arrow_back:", key=f"{prefix}_templates_back",
                  disabled=not st.session_state.get(f'{send_audience.casefold()}_selected_contact_ids'),
                  on_click=_return_to_send, args=(send_audience,),
                  help='Return to the email workflow for the selected candidates. Select candidates in Outreach first.')
        with st.popover("Delete template", icon=":material/delete:", key=f"{prefix}_delete_template_popover",
                        disabled=selected == "new"):
            if selected != "new":
                st.write(f'Delete "{templates[selected]["label"]}" from the template list?')
                if st.button("Confirm deletion", type="primary", key=f"{prefix}_manage_template_delete"):
                    _delete(engine, contact_type, selected, {**template, **seen})

    def save(values):
        fields = values["label"], values["subject"], values["body"]
        if selected == "new":
            key = save_message_template(engine, contact_type, *fields)
        else:
            key = selected
            update_message_template(engine, contact_type, selected, *fields, expected=dict(template))
        st.session_state[f"{prefix}_manage_template_pending"] = key
        st.session_state[f'{prefix}_send_step'] = 'Recipients'
        return values

    draft.finish(f'New {contact_type.casefold()} template' if selected == "new" else f'Template: {template["label"]}', save,
                 typed=True, extra=actions, effect='Applies to invitations prepared from now on.',
                 save_label="Create template" if selected == "new" else "Save changes")
    if st.session_state.pop('prism:templates_left', False):
        st.rerun()  # The button refreshes only this editor.


def _return_to_send(contact_type: str) -> None:
    leave(_back_to_send, contact_type)
    st.session_state['prism:templates_left'] = True


def _delete(engine, contact_type, selected, template) -> None:
    prefix = contact_type.casefold()
    try:
        delete_message_template(engine, contact_type, selected, expected=dict(template))
    except ValueError as exc:
        st.error(str(exc))
        return
    st.session_state.pop(f"prism:settings:template:{prefix}:{selected}", None)
    st.session_state[f"{prefix}_manage_template_pending"] = "new"
    st.session_state[f"{prefix}_manage_template_feedback"] = "Template deleted."
    st.session_state[f'{prefix}_send_step'] = 'Recipients'
    st.rerun()
