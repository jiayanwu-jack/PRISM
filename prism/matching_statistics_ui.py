"""The Statistics tab of Matching: four views of the draft in use, each opening the judges or panels behind it."""
import plotly.graph_objects as go
import streamlit as st

from prism import matching as model, matching_statistics as statistics
from prism.labels import is_dark
from sourcing.table import readonly_table

ALL_JUDGES = 'All judges'


def palette():
    """Checked for contrast and colour-blind separation on the card colour of each mode."""
    if is_dark():
        return {'main': '#2F68C8', 'light': '#729CE6', 'left': '#B87A22', 'low': '#E5656A', 'muted': '#9AA8BA', 'grid': '#334155',
                'text': '#EDF2F8'}
    return {'main': '#2459BB', 'light': '#7FA9EE', 'left': '#B87A22', 'low': '#C2363B', 'muted': '#5D6B7E', 'grid': '#DCE3EC',
            'text': '#172B45'}


def layout(figure, colors, height, **options):
    figure.update_layout(height=height, margin={'l': 8, 'r': 8, 't': 32, 'b': 8}, paper_bgcolor='rgba(0,0,0,0)',
                         plot_bgcolor='rgba(0,0,0,0)', hoverlabel={'align': 'left'}, font={'color': colors['text']}, **options)
    figure.update_xaxes(gridcolor=colors['grid'], zeroline=False, automargin=True)
    figure.update_yaxes(gridcolor=colors['grid'], zeroline=False, automargin=True)
    return figure


def load_chart(counts, limits, colors):
    low, high = limits
    panels = list(range(min(*counts, low), max(*counts, high) + 1))
    values = [counts.get(number, 0) for number in panels]
    figure = go.Figure(go.Bar(
        x=panels, y=values, width=.55, marker={'color': colors['main'], 'cornerradius': 4}, customdata=panels,
        text=[f'{value:,}' if value else '' for value in values], textposition='outside', cliponaxis=False,
        hovertext=[f'<b>{count(number, "panel")}</b><br>{count(value, "judge")}' for number, value in zip(panels, values)],
        hoverinfo='text'))
    layout(figure, colors, 300, showlegend=False)
    # Beside the bars, so that a limit never runs through one.
    for limit, offset, anchor, name in ((low, -.5, 'left', 'Minimum'), (high, .5, 'right', 'Maximum')):
        figure.add_vline(x=limit + offset, line={'width': 1.5, 'color': colors['muted'], 'dash': '6px,4px'})
        figure.add_annotation(x=limit + offset, y=1, yref='paper', yanchor='bottom', xanchor=anchor, showarrow=False,
                              text=f'{name} {limit}', font={'color': colors['muted']})
    figure.update_xaxes(title='Panels per judge', showgrid=False, range=[panels[0] - .7, panels[-1] + .7], tick0=panels[0],
                        dtick=1 if len(panels) <= 25 else 5)
    figure.update_yaxes(title='Judges', tickformat=',d', range=[0, max(values) * 1.12])
    return figure


def stacked_chart(names, series, colors, title, percent=False):
    """Horizontal bars in parts. ``series`` is (name, colour, values, hover texts); a part's customdata is [row, part]."""
    figure = go.Figure()
    totals = [sum(values[index] for _, _, values, _ in series) or 1 for index in range(len(names))]
    for part, (name, color, values, hover) in enumerate(series):
        figure.add_trace(go.Bar(
            name=name, y=names, x=[value / total if percent else value for value, total in zip(values, totals)],
            orientation='h', width=.5, marker={'color': color}, customdata=[[index, part] for index in range(len(names))],
            hovertext=hover, hoverinfo='text'))
    layout(figure, colors, 96 + 48 * len(names), barmode='stack',
           legend={'orientation': 'h', 'x': 0, 'y': 1, 'yref': 'container', 'yanchor': 'top', 'traceorder': 'normal',
                   'itemclick': False, 'itemdoubleclick': False})
    figure.update_layout(margin={'t': 44, 'r': 24})
    figure.update_xaxes(title=title, rangemode='tozero', tickformat='.0%' if percent else ',d')
    if percent:
        figure.update_xaxes(range=[0, 1], dtick=.25)
    figure.update_yaxes(categoryorder='array', categoryarray=names[::-1], showgrid=False)
    return figure


def clickable(figure, key, opened, alt):
    """A chart that calls ``opened`` with the customdata of the bar that was clicked."""
    def select():
        if points := st.session_state[key].selection.points:
            opened(points[0]['customdata'])

    st.plotly_chart(figure, key=key, on_select=select, selection_mode='points', config={'displayModeBar': False}, alt=alt)


def count(number, noun):
    return f'{number:,} {noun}' + ('' if number == 1 else 's')


def listed(names):
    return ' and '.join(filter(None, (', '.join(names[:-1]), names[-1])))


def render(run, prefix, open_panels, open_judges, open_weak, open_area):
    """``open_panels`` and ``open_judges`` take a name for the list and the IDs in it."""
    data, edges = run['inputs'], run['result']['edges']
    if not edges:
        st.info('This draft has no panels, so there is nothing to show yet.')
        return
    tables = st.segmented_control('Show as', ('Charts', 'Tables'), default='Charts', required=True, key=prefix + ':show',
                                  persist_state='session', label_visibility='collapsed') == 'Tables'
    colors = palette()
    left, right = st.columns(2, gap='small')
    with left, st.container(border=True, gap='small', height='stretch', key='prism_matching_statistics_load'):
        load_section(data, edges, prefix, colors, tables, open_judges)
    with right, st.container(border=True, gap='small', height='stretch', key='prism_matching_statistics_capacity'):
        capacity_section(data, edges, prefix, colors, tables, open_judges)
    left, right = st.columns(2, gap='small')
    with left, st.container(border=True, gap='small', height='stretch', key='prism_matching_statistics_fit'):
        fit_section(data, edges, prefix, colors, tables, open_panels, open_weak)
    with right, st.container(border=True, gap='small', height='stretch', key='prism_matching_statistics_area'):
        area_section(data, edges, prefix, open_area)


def load_section(data, edges, prefix, colors, tables, open_judges):
    st.subheader('Is the work shared evenly?', anchor=False)
    loads = {row['Judge ID']: row for row in model.workloads(data, edges)}
    roles = {row['judge_id']: model.judge_roles(row, data['settings']) for row in data['judges']}
    kind = st.segmented_control('Judge type', (ALL_JUDGES, *model.required_roles(data['settings'])), default=ALL_JUDGES, required=True,
                                key=prefix + ':type', persist_state='session', label_visibility='collapsed')
    chosen = {key: row for key, row in loads.items() if kind == ALL_JUDGES or kind in roles[key]}
    if not chosen:
        st.caption('No judges of this type.')
        return
    maximum = {row['judge_id']: model.limits(row, data['settings'])[1] for row in data['judges']}
    full = sum(row['Assigned'] >= maximum[key] for key, row in chosen.items())
    average = sum(row['Assigned'] for row in chosen.values()) / len(chosen)
    st.markdown(f'**{full:,} of {count(len(chosen), "judge")} {"is" if full == 1 else "are"} at their maximum.** '
                f'The average is {average:.1f} panels.')
    counts = statistics.load_distribution(chosen.values())
    if tables:
        st.dataframe([{'Panels': panels, 'Judges': judges} for panels, judges in counts.items()], hide_index=True, width='stretch')
        return

    def opened(panels):
        who = 'Judges' if kind == ALL_JUDGES else f'{kind} judges'
        open_judges(f'{who} with {count(panels, "panel")}', [key for key, row in chosen.items() if row['Assigned'] == panels])

    clickable(load_chart(counts, (data['settings']['minimum'], data['settings']['maximum']), colors), f'{prefix}:load:{kind}', opened,
              'Number of judges by panels assigned')
    own = any(row[field] is not None for row in data['judges'] for field in ('min_assignments', 'max_assignments'))
    st.caption('Select a bar to see its judges.' + (' The lines show the default limits; some judges have their own.' if own else ''))


def capacity_section(data, edges, prefix, colors, tables, open_judges):
    st.subheader('Which judges have room for more?', anchor=False)
    rows = statistics.spare_capacity(data, edges)
    required = [row for row in rows if row['type'] != statistics.ADDITIONAL_ONLY]
    if required:
        least = min(row['left'] for row in required)
        names = [row['type'] for row in required if row['left'] == least]
        st.markdown(f'**{listed(names)} judges have the least room: {count(least, "place")} left{" each" if len(names) > 1 else ""}.**')
    if tables:
        st.dataframe([{'Judge type': row['type'], 'Judges': row['judges'], 'Required seats': row['required'],
                       'Additional seats': row['additional'], 'Places left': row['left']} for row in rows], hide_index=True, width='stretch')
    else:
        parts = (('Required seats', 'required', 'main'), ('Additional seats', 'additional', 'light'), ('Places left', 'left', 'left'))
        series = [(name, colors[color], [row[field] for row in rows],
                   [f'<b>{row["type"]}</b> · {count(row["judges"], "judge")}<br>{name}: {row[field]:,}' for row in rows])
                  for name, field, color in parts]

        def opened(point):
            row = rows[point[0]]
            if parts[point[1]][1] == 'left':
                open_judges(f'{row["type"]} judges with places left', row['free_ids'])
            else:
                open_judges(f'{row["type"]} judges', row['ids'])

        clickable(stacked_chart([row['type'] for row in rows], series, colors, 'Places'), prefix + ':capacity', opened,
                  'Required seats, additional seats and places left by judge type')
    both = any(len(model.judge_roles(row, data['settings'])) > 1 for row in data['judges'])
    st.caption(('' if tables else 'Select a bar to see its judges. ') + 'An additional seat can be given up to make room for a required one.'
               + (' Judges with two types count under both.' if both else ''))


def fit_section(data, edges, prefix, colors, tables, open_panels, open_weak):
    threshold = data['settings']['threshold']
    st.subheader('How well are judges matched with startups?', anchor=False)
    rows = statistics.fit_by_type(data, edges)
    bands = [name for name, *_ in statistics.fit_bands(threshold)]
    required = [row for row in rows if row['type'] != 'Additional']
    weak, seats = sum(len(row['bands'][bands[-1]]) for row in required), sum(row['seats'] for row in required)
    if seats:
        st.markdown(f'**{weak:,} of {count(seats, "required seat")} {"is a weak match" if weak == 1 else "are weak matches"} (below {threshold}).**'
                    if weak else f'**All {count(seats, "required seat")} are suitable matches ({threshold} or above).**')
    if tables:
        st.dataframe([{'Judge type': row['type'], 'Average match score': round(row['average'], 1),
                       **{name: len(row['bands'][name]) for name in bands}} for row in rows], hide_index=True, width='stretch')
    else:
        shades = [colors['main'], *([colors['light']] if len(bands) == 3 else []), colors['low']]
        series = [(name, shade, [len(row['bands'][name]) for row in rows],
                   [f'<b>{row["type"]}</b> · average match score {row["average"]:.0f}<br>{name}: {count(len(row["bands"][name]), "seat")} '
                    f'({len(row["bands"][name]) / row["seats"]:.1%})' for row in rows]) for name, shade in zip(bands, shades)]

        def opened(point):
            row, name = rows[point[0]], bands[point[1]]
            open_panels(f'{row["type"]} seats with match score {name[0].lower() + name[1:]}', row['bands'][name])

        clickable(stacked_chart([row['type'] for row in rows], series, colors, 'Share of seats', percent=True), prefix + ':fit',
                  opened, 'Share of seats in each match score band by judge type')
        st.caption('Select a bar to see its panels.')
    if weak:
        st.button('Review weak matches', icon=':material/arrow_forward:', type='tertiary', key=prefix + ':weak', on_click=open_weak)


def area_section(data, edges, prefix, open_area):
    st.subheader('Which focus areas have weaker matches?', anchor=False)
    rows = statistics.fit_by_area(data, edges)
    rated = [row for row in rows if row['average'] is not None]
    if rated:
        st.markdown(f'**{rated[0]["area"]} has the lowest average match score: {rated[0]["average"]:.1f}.**'
                    if rated[0]['average'] < rated[-1]['average'] else f'**Every focus area has the same average match score: {rated[0]["average"]:.1f}.**')

    def open_row(index):
        open_area(rows[index]['area'])
        st.rerun()

    readonly_table([{'name': row['area'], 'startups': row['startups'], 'average': row['average'] or 0, 'weak': row['weak'],
                     '_display': {'average': '—' if row['average'] is None else f'{row["average"]:.1f}'}} for row in rows],
                   {'Primary focus area': 'name', 'Startups': 'startups', 'Average match score': 'average', 'Weak matches': 'weak'},
                   key=prefix + ':area', label='Match score by focus area', on_row_open=open_row)
    st.caption('Required seats only, lowest average first. Select a row to see its panels.')
