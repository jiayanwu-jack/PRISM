"""Serialised schema setup; safe when multiple cloud replicas start together."""
from contextlib import contextmanager
from importlib import import_module
from importlib.util import find_spec

from sqlalchemy import text


@contextmanager
def schema_lock(engine):
    if engine.dialect.name == 'postgresql':
        with engine.begin() as conn:
            conn.execute(text('SELECT pg_advisory_xact_lock(782634812)'))
            yield
    else:
        yield


def create_organiser_tables(engine):
    """Create the Matching and Deck evaluation tables, which those pages otherwise create when first opened.

    A database export that contains them can only be restored once they exist. Recruitment-only
    releases ship without these modules.
    """
    for name in ('prism.matching_store', 'prism.deck_evaluation', 'prism.deck_scores', 'prism.deck_settings'):
        if find_spec(name):
            module = import_module(name)
            getattr(module, 'create_tables', module.metadata.create_all)(engine)
