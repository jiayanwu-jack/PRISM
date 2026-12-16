"""Human scores for pitch decks, and their comparison with the AI scores."""
from hashlib import sha256
from html import escape as html_escape
from itertools import zip_longest
from math import ceil

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from prism import deck_analytics as analytics
from prism.deck_evaluation import CATEGORIES
from prism.deck_evaluation_ui import (DETAILS, DETAILS_OPEN, DISAGREEMENTS, KEY, SCORES, TOP_LISTS, add_scores, model_label, open_result,
                                      select_view, start_page_at)
from prism.deck_rubric import DIMENSIONS, MAX_TOTAL, RUBRIC
from prism.deck_scores import (CURRENCY, STARTUP, by_deck, display_name, money, money_display, preview_import, score_heading,
                               score_name, with_aliases)
from prism.downloads import XLSX_MIME, table_xlsx
from prism.full_screen import full_screen_table, reset
from prism.matching_ui import count_label, escape
from sourcing.table import readonly_table
from sourcing.ui import page_header

SCORE = 'Human score'
NO_DECK, CONFLICT = 'No deck yet', 'Different files share this name'
IMPORTS = KEY + 'imports'
MAX_CHART_DECKS = 40
MAP_SIZE, MAP_EDGE = (720, 720), 44  # The edge holds each axis name: the same on both sides, so the map is square.
AREAS = {'CRL': 'Customer', 'TRL': 'Technology', 'BRL': 'Business', 'IPRL': 'Intellectual property', 'TMRL': 'Team',
         'FRL': 'Funding'}
CONFLICT_HELP = ('Different PDF files were evaluated under the same name, so PRISM cannot tell which one a human score '
                 'belongs to. Delete the result you do not need in Results.')


# Human scores

def linked_scores(store, rows=None):
    """Decks grouped by startup or file name, their human scores, and the file names of linked decks."""
    grouped = analytics.decks(store.completed() if rows is None else rows)
    aliases = analytics.aliases(grouped)
    return grouped, by_deck(store.manual.all(), aliases), aliases


def score_rows(grouped, saved):
    """Every evaluated deck, then the human scores that are waiting for their deck."""
    rows = [{'key': key, 'name': deck['file_name'], 'file': deck['file_name'], 'startup': deck['startup'],
             'startup_id': deck['startup_id'], 'category': deck['category'], 'score': saved.get(key, {}).get('score'),
             'score_name': score_name(deck['startup_id']) if deck['startup_id'] else deck['file_name'],
             'status': CONFLICT if deck['conflict'] else ''}
            for key, deck in grouped.items()]
    for key, row in saved.items():
        if key not in grouped:
            name, by_id = row['file_name'], row['file_name'].startswith(STARTUP)
            rows.append({'key': key, 'name': display_name(name), 'file': '' if by_id else name, 'startup': '',
                         'startup_id': name.removeprefix(STARTUP) if by_id else '', 'category': '', 'score': row['score'],
                         'score_name': name, 'status': NO_DECK})
    return sorted(rows, key=lambda row: (row['status'] == NO_DECK, row['name'].casefold()))


def edited_scores(rows, edits):
    """The editor reports edits by row position; return them by the name each score is saved under."""
    changes = {}
    for position, edit in edits.items():
        row = rows[int(position)]
        if SCORE in edit and edit[SCORE] != row['score']:
            changes[row['score_name']] = None if edit[SCORE] is None else int(edit[SCORE])
    return changes


def save_edits(store, rows, aliases, editor_key, actor):
    try:
        store.manual.save(with_aliases(edited_scores(rows, st.session_state[editor_key]['edited_rows']), aliases), actor)
    except ValueError as exc:
        st.session_state[KEY + 'score_error'] = str(exc)


def template(rows, currency=CURRENCY):
    ids = [('Startup ID', 'startup_id')] if any(row['startup_id'] for row in rows) else []
    return table_xlsx(rows, [*ids, ('File name', 'file'), (score_heading(currency), 'score')], sheet_name='Human scores')


def score_summary(rows):
    """How many of the decks listed have a human score, and how many scores have no deck yet."""
    waiting = sum(row['status'] == NO_DECK for row in rows)
    total = len(rows) - waiting
    entered = sum(row['score'] is not None for row in rows) - waiting
    notes = [f'{entered:,} of {count_label(total, "deck")} {"has" if total == 1 else "have"} a human score.'] if total else []
    if waiting:
        notes.append(f'{count_label(waiting, "saved score")} {"is" if waiting == 1 else "are"} waiting for a deck '
                     'with that name or startup ID.')
    return ' '.join(notes)


def close_window():
    st.session_state.pop(SCORES, None)


def close_button(label, key):
    if st.button(label, key=key):
        close_window()
        st.rerun()


def enter_window(store, rows, actor):
    if not rows:
        close_window()
        return
    st.dialog('Enter scores', width='medium', on_dismiss=close_window)(score_editor)(store, {row['key'] for row in rows}, actor)


def import_window(store, rows, actor):
    st.dialog('Import scores', width='medium', on_dismiss=close_window)(import_scores)(store, rows, actor)


def score_editor(store, keys, actor):
    if st.session_state.get(SCORES) != 'enter':
        st.rerun()  # A last score saved while the window was closing still has to reach the table behind it.
    # Read again here, because the window refreshes on its own after each score.
    grouped, scores, aliases = linked_scores(store)
    rows = [row for row in score_rows(grouped, scores) if row['key'] in keys]
    settings = store.settings.load()
    limit, currency = settings['max_score'], settings['currency']
    st.caption(f'The average amount from the judge panel, as a whole number from {escape(money(0, currency))} to '
               f'{escape(money(limit, currency))}. '
               'Changes are saved as you enter them.')
    if error := st.session_state.pop(KEY + 'score_error', ''):
        st.error(escape(error))
    columns = {'Deck': 'name', 'Startup': 'startup', 'Category': 'category', SCORE: 'score'}
    if any(row['startup_id'] for row in rows):
        columns = {'Deck': 'name', 'Startup ID': 'startup_id', **columns}
    if any(row['status'] for row in rows):
        columns['Note'] = 'status'
    frame = pd.DataFrame([{heading: row[field] for heading, field in columns.items()} for row in rows])
    frame[SCORE] = frame[SCORE].astype('Int64')
    # Streamlit keeps edits by row position, so a different list of decks needs a new editor.
    digest = sha256('\n'.join(row['key'] for row in rows).encode()).hexdigest()[:16]
    editor_key = f'{KEY}scores:{st.session_state.get(IMPORTS, 0)}:{digest}'
    st.data_editor(frame, hide_index=True, key=editor_key, disabled=[heading for heading in columns if heading != SCORE],
                   placeholder='', alt='Human scores for each pitch deck', on_change=save_edits,
                   args=(store, rows, aliases, editor_key, actor), column_config={'Deck': st.column_config.TextColumn(pinned=True),
                                  SCORE: st.column_config.NumberColumn(
                                      score_heading(currency), min_value=0, max_value=limit, step=1, format='localized',
                                      help='A whole number. Leave blank if there is no human score; 0 means no investment.')})
    st.caption(score_summary(rows))
    if any(row['status'] == CONFLICT for row in rows):
        st.warning(CONFLICT_HELP)
    close_button('Done', KEY + 'enter_done')


def import_scores(store, decks, actor):
    st.caption('Use a CSV or Excel (.xlsx) file with **Human score** and either **Startup ID** or **File name** in the first row. '
               'The score is the average amount from the judge panel, rounded to a whole number. Blank scores leave the saved '
               'score unchanged.')
    settings = store.settings.load()
    st.download_button('Download template', template(decks, settings['currency']), file_name='PRISM_human_scores.xlsx', mime=XLSX_MIME,
                       on_click='ignore', icon=':material/download:', type='tertiary', key=KEY + 'template',
                       help='An Excel file with every deck name and the scores saved so far.')
    generation = st.session_state.setdefault(IMPORTS, 0)
    upload = st.file_uploader('Human scores file', type=['csv', 'xlsx'], max_upload_size=5, key=f'{IMPORTS}:{generation}',
                              label_visibility='collapsed')
    if upload is None:
        reset(KEY + 'import_preview')
    grouped, scores, aliases = linked_scores(store)
    changes = import_preview(grouped, scores, aliases, upload, settings) if upload else {}
    with st.container(horizontal=True, gap='small'):
        label = f'Save {count_label(len(changes), "score")}' if changes else 'No changes to save'
        if upload and st.button(label, type='primary', icon=':material/save:', key=KEY + 'import_save', disabled=not changes):
            store.manual.save(with_aliases(changes, aliases), actor)
            st.session_state[KEY + 'flash'] = f'{count_label(len(changes), "human score")} saved.'
            st.session_state[IMPORTS] = generation + 1  # Clears the uploader and reloads the Enter scores table.
            close_window()
            st.rerun()
        close_button('Cancel', KEY + 'import_cancel')


def import_preview(grouped, scores, aliases, upload, settings):
    """Show what each row of the file will do; returns the scores to save."""
    from prism.matching import read_upload
    try:
        changes, rows = preview_import(read_upload(upload.name, upload.getvalue()), scores, grouped, aliases,
                                       limit=settings['max_score'], currency=settings['currency'])
    except ValueError as exc:
        st.error(escape(exc))
        return {}
    if not rows:
        st.info('This file has no scores.')
        return {}
    rows.sort(key=lambda row: row['result'] != 'Not imported')  # Problems first.
    shown = [{**row, 'score': row['value'] if row['score'] is None else row['score'],
              **money_display('score', row['score'], settings['currency'])} for row in rows]
    for row in shown:
        row['name'] = row['name'] or grouped.get(row['key'], {}).get('file_name', '')
    ids = {'Startup ID': 'startup_id'} if any(row['startup_id'] for row in rows) else {}
    with full_screen_table(KEY + 'import_preview', f'{count_label(len(rows), "row")} in the file'):
        readonly_table(shown, {'File name': 'name', **ids, 'Human score': 'score', 'Result': 'result', 'Note': 'problem', 'Row': 'row'},
                       key=KEY + 'import_preview', label='Scores in the file')
    if rejected := sum(row['result'] == 'Not imported' for row in rows):
        st.warning(f'{count_label(rejected, "row")} will not be imported. See the notes in the table.')
    return changes


# Analytics

def palette():
    """Chart colours checked for contrast and colour-blind separation on PRISM's light and dark backgrounds."""
    if st.context.theme.type == 'dark':
        return {'kth': '#3875D5', 'manual': '#B87A22', 'muted': '#9AA8BA', 'grid': '#334155', 'surface': '#101720',
                'ink': '#E6EBF2', 'kth_text': '#FFFFFF', 'manual_text': '#101720'}
    return {'kth': '#2459BB', 'manual': '#B87A22', 'muted': '#5D6B7E', 'grid': '#DCE3EC', 'surface': '#FFFFFF',
            'ink': '#16263C', 'kth_text': '#FFFFFF', 'manual_text': '#101720'}


def deck_label(pair, length=32):
    """Plain chart text; Plotly would otherwise read tags in a deck's own name."""
    name = pair['startup'] or pair['name']
    return html_escape(name if len(name) <= length else name[:length - 1] + '…')


def hover(pair):
    return (f'<b>{deck_label(pair, 60)}</b><br>{html_escape(pair["name"])}<br>AI total {pair["kth"]} / {MAX_TOTAL} '
            f'(rank {pair["kth_rank"]:g})<br>Human score {pair["manual_text"]} (rank {pair["manual_rank"]:g})')


def range_label(result):
    if result['low'] is None:
        return 'no range for a perfect correlation'
    return f'95% range {result["low"]:.2f} to {result["high"]:.2f}'


def layout(figure, height, colors, **options):
    figure.update_layout(height=height, margin={'l': 8, 'r': 8, 't': 28, 'b': 8}, paper_bgcolor='rgba(0,0,0,0)',
                         plot_bgcolor='rgba(0,0,0,0)', hoverlabel={'align': 'left'}, **options)
    axis = {'gridcolor': colors['grid'], 'zeroline': False, 'automargin': True}
    figure.update_xaxes(**axis)
    figure.update_yaxes(**axis)
    return figure


def agreement_bar(share, colors):
    """How often both scores prefer the same startup, with the result of guessing marked."""
    figure = go.Figure(go.Bar(x=[share * 100], y=[0], orientation='h', width=.6, marker={'color': colors['kth'], 'cornerradius': 4},
                              hoverinfo='skip'))
    layout(figure, 64, colors, showlegend=False)
    figure.update_layout(margin={'l': 8, 'r': 8, 't': 4, 'b': 24})
    figure.add_shape(type='rect', x0=0, x1=100, y0=-.3, y1=.3, fillcolor=colors['grid'], line_width=0, layer='below')
    figure.add_shape(type='line', x0=50, x1=50, y0=-.5, y1=.5, line={'width': 2, 'color': colors['manual']})
    for x, anchor, text in ((0, 'left', 'Always opposite'), (50, 'center', 'Guessing'), (100, 'right', 'Always the same')):
        figure.add_annotation(x=x, y=0, yref='paper', xanchor=anchor, yanchor='top', text=text, showarrow=False,
                              font={'color': colors['muted']})
    figure.update_xaxes(range=[0, 100], visible=False)
    figure.update_yaxes(visible=False, range=[-.5, .5])
    return figure


def startup_map(pairs, colors, found=None):
    """Each startup by its position in both rankings. Each score has its own colour, on its axis and where it ranks higher."""
    last = len(pairs) + 1
    middle, strip = last / 2, last * .07  # A strip above and below the startups keeps the corner names clear of them.
    crowded = len(pairs) >= analytics.LARGE
    named = {pair['id'] for side in analytics.disagreements(pairs, 1 if crowded else 2) for pair in side}
    shared, across, up, shades = {}, [], [], []
    for pair in pairs:
        spot = pair['kth_rank'], pair['manual_rank']
        shared[spot] = shared.get(spot, -1) + 1
        across.append(last - spot[0] + .5 * shared[spot])  # Startups tied on both scores would hide each other.
        up.append(last - spot[1])
        shades.append(colors['manual'] if spot[0] > middle > spot[1] else colors['kth'] if spot[0] < middle < spot[1]
                      else colors['muted'])
    figure = go.Figure(go.Scatter(
        x=across, y=up, mode='markers+text', text=[f' {deck_label(pair, 24)} ' if pair['id'] in named else '' for pair in pairs],
        textposition=['middle left' if x > last * .6 else 'middle right' for x in across],
        textfont={'color': colors['ink']},
        marker={'size': 8 if crowded else 12, 'opacity': .75 if crowded else 1, 'color': shades,
                'line': {'width': .5 if crowded else 2, 'color': colors['surface']}},
        customdata=[[pair['id']] for pair in pairs], hoverinfo='text',
        hovertext=[f'<b>{deck_label(pair, 60)}</b><br>AI score {pair["kth"]} of {MAX_TOTAL}, '
                   f'{analytics.position(pairs, pair, "kth")}<br>'
                   f'Human score {pair["manual_text"]}, {analytics.position(pairs, pair, "manual")}' for pair in pairs],
        cliponaxis=False))
    for index, pair in enumerate(pairs):
        if pair['id'] == found:
            figure.add_trace(go.Scatter(
                x=[across[index]], y=[up[index]], mode='markers+text', text=[f'<b> {deck_label(pair, 24)} </b>'],
                textposition='middle left' if across[index] > last * .6 else 'middle right', customdata=[[found]], hoverinfo='skip',
                marker={'size': 17, 'color': colors['ink'], 'line': {'width': 2, 'color': colors['surface']}}, cliponaxis=False))
    layout(figure, MAP_SIZE[1], colors, showlegend=False)
    for right, top, label, shade in (
            (False, True, 'AI lower than human', 'manual'), (True, True, 'AI and human both high', 'muted'),
            (False, False, 'AI and human both low', 'muted'), (True, False, 'AI higher than human', 'kth')):
        x0, x1 = (middle, last) if right else (0, middle)
        y0, y1 = (middle, last + strip) if top else (-strip, middle)
        figure.add_shape(type='rect', x0=x0, x1=x1, y0=y0, y1=y1, layer='below', opacity=.08 if shade == 'muted' else .16,
                         fillcolor=colors[shade], line={'width': 2, 'color': colors['surface']})
        figure.add_annotation(x=(x0 + x1) / 2, y=y1 if top else y0, yanchor='top' if top else 'bottom', yshift=-4 if top else 4,
                              text=f'<b>{label}</b>', showarrow=False, font={'color': colors['ink'], 'size': 14})
    # Each axis is a thick line in its score's colour, with the score's name on a label of the same colour.
    for field, name, at, turn in (('kth', 'AI score', 'x', 0), ('manual', 'Human score', 'y', -90)):
        along, away = {'x': ('x', 'y'), 'y': ('y', 'x')}[at]
        edge = {f'{along}ref': 'paper', f'{away}ref': 'paper', away: 0, f'{away}shift': -26,
                f'{away}anchor': 'middle' if at == 'x' else 'center', 'textangle': turn, 'showarrow': False}
        figure.add_annotation(**edge, **{along: .5}, text=f'<b>{name}</b>', bgcolor=colors[field], borderpad=5,
                              font={'color': colors[field + '_text'], 'size': 15})
        start, end = ('left', 'right') if at == 'x' else ('bottom', 'top')
        figure.add_annotation(**edge, **{along: 0, f'{along}anchor': start}, text='Lowest', font={'color': colors['ink'], 'size': 13})
        figure.add_annotation(**edge, **{along: 1, f'{along}anchor': end}, text='Highest →', font={'color': colors['ink'], 'size': 13})
    figure.update_layout(margin={'l': MAP_EDGE, 'r': 8, 't': 8, 'b': MAP_EDGE, 'pad': 0})
    line = {'showline': True, 'linewidth': 6, 'showticklabels': False, 'showgrid': False, 'automargin': False}
    figure.update_xaxes(**line, linecolor=colors['kth'], range=[0, last])
    figure.update_yaxes(**line, linecolor=colors['manual'], range=[-strip, last + strip])
    return figure


def rank_chart(pairs, colors):
    positions = list(range(len(pairs)))
    last = max(max(pair['kth_rank'], pair['manual_rank']) for pair in pairs)
    figure = go.Figure(go.Scatter(
        x=[x for pair in pairs for x in (pair['kth_rank'], pair['manual_rank'], None)],
        y=[y for position in positions for y in (position, position, None)], mode='lines', hoverinfo='skip',
        showlegend=False, line={'width': 2, 'color': colors['muted']}, opacity=.5))
    # With equal ranks, a larger circle stays visible behind the diamond.
    circles = [11 if pair['gap'] else 19 for pair in pairs]
    for field, name, symbol, size in (('kth', 'AI rank', 'circle', circles), ('manual', 'Human score rank', 'diamond', 11)):
        figure.add_trace(go.Scatter(
            x=[pair[field + '_rank'] for pair in pairs], y=positions, mode='markers', name=name,
            marker={'size': size, 'opacity': 1, 'color': colors[field], 'symbol': symbol,
                    'line': {'width': 2, 'color': colors['surface']}},
            hovertext=[hover(pair) for pair in pairs], hoverinfo='text'))
    layout(figure, 120 + 28 * len(pairs), colors,
           legend={'orientation': 'h', 'x': 0, 'y': 1, 'yref': 'container', 'yanchor': 'top', 'itemsizing': 'constant'})
    figure.update_layout(margin_t=84)
    figure.update_xaxes(title='Rank (1 = highest)', side='top', tick0=1, dtick=ceil(last / 12), range=[.2, last + .8])
    figure.update_yaxes(tickvals=positions, ticktext=[deck_label(pair) for pair in pairs], range=[len(pairs) - .4, -.6],
                        showgrid=False)
    return figure


def dimension_chart(results, colors):
    usable = [(AREAS[code], code, result) for code, result in results.items() if result]
    figure = go.Figure(go.Scatter(
        x=[result['value'] for *_, result in usable], y=[area for area, *_ in usable], mode='markers',
        marker={'size': 11, 'color': colors['kth'], 'line': {'width': 2, 'color': colors['surface']}},
        error_x={'type': 'data', 'symmetric': False, 'thickness': 2, 'width': 0, 'color': colors['muted'],
                 'array': [0 if result['high'] is None else result['high'] - result['value'] for *_, result in usable],
                 'arrayminus': [0 if result['low'] is None else result['value'] - result['low'] for *_, result in usable]},
        hovertext=[f'<b>{html_escape(RUBRIC[code]["name"])}</b><br>Correlation {result["value"]:.2f}<br>{range_label(result)}'
                   for _, code, result in usable], hoverinfo='text'))
    layout(figure, 340, colors, showlegend=False)
    figure.add_vline(x=0, line={'width': 1.5, 'color': colors['muted'], 'dash': 'dash'})
    figure.update_xaxes(title='Rank correlation with human score', range=[-1.05, 1.05], dtick=.5)
    figure.update_yaxes(categoryorder='array', categoryarray=[area for area, *_ in reversed(usable)], showgrid=False)
    return figure


def comparison_export(pairs, model, category, currency=CURRENCY):
    headings = [('Deck', 'name'), ('Startup', 'startup'), ('Category', 'category'),
                (f'AI total (of {MAX_TOTAL})', 'kth'), ('AI rank', 'kth_rank'), (score_heading(currency), 'manual'),
                ('Human score rank', 'manual_rank'), ('Rank difference', 'gap'),
                *((code, code) for code in DIMENSIONS), ('Model', 'model'), ('Startup ID', 'startup_id')]
    return table_xlsx([{**pair, 'model': model_label(model), 'category': category} for pair in pairs], headings,
                      sheet_name=f'{category} score comparison')


def compare(store):
    actions = page_header('Analytics',
                          'AI score: how ready the startup is. Human score: the average amount from the judge panel.')
    grouped, saved, _ = linked_scores(store)
    models, settings = analytics.models(grouped), store.settings.load()
    if not models:
        st.info('No decks have been scored yet.')
        st.button('Evaluate decks', type='primary', key=KEY + 'analytics_evaluate', on_click=select_view, args=('Evaluate',))
        return
    compared = {(choice, category): analytics.compare(grouped, saved, choice, category, settings['currency'])
                for choice in models for category in CATEGORIES}

    def paired(choice=None, category=None):
        return sum(len(pairs) for (model, group), (pairs, *_) in compared.items()
                   if choice in (None, model) and category in (None, group))

    # Start with the category and model that have most to compare. Both choices survive opening a deck and returning.
    category = st.segmented_control('Category', CATEGORIES, required=True, key=KEY + 'analytics_category', persist_state='session',
                                    default=max(CATEGORIES, key=lambda group: paired(category=group)))
    model = st.selectbox('Model', sorted(models, key=lambda choice: -paired(choice)), key=KEY + 'analytics_model',
                         format_func=model_label, width=325, persist_state='session',
                         help='Scores from different models are not mixed. Each deck uses its latest result from this model.')
    pairs, unscored, conflicts = compared[model, category]
    left_out(unscored, conflicts, sum(not deck['category'] for deck in grouped.values()))
    if not pairs:
        st.info(f'No {category} decks have both scores yet. Add human scores to compare them.')
        st.button('Add human scores', type='primary', key=KEY + 'analytics_scores', on_click=add_scores, args=(category,))
        return
    with actions:
        st.download_button('Download Excel', comparison_export(pairs, model, category, settings['currency']), mime=XLSX_MIME,
                           file_name=f'PRISM_{category}_score_comparison.xlsx', on_click='ignore',
                           icon=':material/download:', key=KEY + 'comparison_download',
                           help='Scores, ranks and the six AI levels for the decks compared.')
    if len(pairs) < settings['min_startups']:
        with st.container(border=True, key='prism_deck_card_early'):
            st.subheader('Do the two scores agree?', anchor=False)
            st.markdown(':gray-badge[Too early to say]')
            st.markdown(f'{len(pairs)} of the {settings["min_startups"]} startups needed for {category} have both scores.')
            st.button('Add human scores', type='primary', key=KEY + 'analytics_scores', on_click=add_scores, args=(category,))
        return
    colors = palette()
    for section in (agreement_section, top_section, difference_section, area_section):
        with st.container(border=True, key={top_section: TOP_LISTS, difference_section: DISAGREEMENTS}.get(section, 'prism_deck_card_' + section.__name__)):
            section(pairs, colors, category, settings)

    def show_details():
        if st.session_state[DETAILS_OPEN]:
            start_page_at(DETAILS)

    with st.container(key=DETAILS):
        with st.expander('Statistical details', icon=':material/query_stats:', key=DETAILS_OPEN, on_change=show_details):
            details(pairs, colors)


def left_out(unscored, conflicts, uncategorised):
    notes = []
    if unscored:
        notes.append(f'{count_label(len(unscored), "deck")} without a human score')
    if conflicts:
        notes.append(f'{count_label(len(conflicts), "deck")} with a file name shared by different files')
    if uncategorised:
        notes.append(f'{count_label(uncategorised, "deck")} without a category (choose one on the deck\'s page in Results)')
    if notes:
        st.caption('Left out: ' + ', '.join(notes) + '.', help=CONFLICT_HELP if conflicts else None)


def startup_button(pair):
    """A startup's name that opens its result."""
    if st.button(escape(pair['startup'] or pair['name']), type='tertiary', key=f'{KEY}difference:{pair["id"]}'):
        open_result(pair['id'], origin='Analytics', section=DISAGREEMENTS)
        st.rerun()


def agreement_section(pairs, colors, category, settings):
    st.subheader('Do the two scores agree?', anchor=False)
    rank = analytics.correlation([pair['kth'] for pair in pairs], [pair['manual'] for pair in pairs])
    label, color, meaning = analytics.verdict(rank)
    early = len(pairs) < analytics.EARLY_DECKS
    st.markdown(f':{color}-badge[{label}]' + (' :gray-badge[Early result]' if early else ''))
    st.markdown(meaning)
    share = analytics.same_order(pairs)
    if share is not None:
        st.markdown(f'Take any two startups: both scores prefer the same one **{share * 100:.0f} times out of 100**. '
                    'Guessing would give about 50.',
                    help='Two startups with equal AI scores or equal human scores are not counted.')
        st.plotly_chart(agreement_bar(share, colors), key=KEY + 'agreement', config={'staticPlot': True},
                        alt=f'Both scores prefer the same startup {share * 100:.0f} times out of 100; guessing gives 50')
    note = f'Based on {len(pairs)} {category} startups. '
    if early:
        note += f'With fewer than {analytics.EARLY_DECKS}, the answer can change as you add more. '
    st.caption(note + 'Agreement does not show that either score is right.')


def top_section(pairs, colors, category, settings):
    st.subheader('Which startups do both rate highly?', anchor=False)
    sizes, key = settings['top_sizes'], f'{KEY}top:{category}'
    if st.session_state.get(key) not in sizes:
        st.session_state[key] = sizes[0]
    with st.container(horizontal=True, horizontal_alignment='distribute'):
        size = st.segmented_control('Number of top startups', sizes, required=True, key=key, format_func=lambda size: f'Top {size}',
                                    persist_state='session', label_visibility='collapsed')
        everyone, shown = size >= len(pairs), 'All'  # With every startup in both lists, there is nothing to pick out.
        result = analytics.top_lists(pairs, size)
        if not everyone:
            both, expected = result['both'], result['expected']
            counts = {'All': None, 'In both': both, 'In one only': len(result['kth']) + len(result['manual']) - 2 * both}
            shown = st.segmented_control('Show', list(counts), required=True, default='All', key=f'{KEY}top_show:{category}',
                                         persist_state='session', label_visibility='collapsed',
                                         format_func=lambda name: name if counts[name] is None else f'{name} ({counts[name]})')
    if everyone:
        st.markdown(f'**Only {len(pairs)} {category} startups have both scores, so all of them are listed.**')
    else:
        st.markdown(f'**{both or "No"} {"startup is" if both == 1 else "startups are"} in both top {size} lists.** Guessing would give '
                    + (f'about {expected:.0f}.' if expected >= 1 else 'fewer than 1 on average.'))
    for column, field, other, title in zip(st.columns(2, gap='medium'), ('kth', 'manual'), ('manual', 'kth'),
                                           ('Ranked by AI score', 'Ranked by human score')):
        with column:
            st.markdown(f'**{title}**')
            rows = [pair for pair in result[field] if shown == 'All' or pair['both'] == (shown == 'In both')]
            ranking_table(rows, field, other, key=f'{KEY}top_list:{category}:{size}:{shown}:{field}', label=title, highlight=not everyone)
    notes = [] if everyone else ['Shaded startups are in both lists.']
    notes.append('"=" marks a place shared by startups with equal scores.')
    if max(len(result['kth']), len(result['manual'])) > size:
        notes.append(f'They are all included, so a list can be longer than {size}.')
    if len(pairs) >= analytics.LARGE:
        notes.append('A few points in the AI score can move a startup many places.')
    st.caption(' '.join(notes))
    st.download_button('Download these lists', lambda: ranking_export(result, category, size, settings['currency']), mime=XLSX_MIME,
                       file_name=f'PRISM_{category}_top_{size}.xlsx', on_click='ignore', icon=':material/download:',
                       key=f'{KEY}top_download:{category}', help='Both full lists side by side, with startup IDs.')


def ranking_table(rows, field, other, *, key, label, highlight):
    if not rows:
        st.caption('None')
        return

    def open_row(index):
        open_result(rows[index]['id'], origin='Analytics', section=TOP_LISTS)
        st.rerun()

    readonly_table([{**pair, 'startup': pair['startup'] or pair['name'], '_highlighted': highlight and pair['both'],
                     '_display': {'manual': pair['manual_text'],
                                  **{name: pair[name + '_text'] for name in ('kth_place', 'manual_place')}}} for pair in rows],
                   {'Place': field + '_place', 'Startup': 'startup', 'Score': field,
                    ('AI' if other == 'kth' else 'Human') + ' place': other + '_place'},
                   key=key, label=label, on_row_open=open_row, column_width=100)


def ranking_export(result, category, size, currency=CURRENCY):
    """Both lists in one sheet; row N holds the Nth startup of each."""
    rows = [{f'{field}:{name}': value for field, pair in (('kth', kth), ('manual', manual)) if pair
             for name, value in {**pair, 'startup': pair['startup'] or pair['name'], 'both': 'Yes' if pair['both'] else 'No'}.items()}
            for kth, manual in zip_longest(result['kth'], result['manual'])]
    headings = [(title, f'{field}:{name}') for field, columns in (
        ('kth', (('AI place', 'kth_place'), ('Startup by AI score', 'startup'), ('Startup ID (AI list)', 'startup_id'),
                 (f'AI score (of {MAX_TOTAL})', 'kth'), ('Its human place', 'manual_place'), ('In both lists (AI list)', 'both'))),
        ('manual', (('Human place', 'manual_place'), ('Startup by human score', 'startup'), ('Startup ID (human list)', 'startup_id'),
                    (score_heading(currency), 'manual'), ('Its AI place', 'kth_place'), ('In both lists (human list)', 'both'))))
                for title, name in columns]
    return table_xlsx(rows, headings, sheet_name=f'{category} top {size}')


def difference_section(pairs, colors, category, settings):
    st.subheader('Where do they disagree most?', anchor=False)
    by_id, found = {pair['id']: pair for pair in pairs}, None
    if len(pairs) > 20:
        names = sorted(by_id, key=lambda key: (by_id[key]['startup'] or by_id[key]['name']).casefold())
        find_key = f'{KEY}find:{category}'
        if st.session_state.get(find_key) not in by_id:
            st.session_state[find_key] = None
        found = st.selectbox('Find a startup', names, key=find_key, width=325, placeholder='Type a name or startup ID',
                             persist_state='session', format_func=lambda key: ' · '.join(filter(None, (
                                 by_id[key]['startup'] or by_id[key]['name'], by_id[key]['startup_id']))))
    if found:
        pair = by_id[found]
        with st.container(horizontal=True, vertical_alignment='center', gap='small'):
            st.markdown(f'AI score **{pair["kth"]} of {MAX_TOTAL}** ({analytics.position(pairs, pair, "kth")}), human score '
                        f'**{escape(pair["manual_text"])}** ({analytics.position(pairs, pair, "manual")}).', width='content')
            if st.button('Open result', key=KEY + 'find_open'):
                open_result(found, origin='Analytics', section=DISAGREEMENTS)
                st.rerun()

    def open_point():
        if points := st.session_state[KEY + 'map'].selection.points:
            open_result(points[0]['customdata'][0], origin='Analytics', section=DISAGREEMENTS)

    with st.container(horizontal_alignment='center'):
        st.plotly_chart(startup_map(pairs, colors, found), key=KEY + 'map', on_select=open_point, selection_mode='points',
                        width=MAP_SIZE[0], config={'displayModeBar': False},
                        alt='Each startup placed by its AI ranking and its human score ranking')
    st.caption(f'Each dot is a startup. Further right, the AI ranks it higher; further up, the judges do. High and low mean the upper or '
               f'lower half of these {category} startups, not good or bad.')
    size = 5 if len(pairs) >= analytics.LARGE else 3
    for column, title, side in zip(st.columns(2, gap='medium'), ('Human score ranks higher', 'AI score ranks higher'),
                                   analytics.disagreements(pairs, size)):
        with column.container(border=True, height='stretch', gap='xsmall'):
            st.markdown(f'**{title}**')
            for pair in side:
                with st.container(horizontal=True, horizontal_alignment='distribute', vertical_alignment='center'):
                    startup_button(pair)
                    st.caption(f'AI {analytics.position(pairs, pair, "kth")}, human {analytics.position(pairs, pair, "manual")}',
                               width='content')
            if not side:
                st.caption('None')
    note = 'Select a startup to read the reasons for its AI score.'
    if len(pairs) >= analytics.LARGE:
        note += ' Positions are shown as bands, because a few points in the AI score can move a startup many places.'
    st.caption(note)


def area_section(pairs, colors, category, settings):
    st.subheader('Which AI-scored areas go with higher human scores?', anchor=False)
    results = analytics.dimension_correlations(pairs)
    links = {code: None if result is None else analytics.link(result) for code, result in results.items()}
    clear = [AREAS[code] for code, direction in links.items() if direction == 1]
    if len(clear) == len(AREAS):
        st.markdown('Startups that score higher in **any of the six areas** tend to get higher human scores.')
    elif clear:
        names = ' or '.join(filter(None, (', '.join(clear[:-1]), clear[-1])))
        st.markdown(f'Startups that score higher on **{names}** tend to get higher human scores.')
    else:
        st.markdown('No area has a clear link with higher human scores.')
    for start in (0, 3):
        for column, code in zip(st.columns(3), list(AREAS)[start:start + 3]):
            label, color = analytics.area_label(results[code])
            column.markdown(f'{AREAS[code]} :{color}-badge[{label}]')
    st.caption(f'Some link: a correlation from {analytics.USEFUL}. Strong link: from {analytics.STRONG}. Both must also be unlikely '
               'to be chance. A link does not prove that one thing causes the other. With six areas, one can still appear by chance.')


def details(pairs, colors):
    """The figures behind the plain answers, for readers who know statistics."""
    kth, manual = [pair['kth'] for pair in pairs], [pair['manual'] for pair in pairs]
    rank, linear = analytics.correlation(kth, manual), analytics.correlation(kth, manual, 'pearson')
    with st.container(horizontal=True, gap='large'):
        st.metric('Rank correlation', f'{rank["value"]:.2f}' if rank else 'Not available', width='content',
                  help='Spearman correlation: 1 means the same ranking, 0 no link, and -1 the opposite ranking. The average '
                       'AI score gives the same result as the total.')
        st.metric('Linear correlation', f'{linear["value"]:.2f}' if linear else 'Not available', width='content',
                  help='Pearson correlation between the scores themselves. A few very large amounts can change it a lot.')
    if rank:
        st.caption(f'Rank correlation: {range_label(rank)}. The agreement is called clear when this range is above 0, and strong '
                   f'when the correlation is also at least {analytics.STRONG}. Below {analytics.USEFUL}, a link is too weak to count.')
    results = analytics.dimension_correlations(pairs)
    if any(results.values()):
        st.markdown('**Rank correlation by AI area**')
        st.plotly_chart(dimension_chart(results, colors), key=KEY + 'dimensions', config={'displayModeBar': False},
                        alt='Rank correlation between each AI area and the human score')
        st.caption('Lines show the 95% range.')
    rank_section(pairs, colors)


def rank_section(pairs, colors):
    st.markdown('**All ranking differences**')
    largest = sorted(pairs, key=lambda pair: (-abs(pair['gap']), pair['kth_rank']))
    charted = {pair['id'] for pair in largest[:MAX_CHART_DECKS]}
    st.plotly_chart(rank_chart([pair for pair in pairs if pair['id'] in charted], colors), key=KEY + 'ranks',
                    config={'displayModeBar': False}, alt='AI rank and human score rank for each deck')
    if len(pairs) > MAX_CHART_DECKS:
        st.caption(f'The chart shows the {MAX_CHART_DECKS} decks with the largest differences.')

    def open_row(position):
        open_result(largest[position]['id'], origin='Analytics', section=DETAILS)
        st.rerun()

    def number(value):
        return int(value) if value.is_integer() else value

    records = [{**pair, '_display': {'manual': pair['manual_text']},
                'kth_rank': number(pair['kth_rank']), 'manual_rank': number(pair['manual_rank']),
                'difference': f'{abs(pair["gap"]):g} {"higher" if pair["gap"] > 0 else "lower"}' if pair['gap'] else 'Same'}
               for pair in largest]
    readonly_table(records, {'Deck': 'name', 'Startup': 'startup', 'AI total': 'kth', 'AI rank': 'kth_rank',
                             'Human score': 'manual', 'Human rank': 'manual_rank', 'Human rank is': 'difference'},
                   key=KEY + 'differences', label='Ranking differences', on_row_open=open_row, column_width=100)
    st.caption('Largest differences first. Tied decks share the average of their ranks. Select a deck to read the reasons.')
