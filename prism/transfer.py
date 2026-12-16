"""Consistent portable exports and transactional imports into an empty database."""
from datetime import datetime
import json
from pathlib import Path
import zipfile

from sqlalchemy import DateTime, MetaData, insert, select, text
from prism.maintenance import RETIRED_TABLES

FORMAT = 'prism-database-v1'
SKIP = {'prism_mutexes', 'sourcing_locks', 'mailbox_token_caches',
        'prism_graph_mailboxes', 'prism_cloud_helper_pairings', 'prism_cloud_helper_nonces',
        'prism_outlook_folder_catalogs', 'prism_outlook_folder_preferences',
        'prism_outlook_workspace_folders', 'prism_api_keys', 'prism_api_rates', 'prism_api_key_secrets'} | RETIRED_TABLES


def export_database(engine, destination):
    metadata = MetaData()
    metadata.reflect(engine)
    with engine.connect() as conn:
        if engine.dialect.name == 'postgresql':
            conn = conn.execution_options(isolation_level='REPEATABLE READ')
        with conn.begin(), zipfile.ZipFile(destination, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
            if engine.dialect.name == 'sqlite':
                conn.exec_driver_sql('BEGIN')
            tables = [table for table in metadata.sorted_tables if table.name not in SKIP]
            archive.writestr('manifest.json', json.dumps({'format': FORMAT, 'tables': [t.name for t in tables]}))
            for table in tables:
                with archive.open(table.name + '.jsonl', 'w') as output:
                    for row in conn.execute(select(table)).mappings():
                        output.write((json.dumps(dict(row), ensure_ascii=False, default=str) + '\n').encode('utf-8'))
    return Path(destination)


def import_database(engine, source):
    """No merge/overwrite. Source archive and original database remain untouched."""
    metadata = MetaData()
    metadata.reflect(engine)
    counts = {}
    with zipfile.ZipFile(source) as archive, engine.begin() as conn:
        manifest = json.loads(archive.read('manifest.json'))
        if manifest.get('format') != FORMAT:
            raise ValueError('This is not a PRISM portable database export.')
        names = manifest['tables']
        if len(names) != len(set(names)) or any(name not in RETIRED_TABLES and
                (name not in metadata.tables or name in SKIP) for name in names):
            raise ValueError('The export contains unsupported or repeated tables. Initialise the matching PRISM schema first.')
        # Old exports keep their retired records intact, but a restore must not
        # recreate these tables in the current application.
        names = [name for name in names if name not in RETIRED_TABLES]
        # Exclusive target tables prevent a simultaneous import or web write.
        if engine.dialect.name == 'postgresql':
            for table in metadata.sorted_tables:
                if table.name not in SKIP:
                    conn.execute(text('LOCK TABLE ' + conn.dialect.identifier_preparer.quote(table.name) + ' IN ACCESS EXCLUSIVE MODE'))
        for table in metadata.sorted_tables:
            if table.name not in SKIP and conn.execute(select(table).limit(1)).first():
                raise ValueError('The target database is not empty. Use a new database; existing records will not be overwritten.')
        for table in metadata.sorted_tables:
            if table.name not in names:
                continue
            count = 0
            with archive.open(table.name + '.jsonl') as data:
                for line in data:
                    row = json.loads(line)
                    if table.name == 'prism_outlook_inbox' and engine.dialect.name == 'postgresql':
                        mail = json.loads(row['payload'])
                        mail.pop('message_text', None)
                        mail.pop('text_truncated', None)
                        row['payload'] = json.dumps(mail, ensure_ascii=False)
                    for column in table.columns:
                        if isinstance(column.type, DateTime) and row.get(column.name):
                            row[column.name] = datetime.fromisoformat(row[column.name].replace('Z', '+00:00'))
                    if table.name == 'sourcing_jobs' and row['status'] in {'running', 'queued'}:
                        job = json.loads(row['payload'])
                        job.update(status='cancelled', message='Stopped for deployment. Saved results are retained; use Retry run.')
                        row.update(status='cancelled', payload=json.dumps(job, ensure_ascii=False))
                    if table.name == 'sourcing_preferences' and row['id'].startswith('secret:'):
                        import os
                        from cryptography.fernet import Fernet, InvalidToken
                        try:
                            Fernet(os.environ['SOURCING_SECRET_KEY']).decrypt(json.loads(row['payload']).encode())
                        except (KeyError, ValueError, InvalidToken):
                            raise ValueError('The target encryption key cannot read the exported provider credentials. Use the original credential key from the desktop backup.') from None
                    conn.execute(insert(table).values(**row))
                    count += 1
            counts[table.name] = count
        if engine.dialect.name == 'postgresql':
            for table in metadata.sorted_tables:
                if table.name not in names or 'id' not in table.c or not isinstance(table.c.id.type, __import__('sqlalchemy').Integer):
                    continue
                sequence = conn.scalar(text("SELECT pg_get_serial_sequence(:table, 'id')"), {'table': table.name})
                if sequence:
                    maximum = conn.scalar(select(__import__('sqlalchemy').func.max(table.c.id)))
                    conn.execute(text('SELECT setval(CAST(:sequence AS regclass), :value, :used)'),
                                 {'sequence': sequence, 'value': maximum or 1, 'used': maximum is not None})
    return counts
