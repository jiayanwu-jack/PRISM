"""Compare the AI totals with the human investment scores."""
from collections import Counter
from math import atanh, sqrt, tanh

from prism.deck_rubric import DIMENSIONS
from prism.deck_scores import file_key, money, score_name
from prism.deck_settings import DEFAULTS, MIN_STARTUPS
from prism.deck_startups import NOT_LINKED

MIN_DECKS = MIN_STARTUPS
EARLY_DECKS = 20
STRONG = .7  # A common rule of thumb for a strong correlation.
USEFUL = .3  # With hundreds of decks even a tiny correlation is clearly above chance, yet says nothing useful.
LARGE = 100  # From here a place such as 34th is false precision, so positions are shown as bands.


def decks(rows):
    """Completed evaluations grouped by startup, or by file name until a deck is linked; newest first within each.

    ``conflict`` marks one file name used by different PDF files, where a human score is ambiguous. Files linked to
    the same startup are versions of its deck, so the newest one counts.
    """
    grouped = {}
    for row in sorted(rows, key=lambda row: row['finished_at'], reverse=True):
        grouped.setdefault(deck_key(row), []).append(row)
    return {key: {'key': key, 'file_name': items[0]['file_name'], 'startup': items[0]['result']['venture_name'],
                  'category': items[0]['category'], 'startup_id': startup_id(items[0]), 'evaluations': items,
                  'conflict': not startup_id(items[0]) and len({item['file_sha256'] for item in items}) > 1}
            for key, items in grouped.items()}


def startup_id(row):
    key = row.get('startup_id', '')
    return '' if key == NOT_LINKED else key


def deck_key(row):
    return file_key(score_name(startup_id(row)) if startup_id(row) else row['file_name'])


def aliases(grouped):
    """The deck key for each file name of a linked deck, or None when the name belongs to several decks."""
    found = {}
    for key, deck in grouped.items():
        for name in {file_key(row['file_name']) for row in deck['evaluations']}:
            found[name] = None if name in found else key
    return {name: key for name, key in found.items() if name != key}


def models(grouped):
    return sorted({(row['provider'], row['model']) for deck in grouped.values() for row in deck['evaluations']})


def ranks(values):
    """Rank 1 is the highest value. Tied decks share the average of their ranks."""
    from scipy.stats import rankdata  # Slow to load, so only Analytics waits for it.
    return [float(rank) for rank in rankdata([-value for value in values])]


def compare(grouped, scores, model, category, currency=DEFAULTS['currency']):
    """Decks in ``category`` with both scores, using each one's latest result from ``model``, and the decks left out."""
    pairs, unscored, conflicts = [], [], []
    for key, deck in grouped.items():
        row = next((row for row in deck['evaluations']
                    if (row['provider'], row['model']) == model and row['category'] == category), None)
        if row is None:
            continue
        if deck['conflict']:
            conflicts.append(deck['file_name'])
        elif key not in scores:
            unscored.append(deck['file_name'])
        else:
            levels = row['result']['scores']
            pairs.append({'id': row['id'], 'startup_id': deck['startup_id'], 'name': row['file_name'], 'startup': row['result']['venture_name'],
                          'kth': row['result']['total'], 'manual': scores[key]['score'],
                          'manual_text': money(scores[key]['score'], currency),
                          **{code: levels[code]['level'] for code in DIMENSIONS},
                          'no_evidence': [code for code in DIMENSIONS if levels[code]['no_evidence']]})
    if pairs:
        for field in ('kth', 'manual'):
            for pair, rank in zip(pairs, ranks([pair[field] for pair in pairs])):
                pair[field + '_rank'] = rank
        for pair in pairs:
            # Positive: the investor ranks the deck higher than the AI total does.
            pair['gap'] = pair['kth_rank'] - pair['manual_rank']
    return sorted(pairs, key=lambda pair: (pair['kth_rank'], pair['name'].casefold())), sorted(unscored), sorted(conflicts)


def correlation(first, second, method='spearman'):
    """The coefficient with its approximate 95% range, or None when it cannot be calculated.

    The range uses the Fisher transformation, with the Bonett-Wright error for rank correlation.
    """
    count = len(first)
    if count < MIN_DECKS or len(set(first)) < 2 or len(set(second)) < 2:
        return None
    from scipy.stats import pearsonr, spearmanr
    value = float((spearmanr if method == 'spearman' else pearsonr)(first, second).statistic)
    if abs(value) > 1 - 1e-9:
        return {'value': float(round(value)), 'low': None, 'high': None}
    error = sqrt((1 + value ** 2 / 2 if method == 'spearman' else 1) / (count - 3))
    return {'value': value, 'low': tanh(atanh(value) - 1.96 * error), 'high': tanh(atanh(value) + 1.96 * error)}


def link(result):
    """1 when the correlation is clearly positive, -1 when clearly negative, 0 when it is tiny or could be chance."""
    return above_chance(result) if abs(result['value']) >= USEFUL else 0


def above_chance(result):
    """The sign of a correlation whose whole range is on one side of 0; otherwise 0."""
    low, high = (result['value'] if result[end] is None else result[end] for end in ('low', 'high'))
    return int(low > 0) - int(high < 0)


def verdict(result):
    """The overall agreement in plain words: a label, its badge colour and one sentence."""
    if result is None:
        return 'Cannot be compared', 'gray', 'Every startup has the same score on one side, so there is no ranking to compare.'
    direction = link(result)
    if direction == 0 and above_chance(result):
        return 'Very little agreement', 'orange', 'The two scores are linked, but too weakly for one to say much about the other.'
    if direction < 0:
        return 'Opposite views', 'red', 'Startups with higher AI scores tend to get lower human scores.'
    if direction == 0:
        return 'No clear agreement', 'orange', 'Any match between the two scores could still be down to chance.'
    if result['value'] >= STRONG:
        return 'Strong agreement', 'green', 'Startups with higher AI scores usually get higher human scores.'
    return 'Some agreement', 'blue', 'Startups with higher AI scores tend to get higher human scores, with exceptions.'


def area_label(result):
    """The link between one AI area and the human score: a label and its badge colour, as strict as ``verdict``."""
    if result is None:
        return 'All scores equal', 'gray'
    direction = link(result)
    if direction < 0:
        return 'Opposite link', 'orange'
    if direction == 0:
        return 'No clear link', 'gray'
    return ('Strong link', 'green') if result['value'] >= STRONG else ('Some link', 'blue')


def place(pairs, pair, field):
    """A position in words, such as ``3rd`` or ``joint 12th``."""
    number = 1 + sum(other[field] > pair[field] for other in pairs)
    joint = sum(other[field] == pair[field] for other in pairs) > 1
    ending = 'th' if 10 <= number % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th')
    return f'{"joint " if joint else ""}{number}{ending}'


def position(pairs, pair, field):
    """A place for a small group; for a large one a band, because a few points can move a startup many places."""
    if len(pairs) < LARGE:
        return place(pairs, pair, field)
    share = pair[field + '_rank'] / len(pairs)
    return next((name for limit, name in ((.05, 'top 5%'), (.1, 'top 10%'), (.25, 'top 25%'), (.5, 'upper half'),
                                          (.75, 'lower half'), (.9, 'bottom 25%'), (.95, 'bottom 10%')) if share <= limit), 'bottom 5%')


def disagreements(pairs, size=3):
    """The largest ranking differences each way: the human score ranks higher, then the AI score ranks higher."""
    ordered = sorted(pairs, key=lambda pair: (-abs(pair['gap']), pair['kth_rank'], pair['name'].casefold()))
    return [pair for pair in ordered if pair['gap'] > 0][:size], [pair for pair in ordered if pair['gap'] < 0][:size]


def same_order(pairs):
    """Share of deck pairs that both scores put in the same order, ignoring ties; 0.5 is expected by chance."""
    same = different = 0
    for index, first in enumerate(pairs):
        for second in pairs[index + 1:]:
            direction = (first['kth'] - second['kth']) * (first['manual'] - second['manual'])
            same += direction > 0
            different += direction < 0
    return same / (same + different) if same + different else None


def top_lists(pairs, size):
    """Each score's top ``size`` in order, marking the decks in both. Decks tied at the cut-off all stay, so a list can be longer."""
    lists, places = {}, {}
    for field in ('kth', 'manual'):
        values = sorted((pair[field] for pair in pairs), reverse=True)
        first, shared = {value: values.index(value) + 1 for value in set(values)}, Counter(values)
        places[field] = {value: (place, f'{place} =' if shared[value] > 1 else str(place)) for value, place in first.items()}
        lists[field] = sorted((pair for pair in pairs if first[pair[field]] <= size),
                              key=lambda pair: (-pair[field], (pair['startup'] or pair['name']).casefold()))
    both = {pair['id'] for pair in lists['kth']} & {pair['id'] for pair in lists['manual']}
    for field, listed in lists.items():
        lists[field] = [{**pair, 'both': pair['id'] in both,
                         **{f'{name}_place': places[name][pair[name]][0] for name in places},
                         **{f'{name}_place_text': places[name][pair[name]][1] for name in places}} for pair in listed]
    return {**lists, 'both': len(both), 'expected': len(lists['kth']) * len(lists['manual']) / len(pairs)}


def dimension_correlations(pairs):
    manual = [pair['manual'] for pair in pairs]
    return {code: correlation([pair[code] for pair in pairs], manual) for code in DIMENSIONS}
