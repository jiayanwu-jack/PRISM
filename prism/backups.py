"""Consistent local database snapshots, bundled for explicit download."""
from datetime import datetime, timezone
import sqlite3
from tempfile import TemporaryDirectory
from pathlib import Path
import zipfile
from contextlib import closing
from prism.runtime import RUNTIME_DIR, SOURCING_PATH, OUTREACH_PATH, SOURCING_DIR


def create_backup():
    from prism.access import require_admin, cloud_mode
    require_admin()
    if cloud_mode():
        raise ValueError('Use the shared cloud export in Settings. Local SQLite snapshots are unavailable online.')
    destination = RUNTIME_DIR / 'backups' / ('PRISM-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.zip')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=RUNTIME_DIR / 'backups') as working:
        with zipfile.ZipFile(destination, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
            databases = ([('prism', SOURCING_PATH)] if SOURCING_PATH.resolve() == OUTREACH_PATH.resolve()
                         else [('sourcing', SOURCING_PATH), ('outreach', OUTREACH_PATH)])
            for label, source in databases:
                target = Path(working) / (label + '.db')
                with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original:
                    with closing(sqlite3.connect(target)) as snapshot, snapshot:
                        original.backup(snapshot)
                archive.write(target, label + '.db')
            for source in (SOURCING_DIR / '.credentials.key', RUNTIME_DIR / 'migration.json'):
                if source.is_file():
                    archive.write(source, source.name)
    return destination
