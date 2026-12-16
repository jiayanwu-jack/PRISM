"""Human scores for pitch decks: the judge panel's average investment, kept by startup ID or deck file name."""
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
import re
import unicodedata

from sqlalchemy import Column, Integer, MetaData, String, Table, delete, func, insert, select

from prism.deck_settings import DEFAULTS, DeckSettings

MAX_SCORE, CURRENCY = DEFAULTS['max_score'], DEFAULTS['currency']
MAX_ROWS = 5_000
FILE_HEADINGS = ('file name', 'filename', 'deck', 'deck file name', 'pitch deck')
SCORE_HEADINGS = ('human score', 'manual score',  # The second is its earlier name.
                   'average score', 'average', 'score', 'investment', 'amount')
ID_HEADINGS = ('startup id', 'participation id', 'application id', 'project id')
AMOUNT = re.compile(r'(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?')
THOUSANDS = re.compile(r'[1-9]\d{0,2}\.\d{3}')  # 250.000 may mean 250 or 250,000.
STARTUP = 'startup:'  # Starts the key of a score saved for a startup ID. File names cannot contain a colon.

metadata = MetaData()
manual_scores = Table('prism_deck_manual_scores', metadata,
                      Column('file_key', String(255), primary_key=True),
                      Column('file_name', String(255), nullable=False),
                      Column('score', Integer, nullable=False),
                      Column('actor', String(320), nullable=False),
                      Column('updated_at', String(40), nullable=False))


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def file_key(name):
    """Match a deck by its file name, ignoring capitals, repeated spaces and the .pdf ending."""
    name = ' '.join(unicodedata.normalize('NFC', str(name)).casefold().split())
    return name.removesuffix('.pdf').strip()[-255:]


def money(value, currency=CURRENCY):
    return f'{currency}{" " if currency[-1].isalpha() else ""}{value:,}'


def score_heading(currency=CURRENCY):
    return f'Human score ({currency})'


def money_display(field, value, currency=CURRENCY):
    """Shared table cells that show an amount but sort by its number."""
    return {'_display': {} if value is None else {field: money(value, currency)}}


def parse_score(value, limit=MAX_SCORE, currency=CURRENCY):
    """An amount such as ``250000``, ``$250,000`` or an average of ``233333.33``, rounded to a whole number; None when blank."""
    value = str(value).strip()
    if not value:
        return None
    symbol = next((symbol for symbol in (currency, '$') if value.casefold().startswith(symbol.casefold())), '')
    value = value[len(symbol):].strip()
    if THOUSANDS.fullmatch(value):
        raise ValueError('This amount is unclear. Write 250000 for 250 thousand, or 250 for 250.')
    match = AMOUNT.fullmatch(value)
    amount = Decimal(match[1].replace(',', '') + (match[2] or '')) if match else -1
    if not 0 <= amount <= limit:
        raise ValueError(f'Enter an amount from {money(0, currency)} to {money(limit, currency)}.')
    return int(amount.quantize(Decimal(1), ROUND_HALF_UP))


class ManualScores:
    def __init__(self, engine):
        self.engine = engine
        metadata.create_all(engine)
        self.settings = DeckSettings(engine)

    def all(self):
        with self.engine.connect() as conn:
            return {row['file_key']: dict(row) for row in conn.execute(select(manual_scores)).mappings()}

    def above(self, limit):
        """How many saved scores are higher than ``limit``."""
        with self.engine.connect() as conn:
            return conn.scalar(select(func.count()).where(manual_scores.c.score > limit))

    def save(self, changes, actor):
        """Save ``{file name: score}``; a score of None clears it. All changes are saved, or none."""
        settings = self.settings.load()
        limit, currency, rows = settings['max_score'], settings['currency'], {}
        for name, score in changes.items():
            if not file_key(name):
                raise ValueError('Each human score needs a deck file name.')
            if score is not None and (type(score) is not int or not 0 <= score <= limit):
                raise ValueError(f'Enter a whole amount from {money(0, currency)} to {money(limit, currency)}.')
            rows[file_key(name)] = (str(name).strip()[-255:], score)
        now = timestamp()
        with self.engine.begin() as conn:
            for key, (name, score) in rows.items():
                conn.execute(delete(manual_scores).where(manual_scores.c.file_key == key))
                if score is not None:
                    conn.execute(insert(manual_scores).values(file_key=key, file_name=name, score=score, actor=actor,
                                                              updated_at=now))


def score_name(startup_id):
    """The name a startup's score is saved under."""
    return STARTUP + startup_id


def display_name(name):
    return 'Startup ID ' + name.removeprefix(STARTUP) if name.startswith(STARTUP) else name


def by_deck(saved, aliases):
    """Scores by deck key. A linked deck's score may still be saved under its file name; a score for its ID comes first."""
    found = {}
    for key, row in saved.items():
        target = aliases.get(key) or key
        if target == key or target not in saved:
            found[target] = row
    return found


def with_aliases(changes, aliases):
    """Clear a linked deck's older score under its file name whenever its score changes."""
    changed = {file_key(name) for name in changes}
    return {**{key: None for key, target in aliases.items() if target in changed}, **changes}


def _column(frame, names, currency=CURRENCY):
    symbol = re.compile(rf'\s*\((?:\$|{re.escape(currency.casefold())})\)$')
    headings = {symbol.sub('', ' '.join(str(column).split()).casefold()): column for column in reversed(frame.columns)}
    return next((frame[headings[name]] for name in names if name in headings), None)


def preview_import(frame, saved, deck_keys, aliases=None, *, limit=MAX_SCORE, currency=CURRENCY):
    """Check an uploaded table against the saved scores.

    ``saved`` and ``deck_keys`` use deck keys. ``aliases`` gives the deck key for each file name of a linked deck, or
    None when several startups use that file name. Returns the changes to save, and one row per file row describing
    what will happen to it.
    """
    aliases = aliases or {}
    if len(frame) > MAX_ROWS:
        raise ValueError(f'Import up to {MAX_ROWS:,} rows at a time.')
    names, ids, values = (_column(frame, headings, currency) for headings in (FILE_HEADINGS, ID_HEADINGS, SCORE_HEADINGS))
    if names is None and ids is None:
        raise ValueError('Add a column named "Startup ID" or "File name" in the first row.')
    if values is None:
        raise ValueError('Add a column named "Human score" in the first row.')
    blank = [''] * len(frame)
    rows, amounts = [], {}
    for number, cells in enumerate(zip(blank if ids is None else ids, blank if names is None else names, values), 2):
        startup_id, name, value = (str(text).strip() for text in cells)
        if not startup_id and not name and not value:
            continue
        target = score_name(startup_id) if startup_id else name
        key = file_key(target)
        row = {'row': number, 'name': name, 'startup_id': startup_id, 'target': target, 'key': aliases.get(key) or key,
               'value': value, 'score': None, 'problem': ''}
        try:
            if not row['key']:
                raise ValueError('The file name is missing.' if ids is None else 'The startup ID or file name is missing.')
            row['score'] = parse_score(value, limit, currency)
            if row['score'] is not None and aliases.get(key, key) is None:
                raise ValueError('Several startups use this file name. Give the startup ID instead.')
        except ValueError as exc:
            row['problem'] = str(exc)
        if row['score'] is not None:
            amounts.setdefault(row['key'], set()).add(row['score'])
        rows.append(row)
    changes = {}
    for row in rows:
        if row['score'] is not None and not row['problem'] and len(amounts[row['key']]) > 1:
            row['problem'] = 'This startup or file name appears more than once with different scores.'
        old = saved.get(row['key'], {}).get('score')
        if row['problem']:
            row['result'] = 'Not imported'
            continue
        if row['score'] is None:
            row['result'] = 'Blank, skipped'
        elif old == row['score']:
            row['result'] = 'Unchanged'
        else:
            row['result'] = 'New' if old is None else f'Changed from {money(old, currency)}'
            # A linked deck's score belongs to its startup, whichever way the file names it.
            changes[row['target'] if file_key(row['target']) == row['key'] else row['key']] = row['score']
        if row['score'] is not None and row['key'] not in deck_keys:
            row['problem'] = 'No deck for this startup or file name has been evaluated yet. The score will be linked once it is.'
    return changes, rows
