"""Initialise API database objects with the PRISM schema owner's connection."""

import os

from sqlalchemy import MetaData, and_, case, create_engine, func, select

from outreach.database import contacts
from prism import api_keys, user_access
from prism.schema import schema_lock
from prism.testing import is_test_instance
from sourcing.config import AUDIENCES
from sourcing.outreach_sync import QUEUES


def initialise(engine):
    postgres = engine.dialect.name == 'postgresql'
    if not postgres:
        engine.update_execution_options(schema_translate_map={api_keys.SCHEMA: None})
    with schema_lock(engine), engine.begin() as conn:
        source = target = ''
        contact_table = contacts
        if postgres:
            existing = conn.exec_driver_sql('SELECT current_schema()').scalar_one()
            source = conn.dialect.identifier_preparer.quote_schema(existing) + '.'
            target = api_keys.SCHEMA + '.'
            contact_table = contacts.to_metadata(MetaData(), schema=existing)
            conn.exec_driver_sql(f'CREATE SCHEMA IF NOT EXISTS {api_keys.SCHEMA}')
        api_keys.metadata.create_all(conn)
        create_view = 'CREATE OR REPLACE VIEW' if postgres else 'CREATE VIEW IF NOT EXISTS'

        def field(name):
            return f"(payload::jsonb ->> '{name}')" if postgres else f"json_extract(payload, '$.{name}')"

        conn.exec_driver_sql(f'''{create_view} {target}prism_api_candidate_projection AS
            SELECT id, workspace, {field('name')} AS name, {field('organization')} AS organization,
                   {field('title')} AS role, updated_at
            FROM {source}sourcing_candidates WHERE coalesce({field('deleted_at')}, '') = '' ''')
        conn.exec_driver_sql(f'''{create_view} {target}prism_api_access_policy AS
            SELECT payload FROM {source}sourcing_preferences WHERE id = '{user_access.KEY}' ''')
        contact = contact_table.c
        workspace = case(*[(and_(contact.contact_type == AUDIENCES[key], contact.source_queue == queue), key)
                           for key, queue in QUEUES.items()])
        counts = (select(workspace.label('workspace'), contact.status, func.count().label('count'))
                  .where(contact.active.is_(True), workspace.is_not(None)).group_by(workspace, contact.status))
        sql = counts.compile(dialect=conn.dialect, compile_kwargs={'literal_binds': True})
        conn.exec_driver_sql(f'{create_view} {target}prism_api_outreach_counts AS {sql}')


def restrict_role(engine, role):
    from psycopg import sql

    with engine.begin() as conn:
        driver = conn.connection.driver_connection
        with driver.cursor() as cursor:
            identifier = sql.Identifier(role)
            cursor.execute('''SELECT rolcanlogin AND NOT (rolsuper OR rolcreaterole OR rolcreatedb
                OR rolreplication OR rolbypassrls OR pg_has_role(oid, 'cloudsqlsuperuser', 'MEMBER'))
                FROM pg_roles WHERE rolname = %s''', (role,))
            if cursor.fetchone() != (True,):
                raise ValueError('Create a dedicated, non-administrative API database login before running setup.')
            schema = sql.Identifier(api_keys.SCHEMA)
            cursor.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(schema, identifier))
            cursor.execute(sql.SQL('GRANT SELECT ON {schema}.prism_api_candidate_projection, '
                '{schema}.prism_api_access_policy, {schema}.prism_api_outreach_counts, '
                '{schema}.prism_api_keys, {schema}.prism_api_rates TO {role}')
                .format(schema=schema, role=identifier))
            cursor.execute(sql.SQL('GRANT UPDATE (last_used_at) ON {}.prism_api_keys TO {}').format(schema, identifier))
            cursor.execute(sql.SQL('GRANT INSERT, UPDATE ON {}.prism_api_rates TO {}').format(schema, identifier))
            cursor.execute('''SELECT tablename FROM pg_tables WHERE schemaname !~ '^(pg_|information_schema$)'
                AND NOT (schemaname = %s AND tablename IN ('prism_api_keys', 'prism_api_rates'))
                AND (has_table_privilege(%s, format('%%I.%%I', schemaname, tablename), 'SELECT')
                     OR has_table_privilege(%s, format('%%I.%%I', schemaname, tablename), 'INSERT,UPDATE,DELETE'))''',
                (api_keys.SCHEMA, role, role))
            if cursor.fetchone():
                raise ValueError('The API role has unexpected permissions on PRISM base tables.')
            cursor.execute("SELECT 1 FROM pg_namespace WHERE nspname !~ '^(pg_|information_schema$)' "
                           "AND has_schema_privilege(%s, oid, 'CREATE')", (role,))
            if cursor.fetchone():
                raise ValueError('The API role can create objects in an existing schema.')


def main():
    from sqlalchemy.engine import make_url

    admin_url = make_url(os.environ['PRISM_DATABASE_URL'])
    api_url = make_url(os.environ['PRISM_API_DATABASE_URL'])
    expected_user = 'prism_test_api_reader' if is_test_instance() else 'prism_api_reader'
    if (api_url.drivername != 'postgresql+psycopg' or api_url.username != expected_user
            or api_url.set(username=admin_url.username, password=admin_url.password) != admin_url
            or not api_url.password or len(api_url.password) < 32):
        raise ValueError('Configure a separate API database role on the corresponding PRISM database.')
    engine = create_engine(admin_url, hide_parameters=True)
    initialise(engine)
    restrict_role(engine, expected_user)
    print('API tables, projections, and database role are ready.')


if __name__ == '__main__':
    main()
