"""Deployment operations; never called automatically against the desktop data."""
import argparse
import os


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['init-db', 'export', 'import'])
    parser.add_argument('--file')
    parser.add_argument('--source-url-env', default='SOURCING_DATABASE_URL')
    args = parser.parse_args()
    if args.command == 'export':
        from sqlalchemy import create_engine
        from prism.transfer import export_database
        url = os.environ.get(args.source_url_env)
        if not args.file or not url:
            parser.error('export requires --file and the source database environment variable')
        engine = create_engine(url)
        export_database(engine, args.file)
        engine.dispose()
        print('Portable export created. Keep it private; the encryption key is stored separately.')
        return
    from prism.runtime import configure, prepare_runtime
    configure()
    prepare_runtime()
    from sourcing.config import DATABASE_URL
    from sourcing.store import Store
    from outreach.template_library import list_message_templates
    store = Store(DATABASE_URL, immediate_outreach=True)
    list_message_templates(store.engine, 'Founder')
    from prism.schema import create_organiser_tables
    create_organiser_tables(store.engine)
    if args.command == 'import':
        if not args.file:
            parser.error('import requires --file')
        from prism.transfer import import_database
        counts = import_database(store.engine, args.file)
        print(f'Imported {sum(counts.values())} records. The original export is unchanged.')
    else:
        print('Shared schema is initialised.')
    store.engine.dispose()


if __name__ == '__main__':
    main()
