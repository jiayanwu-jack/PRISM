"""What a matching draft looks like as a whole: workloads, spare capacity and fit. Nothing here changes a draft."""
from collections import Counter

from prism import matching as model

ADDITIONAL_ONLY = 'Additional only'


def load_distribution(loads):
    """How many judges have each number of panels, including numbers in between that no judge has."""
    counts = Counter(row['Assigned'] for row in loads)
    return {panels: counts[panels] for panels in range(min(counts), max(counts) + 1)} if counts else {}


def spare_capacity(data, edges):
    """Places used and left for each judge type. A judge who can fill two types of seat counts under both."""
    required = Counter(edge['judge_id'] for edge in edges if edge['assignment_type'] == 'MANDATORY')
    additional = Counter(edge['judge_id'] for edge in edges if edge['assignment_type'] != 'MANDATORY')
    groups = {role: {} for role in model.required_roles(data['settings'])} | {ADDITIONAL_ONLY: {}}
    for judge in data['judges']:
        key = judge['judge_id']
        left = max(0, model.limits(judge, data['settings'])[1] - required[key] - additional[key])
        for role in model.judge_roles(judge, data['settings']) or [ADDITIONAL_ONLY]:
            groups[role][key] = left
    return [{'type': role, 'judges': len(left), 'required': sum(required[key] for key in left),
             'additional': sum(additional[key] for key in left), 'left': sum(left.values()),
             'ids': list(left), 'free_ids': [key for key, places in left.items() if places]}
            for role, left in groups.items() if left or role != ADDITIONAL_ONLY]


def fit_bands(threshold):
    """(name, lowest score, score it stays under), best first; they match the fit dots in Panels."""
    high = max(75, threshold)
    middle = [(f'{threshold} to {high - 1}', threshold, high)] if threshold < high else []
    return [(f'{high} and above', high, float('inf')), *middle, (f'Below {threshold}', float('-inf'), threshold)]


def fit_by_type(data, edges):
    """Seats in each fit band for every judge type, with the startups they belong to."""
    rows = []
    for role in (*model.required_roles(data['settings']), 'Additional'):
        seats = [edge for edge in edges if ('Additional' if edge['assignment_type'] == 'ADDITIONAL' else edge['panel_role']) == role]
        if seats:
            rows.append({'type': role, 'seats': len(seats), 'average': sum(edge['total_score'] for edge in seats) / len(seats),
                         'bands': {name: [edge['startup_id'] for edge in seats if low <= edge['total_score'] < high]
                                   for name, low, high in fit_bands(data['settings']['threshold'])}})
    return rows


def fit_by_area(data, edges):
    """Average fit of required seats for each primary focus area, lowest first."""
    area = {row['startup_id']: row['primary_focus_area'] for row in data['startups']}
    startups, scores = Counter(area.values()), {code: [] for code in area.values()}
    for edge in edges:
        if edge['assignment_type'] == 'MANDATORY':
            scores[area[edge['startup_id']]].append(edge['total_score'])
    rows = [{'area': model.AREAS.get(code, code), 'startups': startups[code],
             'average': sum(found) / len(found) if found else None,
             'weak': sum(score < data['settings']['threshold'] for score in found)} for code, found in scores.items()]
    return sorted(rows, key=lambda row: (row['average'] is None, row['average'] or 0, row['area']))
