"""Cloud exports live in a private bucket, outside disposable web instances."""
from datetime import datetime, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory


def create_cloud_backup(engine):
    from prism.access import require_admin
    require_admin()
    bucket = os.getenv('PRISM_BACKUP_BUCKET', '').strip()
    if not bucket or '/' in bucket:
        raise ValueError('The administrator must configure PRISM_BACKUP_BUCKET before creating a cloud export.')
    from google.cloud import storage
    from prism.transfer import export_database
    name = 'backups/PRISM-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.zip'
    with TemporaryDirectory() as directory:
        path = export_database(engine, Path(directory) / 'prism.zip')
        storage.Client().bucket(bucket).blob(name).upload_from_filename(str(path),
            content_type='application/zip', if_generation_match=0, timeout=300)
    return 'gs://' + bucket + '/' + name
