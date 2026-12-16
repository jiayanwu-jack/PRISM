"""Private feedback records, attributed to the verified PRISM user."""
from datetime import datetime, timedelta, timezone
import csv
from io import BytesIO, StringIO
import os
from pathlib import Path
import uuid

from sqlalchemy import Column, Index, MetaData, String, Table, Text, func, insert, or_, select

metadata = MetaData()
reports = Table('prism_feedback', metadata,
    Column('id', String(36), primary_key=True), Column('actor', String(320), nullable=False),
    Column('report_type', String(40), nullable=False), Column('description', Text, nullable=False),
    Column('workspace', String(16), nullable=False), Column('page', String(80), nullable=False),
    Column('environment', String(16), nullable=False), Column('created_at', String(40), nullable=False),
    Column('screenshot', Text, nullable=False, default=''), Column('screenshot_type', String(30), nullable=False, default=''))
Index('ix_prism_feedback_actor_time', reports.c.actor, reports.c.created_at)
TYPES = ('Bug report', 'Suggestion', 'Usability issue', 'Incorrect information', 'Other')
SUPPORT_EMAIL_KEY = 'prism:it_support_email'
PROJECT_WEBSITE_KEY = 'prism:project_website_url'
DEFAULT_PROJECT_WEBSITE = 'https://lkygbpc-project.vercel.app/'
USER_GUIDE_PATH = 'tasks/prism-user-guide.html#getting-started'
MAX_IMAGE_BYTES = 5 * 1024 * 1024


def initialise(engine):
    metadata.create_all(engine)


def support_email(store):
    return str(store.pref(SUPPORT_EMAIL_KEY, '') or '').strip()


def support_address(value):
    from outreach.database import EMAIL_PATTERN
    address = value.strip()
    if address and not EMAIL_PATTERN.fullmatch(address):
        raise ValueError('Enter a valid IT support email address, or leave it blank to remove it.')
    return address


def save_support_email(store, value, *, expected=None):
    """Set the address shown on the Feedback page; a blank value removes it."""
    from prism.access import actor, require_admin
    require_admin()
    address = support_address(value)
    store.save_pref(SUPPORT_EMAIL_KEY, address, expected=expected)
    store.log('founders', 'IT support email changed', address or 'Removed', actor())


def project_website(store):
    """The saved project website, or the default when none is set."""
    return str(store.pref(PROJECT_WEBSITE_KEY, '') or '').strip() or DEFAULT_PROJECT_WEBSITE


def user_guide_url(store):
    """The PRISM user guide, published under the project website."""
    from urllib.parse import urljoin
    base = project_website(store)
    return urljoin(base if base.endswith('/') else base + '/', USER_GUIDE_PATH)


def website_link(value):
    from urllib.parse import urlsplit
    url = value.strip()
    if url and '://' not in url:
        url = 'https://' + url
    if url:
        try:
            parts = urlsplit(url)
            host = parts.hostname or ''
        except ValueError:
            parts, host = None, ''
        if (parts is None or parts.scheme not in {'http', 'https'} or '.' not in host
                or any(ch.isspace() for ch in url)):
            raise ValueError('Enter a valid website link such as https://example.org, or leave it blank to use the default.')
    return url


def save_project_website(store, value, *, expected=None):
    """Set the project website link; a blank value restores the default."""
    from prism.access import actor, require_admin
    require_admin()
    url = website_link(value)
    store.save_pref(PROJECT_WEBSITE_KEY, url, expected=expected)
    store.log('founders', 'Project website changed', url or 'Reset to default', actor())
    return url or DEFAULT_PROJECT_WEBSITE


def image_type(data):
    if not data:
        return ''
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError('Choose a screenshot no larger than 5 MB.')
    from PIL import Image
    try:
        with Image.open(BytesIO(data)) as image:
            if image.width * image.height > 20_000_000:
                raise ValueError()
            fmt = image.format
            image.verify()
        if fmt not in {'PNG', 'JPEG', 'WEBP'}:
            raise ValueError()
    except Exception:
        raise ValueError('Choose a valid PNG, JPG or WEBP screenshot, up to 20 megapixels.') from None
    return {'PNG':'image/png','JPEG':'image/jpeg','WEBP':'image/webp'}[fmt]


def _save_image(report_id, data, content_type):
    extension = {'image/png':'png','image/jpeg':'jpg','image/webp':'webp'}[content_type]
    name = f'{report_id}.{extension}'
    from prism.access import cloud_mode
    if cloud_mode():
        from google.api_core.exceptions import PreconditionFailed
        from google.cloud import storage
        bucket = os.getenv('PRISM_FEEDBACK_BUCKET', '')
        if not bucket:
            raise ValueError('Screenshot storage is not configured. Try submitting without the screenshot or contact the administrator.')
        blob = storage.Client().bucket(bucket).blob('screenshots/' + name)
        try:
            blob.upload_from_string(data, content_type=content_type, if_generation_match=0, timeout=30)
        except PreconditionFailed:
            # A retried database transaction may already have uploaded its image.
            if blob.download_as_bytes(timeout=30) != data:
                raise ValueError('Start a new feedback item to upload a different screenshot.') from None
        return 'gs://' + bucket + '/' + blob.name
    from prism.runtime import RUNTIME_DIR
    directory = RUNTIME_DIR / 'feedback'
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    with target.open('xb') as output:
        output.write(data)
    return name


def submit(engine, report_type, description, *, screenshot=b'', workspace='', page='Home', request_id):
    from prism.access import actor
    from prism.collaboration import lock, log
    from prism.testing import is_test_instance
    email = actor()
    if report_type not in TYPES:
        raise ValueError('Choose a type of report.')
    description = str(description).strip()
    if not description or len(description) > 10000:
        raise ValueError('Enter a description of up to 10,000 characters.')
    if workspace not in {'', 'founders', 'judges'}:
        raise ValueError('The feedback workspace is invalid.')
    report_id = str(uuid.UUID(request_id))
    content_type = image_type(screenshot)
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        lock(conn, 'feedback')
        previous = conn.execute(select(reports).where(reports.c.id == report_id)).mappings().first()
        if previous:
            if previous['actor'] != email:
                raise ValueError('Start a new feedback report.')
            return report_id
        count = conn.scalar(select(func.count()).select_from(reports).where(reports.c.actor == email,
            reports.c.created_at >= (now - timedelta(hours=1)).isoformat()))
        if count >= 10:
            raise ValueError('You have submitted 10 reports in the last hour. Please try again later.')
        location = _save_image(report_id, screenshot, content_type) if screenshot else ''
        conn.execute(insert(reports).values(id=report_id, actor=email, report_type=report_type,
            description=description, workspace=workspace, page=str(page)[:80],
            environment='PRISM TEST' if is_test_instance() else 'PRISM', created_at=now.isoformat(),
            screenshot=location, screenshot_type=content_type))
        log(conn, email, 'Feedback submitted', {'id': report_id, 'type': report_type, 'workspace': workspace, 'page': str(page)[:80]})
    return report_id


def list_reports(engine, *, limit=500, offset=0, query='', report_type=None, workspace=None, include_total=False):
    from prism.access import require_admin
    require_admin()
    filters = []
    if query.strip():
        fields = (reports.c.actor, reports.c.description, reports.c.page, reports.c.id)
        filters.append(or_(*(func.lower(field).contains(query.strip().lower(), autoescape=True) for field in fields)))
    if report_type:
        filters.append(reports.c.report_type == report_type)
    if workspace is not None:
        filters.append(reports.c.workspace == workspace)
    with engine.connect() as conn:
        rows = [dict(row) for row in conn.execute(select(reports).where(*filters)
                .order_by(reports.c.created_at.desc(), reports.c.id.desc()).limit(limit).offset(offset)).mappings()]
        if include_total:
            total = conn.scalar(select(func.count()).select_from(reports).where(*filters))
            return rows, total
        return rows


def screenshot_filename(row):
    extension = {'image/png':'png', 'image/jpeg':'jpg', 'image/webp':'webp'}.get(row.get('screenshot_type'))
    return str(uuid.UUID(row['id'])) + '.' + extension if row.get('screenshot') and extension else ''


def export_reports_csv(engine, *, query='', report_type=None, workspace=None):
    """Export every matching report for an administrator."""
    rows = list_reports(engine, limit=None, query=query, report_type=report_type, workspace=workspace)
    output = StringIO(newline='')
    writer = csv.writer(output)
    writer.writerow(['Reference', 'Time', 'User', 'Type', 'Description', 'Workspace', 'Page', 'App', 'Screenshot'])
    def text(value):
        value = '' if value is None else str(value)
        return "'" + value if value.lstrip().startswith(('=', '+', '-', '@')) or value.startswith(('\t', '\r', '\n')) else value
    for row in rows:
        writer.writerow([text(row[field]) for field in ('id', 'created_at', 'actor', 'report_type',
            'description', 'workspace', 'page', 'environment')] + [screenshot_filename(row)])
    return output.getvalue().encode('utf-8-sig')


def screenshot_bytes(row):
    from prism.access import require_admin, cloud_mode
    require_admin()
    location = row['screenshot']
    if cloud_mode():
        from google.cloud import storage
        from urllib.parse import urlsplit
        parsed = urlsplit(location)
        if parsed.scheme != 'gs' or parsed.netloc != os.getenv('PRISM_FEEDBACK_BUCKET'):
            raise ValueError('The feedback attachment location is invalid.')
        return storage.Client().bucket(parsed.netloc).blob(parsed.path.lstrip('/')).download_as_bytes(timeout=30)
    from prism.runtime import RUNTIME_DIR
    if Path(location).name != location:
        raise ValueError('The feedback attachment location is invalid.')
    return (RUNTIME_DIR / 'feedback' / location).read_bytes()
