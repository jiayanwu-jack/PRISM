"""Database-backed coordination shared by every replica and browser session."""
from datetime import datetime, timezone
import json
import uuid

from sqlalchemy import Column, Index, Integer, MetaData, String, Table, Text, event as db_event, insert, update

metadata = MetaData()
mutexes = Table('prism_mutexes', metadata, Column('id', String(40), primary_key=True),
                Column('counter', Integer, nullable=False, default=0))
audit = Table('prism_audit', metadata, Column('id', String(36), primary_key=True),
    Column('actor', String(320), nullable=False), Column('event', String(100), nullable=False),
    Column('detail', Text, nullable=False), Column('created_at', String(40), nullable=False))
Index('ix_prism_audit_created_at', audit.c.created_at)


def initialise(engine):
    from sqlalchemy.exc import IntegrityError
    metadata.create_all(engine)
    for index in audit.indexes:
        index.create(engine, checkfirst=True)
    for key in ('outreach', 'templates', 'feedback'):
        try:
            with engine.begin() as conn:
                conn.execute(insert(mutexes).values(id=key, counter=0))
        except IntegrityError:
            pass


def lock(conn, key):
    if conn.execute(update(mutexes).where(mutexes.c.id == key).values(counter=mutexes.c.counter + 1)).rowcount != 1:
        raise ValueError('The shared database needs initialisation before PRISM can be used.')


def log(conn, actor, event, detail, *, entry_id=None, at=None):
    conn.execute(insert(audit).values(id=entry_id or str(uuid.uuid4()), actor=actor, event=event,
        detail=json.dumps(detail, ensure_ascii=False, default=str), created_at=stamp(at or datetime.now(timezone.utc))))


RECORD_SAVED = 'Record saved'


def _saves(conn):
    """Saves waiting for one summary entry; a rolled-back transaction leaves none behind."""
    transaction = conn.get_transaction()
    saves = conn.info.get('prism:saves')
    if saves is None or saves['transaction'] is not transaction:
        saves = conn.info['prism:saves'] = {'transaction': transaction, 'event': RECORD_SAVED, 'automated': False, 'groups': {}}
    return saves


def describe_saves(conn, event, *, automated=False):
    """Name the operation that the current transaction's saves belong to."""
    _saves(conn).update(event=event, automated=automated)


def log_save(conn, actor, workspace, table, identifier, changes=()):
    """Add a record and its (field, before, after) changes to its transaction's summary.

    The engine needs summarise_saves.
    """
    group = _saves(conn)['groups'].setdefault((actor, workspace), {'records': {}, 'changes': {}})
    group['records'].setdefault(table, {})[identifier] = None
    for field, before, after in changes:
        group['changes'].setdefault(field, {}).setdefault((before, after), set()).add(identifier)


def _summarise_changes(changes):
    """Keep the values when a field changed in a few ways; otherwise only count its records."""
    rows = []
    for field, transitions in changes.items():
        if len(transitions) > 5:
            rows.append({'field': field, 'count': len(set().union(*transitions.values()))})
            continue
        rows.extend({'field': field, 'before': before, 'after': after, 'count': len(identifiers)}
                    for (before, after), identifiers in transitions.items())
    return rows


def summarise_saves(engine):
    """Write one entry per user and workspace as each transaction commits."""
    @db_event.listens_for(engine, 'commit')
    def write(conn):
        saves = conn.info.pop('prism:saves', None)
        if saves is None or saves['transaction'] is not conn.get_transaction():
            return
        for (actor, workspace), group in saves['groups'].items():
            log(conn, actor, saves['event'], {'workspace': workspace,
                **({'applied_by': 'PRISM'} if saves['automated'] else {}),
                'records': {table: list(identifiers) for table, identifiers in group['records'].items()},
                'changes': _summarise_changes(group['changes'])})


def record_session(engine):
    """One verified session event, without exposing identity in the app header."""
    import streamlit as st
    from prism.access import actor, auth_required
    if not auth_required():
        return
    email = actor()
    if st.session_state.get('prism:session_recorded') == email:
        return
    with engine.begin() as conn:
        log(conn, email, 'Session started', {})
    st.session_state['prism:session_recorded'] = email


def stamp(value):
    if value is None or str(value) in {'NaT', 'None', ''}:
        return ''
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()
