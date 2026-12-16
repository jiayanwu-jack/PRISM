"""Per-user runtime and one-time, consistent copies of the legacy databases.

This module uses only the standard library so the launcher can prepare data
before importing either application. Legacy databases are opened read-only.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sqlite3
from contextlib import closing
import tempfile
from datetime import datetime, timezone

APP_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = APP_DIR.parent


def _configured_runtime(config_path, *, allow_missing=False):
    try:
        value = json.loads(config_path.read_text(encoding='utf-8'))['runtime_dir']
        if not isinstance(value, str) or not value.strip():
            raise ValueError()
        directory = Path(value).expanduser()
        if not directory.is_absolute():
            raise ValueError()
        if not directory.is_dir():
            if allow_missing:
                return None
            raise ValueError()
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError(f'{config_path} must specify an existing absolute runtime_dir.') from None
    return directory.resolve()


def runtime_directory(config_path=None, *, legacy_config_path=APP_DIR / 'runtime.local.json') -> Path:
    """Share an explicit local data location across desktop and packaged tools.

    Windows packaged applications can redirect LOCALAPPDATA to a private copy.
    Keep the setting in the user's home, outside OneDrive and packaged appdata.
    A usable legacy project setting is copied locally once; a path absent on
    this computer cannot prevent it using its own default runtime. Explicit
    local settings remain strict so a missing store is never silently replaced.
    """
    override = os.environ.get('PRISM_RUNTIME_DIR')
    if override:
        return Path(override).expanduser().resolve()
    explicit = config_path is not None
    config_path = Path(config_path) if explicit else Path.home() / '.prism' / 'runtime.local.json'
    if config_path.is_file():
        return _configured_runtime(config_path)
    if not explicit and legacy_config_path.is_file():
        directory = _configured_runtime(legacy_config_path, allow_missing=True)
        if directory is not None:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            # Write only outside the synced project. Other computers retain
            # their own local selection and can migrate their legacy path too.
            with config_path.open('x', encoding='utf-8') as config:
                json.dump({'runtime_dir': directory.as_posix()}, config, indent=2)
                config.write('\n')
            return directory
    return Path(Path(os.environ.get('LOCALAPPDATA', Path.home() / '.local/share')) / 'PRISM').resolve()


RUNTIME_DIR = runtime_directory()
DATA_DIR = RUNTIME_DIR / 'data'
SOURCING_DIR = DATA_DIR / 'sourcing'
OUTREACH_DIR = DATA_DIR / 'outreach'
LEGACY_SOURCING_PATH = SOURCING_DIR / 'sourcing.db'
LEGACY_OUTREACH_PATH = OUTREACH_DIR / 'outreach.db'
PRISM_PATH = DATA_DIR / 'prism.db'
SOURCING_PATH = PRISM_PATH
OUTREACH_PATH = PRISM_PATH


def database_url(path: Path) -> str:
    return 'sqlite:///' + path.as_posix()


def sqlite_journal_mode(version=None):
    """Avoid the upstream WAL-reset corruption bug on unpatched SQLite builds.

    Fixed upstream in 3.51.3, with backports in 3.50.7 and 3.44.6:
    https://www.sqlite.org/wal.html#walreset
    """
    version = version or sqlite3.sqlite_version_info
    patched = (version >= (3, 51, 3) or
               version[:2] == (3, 50) and version >= (3, 50, 7) or
               version[:2] == (3, 44) and version >= (3, 44, 6))
    return 'WAL' if patched else 'DELETE'


def legacy_app_dir(app_name: str, project_dir=PROJECT_DIR) -> Path:
    """Locate a standalone app in either supported project layout."""
    original = Path(project_dir) / app_name
    return original if original.is_dir() else Path(project_dir) / 'archive' / app_name


def legacy_data_dir(app_name: str, project_dir=PROJECT_DIR) -> Path:
    """Locate optional migration input; PRISM runs from its own local stores."""
    original = Path(project_dir) / app_name / 'data'
    archived = Path(project_dir) / 'archive' / app_name / 'data'
    return original if original.is_dir() else archived


def _copy_database(source: Path, destination: Path, *, clean_outreach=False):
    if destination.exists() or not source.is_file():
        return False
    # Each import gets its own staging file, so a terminated process cannot
    # leave a fixed staging name that prevents the next launch from recovering.
    descriptor, staging_name = tempfile.mkstemp(prefix=destination.stem + '-',
                                               suffix='.importing.db', dir=destination.parent)
    os.close(descriptor)
    staging = Path(staging_name)
    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as original:
            with closing(sqlite3.connect(staging)) as copied, copied:
                original.backup(copied)
                if clean_outreach:
                    copied.execute('DROP TABLE IF EXISTS mailbox_token_caches')
                else:
                    tables = {row[0] for row in copied.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if 'sourcing_jobs' in tables:
                        stopped_at = datetime.now(timezone.utc).isoformat()
                        for row in copied.execute("SELECT id, workspace, payload FROM sourcing_jobs WHERE status IN ('queued','running')").fetchall():
                            payload = json.loads(row[2])
                            payload.update(status='cancelled', finished_at=stopped_at, updated_at=stopped_at,
                                message='Stopped during PRISM import; saved results remain available for review.')
                            copied.execute("UPDATE sourcing_jobs SET status='cancelled',payload=?,updated_at=?,revision=revision+1 WHERE id=? AND workspace=?",
                                           (json.dumps(payload), stopped_at, row[0], row[1]))
                check = copied.execute('PRAGMA quick_check').fetchone()[0]
                if check != 'ok':
                    raise RuntimeError('The copied database did not pass its integrity check.')
        try:
            staging.rename(destination)
        except FileExistsError:
            staging.unlink(missing_ok=True)
            return False
    except BaseException:
        staging.unlink(missing_ok=True)
        raise
    return True


def prepare_runtime():
    from prism.access import cloud_mode
    from prism.testing import is_test_instance
    if is_test_instance() and not cloud_mode():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return {'test': True}
    if cloud_mode():
        # Cloud schema/data are managed in PostgreSQL, never copied to a replica.
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        return {'cloud': True}
    for directory in (SOURCING_DIR, OUTREACH_DIR, RUNTIME_DIR / 'logs', RUNTIME_DIR / 'backups'):
        directory.mkdir(parents=True, exist_ok=True)
    manifest = RUNTIME_DIR / 'migration.json'
    if manifest.exists():
        prepare_shared_database()
        return json.loads(manifest.read_text(encoding='utf-8'))
    report = {'at': datetime.now(timezone.utc).isoformat(), 'databases': {}}
    allow_import = os.getenv('PRISM_IMPORT_LEGACY', 'true').lower() == 'true'
    if allow_import:
        legacy_source = legacy_data_dir('01_sourcing_app')
        legacy_outreach = legacy_data_dir('02_outreach_app')
        for name, original, target, clean in (
            ('sourcing', legacy_source / 'sourcing.db', LEGACY_SOURCING_PATH, False),
            ('outreach', legacy_outreach / 'outreach.db', LEGACY_OUTREACH_PATH, True),
        ):
            report['databases'][name] = {'copied': _copy_database(original, target, clean_outreach=clean),
                                         'source': str(original), 'destination': str(target)}
        key = legacy_source / '.credentials.key'
        if key.is_file() and LEGACY_SOURCING_PATH.exists() and not (SOURCING_DIR / key.name).exists():
            shutil.copyfile(key, SOURCING_DIR / key.name)
    manifest.write_text(json.dumps(report, indent=2), encoding='utf-8')
    prepare_shared_database()
    return report


def prepare_shared_database():
    """Build the shared store beside the intact previous stores, then rename it.

    Only the staging file is written. A failed transfer never replaces a working
    PRISM database or alters either recovery copy.
    """
    if PRISM_PATH.exists():
        return
    descriptor, name = tempfile.mkstemp(prefix='prism-', suffix='.migrating.db', dir=DATA_DIR)
    os.close(descriptor)
    staging = Path(name)
    def quoted(value):
        return '"' + value.replace('"', '""') + '"'
    try:
        with closing(sqlite3.connect(staging)) as target:
            if LEGACY_SOURCING_PATH.is_file():
                with closing(sqlite3.connect(LEGACY_SOURCING_PATH.as_uri() + '?mode=ro', uri=True)) as source:
                    source.backup(target)
            if LEGACY_OUTREACH_PATH.is_file():
                with closing(sqlite3.connect(LEGACY_OUTREACH_PATH.as_uri() + '?mode=ro', uri=True)) as source:
                    source.execute('BEGIN')
                    tables = source.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name != 'mailbox_token_caches'").fetchall()
                    with target:
                        for table, ddl in tables:
                            if target.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                                raise RuntimeError('Cannot merge overlapping database tables: ' + table)
                            target.execute(ddl)
                            rows = source.execute('SELECT * FROM ' + quoted(table)).fetchall()
                            if rows:
                                target.executemany('INSERT INTO ' + quoted(table) + ' VALUES (' + ','.join('?' for _ in rows[0]) + ')', rows)
                        for ddl, in source.execute("SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"):
                            target.execute(ddl)
                        target.execute('DROP TABLE IF EXISTS mailbox_token_caches')
            target.execute('PRAGMA journal_mode=' + sqlite_journal_mode())
            if target.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise RuntimeError('The shared database failed its integrity check.')
            if target.execute('PRAGMA foreign_key_check').fetchone():
                raise RuntimeError('The shared database has inconsistent historical links.')
        try:
            staging.rename(PRISM_PATH)
        except FileExistsError:
            staging.unlink(missing_ok=True)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise


def configure():
    from prism.access import cloud_mode
    from prism.testing import is_test_instance, validate_test_url
    target = database_url(SOURCING_PATH)
    if is_test_instance() and not cloud_mode():
        target = database_url(DATA_DIR / 'prism_test.db')
    if cloud_mode():
        from sqlalchemy.engine import make_url
        from cryptography.fernet import Fernet
        target = os.getenv('PRISM_DATABASE_URL', '')
        try:
            parsed = make_url(target)
            if parsed.drivername != 'postgresql+psycopg' or not parsed.database:
                raise ValueError()
            Fernet(os.environ['SOURCING_SECRET_KEY'])
        except Exception:
            raise ValueError('Cloud mode requires PRISM_DATABASE_URL (postgresql+psycopg) and a valid SOURCING_SECRET_KEY.') from None
        os.environ['SOURCING_EXECUTION_MODE'] = 'external'
        os.environ['PRISM_IMPORT_LEGACY'] = 'false'
        os.environ['SOURCING_LOAD_LOCAL_ENV'] = 'false'
    if is_test_instance():
        validate_test_url(target, cloud=cloud_mode())
        os.environ['PRISM_IMPORT_LEGACY'] = 'false'
        os.environ['SOURCING_LOAD_LOCAL_ENV'] = 'false'
    os.environ['SOURCING_DATABASE_URL'] = target
    os.environ['SOURCING_DATA_DIR'] = str(SOURCING_DIR)
    os.environ['SOURCING_OUTREACH_DATABASE_URL'] = target
    os.environ['OUTREACH_DATABASE_URL'] = target
    os.environ['SOURCING_TEST_MODE'] = 'false'
    os.environ['OUTREACH_TEST_MODE'] = 'false'
    os.environ['CONTACT_SEED_MODE'] = 'none'


def active_database_url():
    from prism.access import cloud_mode
    from prism.testing import is_test_instance
    return os.environ.get('PRISM_DATABASE_URL') if cloud_mode() else database_url(DATA_DIR / 'prism_test.db' if is_test_instance() else PRISM_PATH)
