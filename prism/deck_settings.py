"""The organiser's settings for Deck evaluation, shared by everyone who uses this PRISM database."""
from datetime import datetime, timezone
import unicodedata

from sqlalchemy import JSON, Column, Integer, MetaData, String, Table, insert, select, update

MAX_WORKERS = 8
MAX_AMOUNT = 1_000_000_000
MAX_TOP = 1000
MIN_STARTUPS = 5  # Below this a correlation says almost nothing.
DEFAULTS = {
    'model': ['DeepSeek', 'deepseek-flash'],  # Selected first for each upload.
    'workers': 4,  # Decks scored at the same time.
    'auto_resume': True,  # Continue waiting decks after PRISM was closed.
    'max_score': 1_000_000,  # The highest human score accepted.
    'currency': '$',
    'top_sizes': [10, 50, 100],
    'min_startups': MIN_STARTUPS,
}

metadata = MetaData()
deck_settings = Table('prism_deck_settings', metadata,
                      Column('id', String(16), primary_key=True),
                      Column('revision', Integer, nullable=False),
                      Column('data', JSON, nullable=False),
                      Column('actor', String(320), nullable=False),
                      Column('updated_at', String(40), nullable=False))


def _whole(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{label}: enter a whole number from {low:,} to {high:,}.')


def validate(values):
    """Check every setting and return them in their saved form."""
    values = {name: values[name] for name in DEFAULTS}
    model = [str(part).strip() for part in values['model']]
    if len(model) != 2 or not all(model):
        raise ValueError('Choose a default model.')
    _whole(values['workers'], 1, MAX_WORKERS, 'Decks scored at once')
    if type(values['auto_resume']) is not bool:
        raise ValueError('Choose what happens to waiting decks when PRISM reopens.')
    _whole(values['max_score'], 1, MAX_AMOUNT, 'Highest amount allowed')
    currency = str(values['currency']).strip()
    if not 1 <= len(currency) <= 5 or not all(char.isalpha() or unicodedata.category(char) == 'Sc' for char in currency):
        raise ValueError('Currency symbol: use 1 to 5 letters or symbols, such as $, S$, € or RM.')
    sizes = [size for size in values['top_sizes'] if size is not None]
    for size in sizes:
        _whole(size, 1, MAX_TOP, 'Top lists')
    if not 1 <= len(sizes) <= 3 or len(set(sizes)) < len(sizes):
        raise ValueError('Top lists: enter one to three different sizes.')
    _whole(values['min_startups'], MIN_STARTUPS, MAX_TOP, 'Startups needed before comparing')
    return {**values, 'model': model, 'currency': currency, 'top_sizes': sorted(sizes)}


class DeckSettings:
    def __init__(self, engine):
        self.engine = engine
        metadata.create_all(engine)

    def record(self):
        """The settings in use, with ``revision`` 0 until they are first saved."""
        with self.engine.connect() as conn:
            row = conn.execute(select(deck_settings)).mappings().first()
        saved = {name: value for name, value in (row['data'] if row else {}).items() if name in DEFAULTS}
        return {'data': {**DEFAULTS, **saved}, 'revision': row['revision'] if row else 0,
                'actor': row['actor'] if row else '', 'updated_at': row['updated_at'] if row else ''}

    def load(self):
        return self.record()['data']

    def save(self, values, actor, revision):
        """Replace the settings, unless someone saved newer ones after ``revision`` was read."""
        row = {'data': validate(values), 'actor': actor, 'updated_at': datetime.now(timezone.utc).isoformat(),
               'revision': revision + 1}
        with self.engine.begin() as conn:
            if conn.scalar(select(deck_settings.c.revision)) is None:
                conn.execute(insert(deck_settings).values(id='default', **row))
            elif not conn.execute(update(deck_settings).where(deck_settings.c.revision == revision).values(**row)).rowcount:
                raise ValueError('These settings were changed elsewhere meanwhile. Check the latest values, then save again.')
