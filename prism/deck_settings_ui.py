"""The Settings page of Deck evaluation."""
import streamlit as st

from prism.access import cloud_mode, is_admin
from prism.deck_evaluation import model_choices
from prism.deck_evaluation_ui import KEY, local_time, model_label
from prism.deck_rubric import MAX_LEVEL, POLICY, RUBRIC, VERSION
from prism.deck_settings import DEFAULTS, MAX_AMOUNT, MAX_TOP, MAX_WORKERS, MIN_STARTUPS, validate
from prism.matching_ui import count_label, escape
from prism.settings_form import Draft, leave
from sourcing.ui import page_header, set_destination

REOPEN = {True: 'Continue automatically', False: 'Wait until I select Continue'}


def settings_page(store, shared, actor):
    page_header('Settings', 'These apply to new work and to everyone who uses this PRISM database. Saved results and human '
                            'scores do not change.')
    settings_form(store, shared, actor)
    scoring_guide()


def open_shared_settings():
    st.session_state['prism:settings_section'] = 'Research tools'
    set_destination('Settings')


TOP_LISTS = (('top1', 'Top list', 'How many startups each ranking shows, such as 10 for a Top 10.'),
             ('top2', 'Second list', 'Leave blank if not needed.'), ('top3', 'Third list', 'Leave blank if not needed.'))


def as_fields(data):
    """Saved settings with one value for each field on the page."""
    sizes = [*data['top_sizes'], None, None]
    return {**{name: value for name, value in data.items() if name != 'top_sizes'}, 'model': tuple(data['model']),
            **{name: sizes[index] for index, (name, _, _) in enumerate(TOP_LISTS)}}


def as_saved(values):
    return validate({**values, 'top_sizes': [values[name] for name, _, _ in TOP_LISTS]})


@st.fragment(key='deck_settings')
def settings_form(store, shared, actor):
    """Changes stay unsaved until Save, in the bar at the bottom of the window."""
    record = store.settings.record()
    draft = Draft(KEY + 'settings', as_fields(record['data']))
    values = draft.values
    with st.container(border=True, gap='small', key='prism_deck_card_settings_1'):
        st.markdown('**Scoring**')
        left, right = st.columns(2)
        values['model'] = tuple(values['model'])
        ready = model_choices(shared, shared.load(), draft.saved['model'])
        choices = list(dict.fromkeys([*ready, draft.saved['model'], draft.start('model', values['model'])]))
        draft.field(left, 'selectbox', 'Default model', 'model', choices, show=model_label,
                    format_func=lambda choice: model_label(choice) + ('' if choice in ready else ' (no API key)'),
                    help='Selected first on the Evaluate page. You can still choose another model for each upload.')
        draft.field(right, 'number_input', 'Decks scored at once', 'workers', min_value=1, max_value=MAX_WORKERS, step=1,
                    help='More is faster. Choose fewer if decks fail because the provider receives too many requests (HTTP 429).')
        if not cloud_mode():  # Online, the worker scores the queue whether or not PRISM is open.
            draft.field(st, 'radio', 'When PRISM reopens with decks still waiting', 'auto_resume', list(REOPEN), show=REOPEN.get,
                        format_func=REOPEN.get, horizontal=True)
        with st.container(horizontal=True, vertical_alignment='center', gap='small'):
            st.caption('API keys and usage limits are shared with the rest of PRISM.', width='content')
            if is_admin() and st.button('Open Shared settings', type='tertiary', icon=':material/arrow_forward:', icon_position='right',
                                        key=KEY + 'shared_settings', on_click=leave, args=(open_shared_settings,)):
                st.rerun()  # The button refreshes only this form.
    with st.container(border=True, gap='small', key='prism_deck_card_settings_2'):
        st.markdown('**Human scores**')
        left, right = st.columns(2)
        draft.field(left, 'number_input', 'Highest amount allowed', 'max_score', min_value=1, max_value=MAX_AMOUNT, step=1,
                    help='Scores above this cannot be entered or imported.')
        draft.field(right, 'text_input', 'Currency symbol', 'currency', max_chars=5,
                    help='Shown with every amount, such as $, S$, € or RM.')
        if values['max_score']:
            st.caption(f'Accepts amounts from 0 to {values["max_score"]:,}.'
                       + (' Only the symbol changes: saved amounts are not converted.'
                          if values['currency'] != draft.saved['currency'] else ''))
        if values['max_score'] and (above := store.manual.above(values['max_score'])):
            st.warning(f'{count_label(above, "saved score")} {"is" if above == 1 else "are"} above this amount. '
                       f'{"It is" if above == 1 else "They are"} kept and still used in Analytics.')
    with st.container(border=True, gap='small', key='prism_deck_card_settings_3'):
        st.markdown('**Analytics**')
        columns = st.columns(4)
        for column, (name, label, tip) in zip(columns, TOP_LISTS):
            draft.field(column, 'number_input', label, name, clearable=True, min_value=1, max_value=MAX_TOP, step=1, help=tip)
        draft.field(columns[3], 'number_input', 'Startups needed before comparing', 'min_startups', min_value=MIN_STARTUPS,
                    max_value=MAX_TOP, step=1, help='Analytics waits until this many startups in a category have both scores. '
                                                    f'Fewer than {MIN_STARTUPS} cannot show whether the scores agree.')
    problem = ''
    try:
        as_saved(values)
    except ValueError as exc:
        problem = escape(str(exc))
    status = 'Not changed yet: these are the default settings.'
    if record['actor']:
        status = f'Last changed by {escape(record["actor"])} on {local_time(record["updated_at"])}.'

    def save(values):
        stored = as_saved(values)
        store.save_settings(stored, actor, record['revision'])
        return as_fields(stored)

    draft.finish('Deck evaluation settings', save, problem=problem, status=status, defaults=as_fields(DEFAULTS),
                 effect='Applies to new evaluations. Saved results do not change.')


def scoring_guide():
    """What the model scores against. Read-only, because a change would make earlier and later scores not comparable."""
    with st.container(border=True, gap='small', key='prism_deck_card_settings_4'):
        st.markdown(f'**Scoring guide** :gray-badge[{escape(VERSION)}]')
        st.caption(f'Every deck is scored from 1 to {MAX_LEVEL} on these {len(RUBRIC)} areas. The guide cannot be edited, so that all '
                   'results stay comparable.')
        for code, dimension in RUBRIC.items():
            with st.expander(f'{code} · {dimension["name"]}'):
                st.markdown('\n'.join(f'{level}. {escape(text)}' for level, text in dimension['levels'].items()))
        with st.expander('Rules given to the model'):
            st.markdown(POLICY.split('\n', 1)[1])
