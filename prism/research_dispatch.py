"""Start the configured Cloud Run research job with the web service identity."""
import os
import re

import google.auth
from google.auth.transport.requests import AuthorizedSession


def configured():
    return bool(os.getenv('PRISM_RESEARCH_JOB'))


def start():
    job = os.environ['PRISM_RESEARCH_JOB']
    if not re.fullmatch(r'projects/[a-z0-9-]+/locations/[a-z0-9-]+/jobs/[a-z0-9-]+', job):
        raise ValueError('Invalid Cloud Run research job configuration.')
    credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
    with AuthorizedSession(credentials, refresh_timeout=5) as session:
        response = session.post(f'https://run.googleapis.com/v2/{job}:run', json={}, timeout=10)
        response.raise_for_status()
