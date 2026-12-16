"""Matching and deck scoring for online PRISM.

A web instance can stop whenever nobody is connected, so it only saves requests in the database and starts the Cloud Run
worker (``prism.worker``), which does the work. Every web instance reads the same saved progress.
"""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
import logging
import os
from time import monotonic
from uuid import uuid4

from sqlalchemy import func, insert, select, update

from prism import research_dispatch, user_access
from prism.access import Principal, _principal
from prism.deck_evaluation import DeckEvaluations, create_tables, evaluations
from prism.deck_scores import timestamp as deck_time
from prism.deck_settings import MAX_WORKERS
from prism.matching_job import MatchingJob, Stopped
from prism.matching_store import MatchingStore, cohorts, jobs, metadata, timestamp
from prism.schema import schema_lock

STALE_SECONDS = 180  # Work without a sign of life for this long was cut off.
START_SECONDS = 600  # A worker normally starts within a minute or two.
BEAT_SECONDS = 20
ACTIVE = ('queued', 'running')


def _before(seconds):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def _allowed(conn, actor, module):
    """Whether the person who asked for this work may still use the module."""
    from prism.access import auth_required, cloud_mode
    if not (cloud_mode() and auth_required()):
        return True
    return user_access.allows(user_access.state(conn), user_access.account(actor), None, module)


class SavedJob:
    """One matching run as saved in the database, read like a ``MatchingJob``."""

    def __init__(self, store, row):
        self._store = store
        self.id, self.cohort_id, self.actor = row['id'], row['cohort_id'], row['actor']
        self.state = 'running' if row['state'] in ACTIVE else row['state']
        self.error, self.run_id, self.started = row['error'], row['run_id'] or None, row['created_at']

    @property
    def running(self):
        return self.state == 'running'

    @property
    def elapsed(self):
        seconds = int((datetime.now(timezone.utc) - datetime.fromisoformat(self.started)).total_seconds())
        return f'{seconds // 60}:{seconds % 60:02d}'

    def stop(self):
        self._store.end(self.id, 'stopped')


class CloudMatching(MatchingStore):
    """Matching whose runs are saved as requests and solved by the worker."""

    def __init__(self, engine):  # Not the parent's: its ``job`` lives in one process, here it is read from the database.
        self.engine, self._checks = engine, {}
        with schema_lock(engine):
            metadata.create_all(engine)

    @property
    def job(self):
        """The latest run, after ending one whose worker never started or was cut off."""
        with self.engine.connect() as conn:
            row = conn.execute(select(jobs).order_by(jobs.c.created_at.desc(), jobs.c.id.desc()).limit(1)).mappings().first()
        if row is None:
            return None
        if row['state'] == 'queued' and row['created_at'] < _before(START_SECONDS):
            error = 'Matching did not start. Run it again.'
        elif row['state'] == 'running' and row['heartbeat'] < _before(STALE_SECONDS):
            error = 'Matching was interrupted and no draft was saved. Run it again.'
        else:
            return SavedJob(self, row)
        with self.engine.begin() as conn:
            conn.execute(update(jobs).where(jobs.c.id == row['id'], jobs.c.state == row['state'], jobs.c.heartbeat == row['heartbeat'])
                         .values(state='failed', error=error, finished_at=timestamp()))
            return SavedJob(self, conn.execute(select(jobs).where(jobs.c.id == row['id'])).mappings().one())

    def start(self, cohort, actor, keep_from=None):
        self._guard_unlocked()
        key = uuid4().hex
        with self.engine.begin() as conn:
            # Writing to the rosters makes simultaneous starts wait for each other, so only one finds no active run.
            conn.execute(update(cohorts).values(revision=cohorts.c.revision))
            if conn.scalar(select(func.count()).where(jobs.c.state.in_(ACTIVE))):
                raise ValueError('Matching is already running. Stop it in Run matching or wait for it to finish.')
            conn.execute(insert(jobs).values(id=key, cohort_id=cohort['id'], input_revision=cohort['revision'],
                                             keep_from=keep_from or '', actor=actor, state='queued',
                                             created_at=timestamp('microseconds')))
        try:
            research_dispatch.start()
        except Exception as exc:
            logging.warning('The matching worker could not be started (%s).', type(exc).__name__)
            self.end(key, 'failed', 'Matching could not be started. Try again in a moment.')
        return self.job

    def end(self, key, state, error=''):
        """Finish an active run; returns False when it had already ended."""
        with self.engine.begin() as conn:
            return bool(conn.execute(update(jobs).where(jobs.c.id == key, jobs.c.state.in_(ACTIVE))
                                     .values(state=state, error=error, finished_at=timestamp())).rowcount)

    def _claim(self):
        with self.engine.begin() as conn:
            row = conn.execute(select(jobs).where(jobs.c.state == 'queued', jobs.c.created_at >= _before(START_SECONDS))
                               .order_by(jobs.c.created_at).limit(1)).mappings().first()
            if row is None or not conn.execute(update(jobs).where(jobs.c.id == row['id'], jobs.c.state == 'queued')
                                               .values(state='running', heartbeat=timestamp())).rowcount:
                return None
            if not _allowed(conn, row['actor'], 'Matching'):
                conn.execute(update(jobs).where(jobs.c.id == row['id']).values(
                    state='failed', finished_at=timestamp(), error='Matching stopped because the account no longer has access.'))
                return None
            return dict(row)

    def _beat(self, key):
        """Show that the run is alive; returns False once it was stopped."""
        with self.engine.begin() as conn:
            return bool(conn.execute(update(jobs).where(jobs.c.id == key, jobs.c.state == 'running')
                                     .values(heartbeat=timestamp())).rowcount)

    def run_next(self, stopping):
        """In the worker: solve the waiting request, if any."""
        if not (request := self._claim()):
            return False

        def work(solve):
            cohort = next((row for row in self.rosters() if row['id'] == request['cohort_id']), None)
            if cohort is None or cohort['revision'] != request['input_revision']:
                raise ValueError('The profiles or rules changed before matching started. Run it again.')
            return self.generate(cohort, request['actor'], request['keep_from'] or None, solve, on_save=saved)

        def saved(conn, run_id):
            # In the same transaction as the draft, so a stopped run never leaves one behind.
            if not conn.execute(update(jobs).where(jobs.c.id == request['id'], jobs.c.state == 'running')
                                .values(state='done', run_id=run_id, finished_at=timestamp())).rowcount:
                raise Stopped

        job = MatchingJob(work, request['cohort_id'], request['actor']).start()
        while job.thread.is_alive():
            job.thread.join(2)
            if not job.thread.is_alive():
                break
            if stopping.is_set():
                self.end(request['id'], 'failed', 'Matching was interrupted and no draft was saved. Run it again.')
                job.stop()
            elif not self._beat(request['id']):
                job.stop()
        if job.state == 'failed':
            self.end(request['id'], 'failed', job.error)
        return True


class BucketFiles:
    """Uploaded decks in a private Cloud Storage bucket, which every web instance and the worker can reach."""

    def __init__(self, name):
        from google.cloud import storage
        self.bucket = storage.Client().bucket(name)

    def _blob(self, key):
        return self.bucket.blob(f'decks/{key}.pdf')

    def save(self, key, data):
        try:
            self._blob(key).upload_from_string(data, content_type='application/pdf', timeout=120)
        except Exception as exc:
            logging.warning('A deck could not be stored (%s).', type(exc).__name__)
            raise ValueError('The file could not be stored. Try again in a moment.') from None

    def upload_url(self, key, size, origin):
        """A one-time address where a browser on the page at ``origin`` can upload this one file."""
        try:
            return self._blob(key).create_resumable_upload_session(content_type='application/pdf', size=size, origin=origin,
                                                                   timeout=30)
        except Exception as exc:
            logging.warning('A deck upload could not be started (%s).', type(exc).__name__)
            raise ValueError('Upload could not be started. Remove it and add it again.') from None

    def size(self, key):
        """The stored file's size in bytes, or None when there is none."""
        try:
            blob = self.bucket.get_blob(f'decks/{key}.pdf', timeout=30)
        except Exception as exc:
            logging.warning('A stored deck could not be checked (%s).', type(exc).__name__)
            return None
        return blob and blob.size

    def read(self, key):
        from google.api_core.exceptions import NotFound
        try:
            return self._blob(key).download_as_bytes(timeout=120)
        except NotFound:
            raise FileNotFoundError(key) from None

    def exists(self, key):
        return self._blob(key).exists(timeout=30)

    def delete(self, key):
        """A file left behind after a storage problem is removed by the bucket's own expiry rule."""
        from google.api_core.exceptions import NotFound
        try:
            self._blob(key).delete(timeout=30)
        except NotFound:
            pass
        except Exception as exc:
            logging.warning('A stored deck could not be deleted (%s).', type(exc).__name__)


def deck_files():
    """The bucket for uploaded decks, or None until an administrator has set it up."""
    name = os.getenv('PRISM_DECK_BUCKET', '').strip()
    return BucketFiles(name) if name and (research_dispatch.configured() or os.getenv('CLOUD_RUN_JOB')) else None


class CloudDecks(DeckEvaluations):
    """Deck evaluations whose files are in a bucket and whose queue is scored by the worker."""

    def __init__(self, engine, providers, files):
        self.files, self._dispatched, self._checked = files, 0.0, 0.0
        super().__init__(engine, providers, None)

    def _open(self):
        """Nothing to recover here: another instance or the worker may be scoring the decks that look unfinished."""

    def _create_tables(self):
        with schema_lock(self.engine):
            create_tables(self.engine)

    @property
    def accepts_uploads(self):
        return self.files is not None

    def _need_files(self):
        if self.files is None:
            raise ValueError('Deck uploads are not set up for online PRISM. Contact the administrator.')
        return self.files

    def _save_file(self, key, data):
        self._need_files().save(key, data)

    def _read_file(self, row):
        return self._need_files().read(row['id'])

    def _has_file(self, row):
        return self._need_files().exists(row['id'])

    def _drop_file(self, key):
        if self.files is not None:
            self.files.delete(key)

    def submit_stored(self, file_name, key, *args, **options):
        """Queue a deck that the browser has already put in the bucket under ``key``."""
        try:
            try:
                data = self._need_files().read(key)
            except FileNotFoundError:
                raise ValueError('The uploaded file is no longer available. Add it again.') from None
            return self.submit(file_name, data, *args, stored=key, **options)
        except BaseException:
            self._drop_file(key)
            raise

    def submit_folder(self, *_, **__):
        raise ValueError('Online PRISM cannot read a folder on your computer. Upload the files instead.')

    def _count(self, status):
        with self.engine.connect() as conn:
            return conn.scalar(select(func.count()).where(evaluations.c.status == status))

    def _start(self, count=1):
        """Start a worker when decks are waiting. An extra one finds nothing to do and ends."""
        if not count or not self._count('queued'):
            return
        self._dispatched = monotonic()
        try:
            research_dispatch.start()
        except Exception as exc:  # The decks stay queued, and ``tend`` tries again.
            logging.warning('The deck worker could not be started (%s).', type(exc).__name__)

    def tend(self):
        """While someone watches the queue, report decks that were cut off and restart a worker that never came."""
        if monotonic() - self._checked < 15:
            return
        self._checked = monotonic()
        self._expire()
        if monotonic() - self._dispatched > STALE_SECONDS and not self._count('running'):
            self._start()

    def _expire(self):
        # Never scored again without asking, because the interrupted request may already have been charged.
        with self.engine.begin() as conn:
            conn.execute(update(evaluations).where(evaluations.c.status == 'running', evaluations.c.heartbeat < _before(STALE_SECONDS))
                         .values(status='failed', finished_at=deck_time(),
                                 error='Scoring was interrupted before it finished. Retry this deck.'))

    def _claim(self):
        """Take the next waiting deck, unless all workers together already score as many as the settings allow."""
        from sourcing.store import locks
        with self.engine.begin() as conn:
            conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
            if conn.scalar(select(func.count()).where(evaluations.c.status == 'running')) >= self.settings.load()['workers']:
                return None
            while row := conn.execute(select(evaluations.c.id, evaluations.c.actor).where(evaluations.c.status == 'queued')
                                      .order_by(evaluations.c.created_at, evaluations.c.file_name, evaluations.c.id).limit(1)).first():
                allowed = _allowed(conn, row.actor, 'Deck evaluation')
                conn.execute(update(evaluations).where(evaluations.c.id == row.id).values(
                    **({'status': 'running', 'started_at': deck_time(), 'heartbeat': deck_time(), 'error': ''} if allowed else
                       {'status': 'failed', 'finished_at': deck_time(), 'error': 'The account that added this deck no longer has access.'})))
                if allowed:
                    return row.id
        return None

    def _beat(self, keys):
        with self.engine.begin() as conn:
            conn.execute(update(evaluations).where(evaluations.c.id.in_(keys), evaluations.c.status == 'running')
                         .values(heartbeat=deck_time()))

    def _run_as_owner(self, key):
        token = _principal.set(Principal(self.get(key)['actor']))
        try:
            self._run(key)
        finally:
            _principal.reset(token)

    def run_waiting(self, stopping, deadline):
        """In the worker: score the queue until it is empty, or hand over to a new worker at the ``deadline``."""
        self._expire()
        running, beaten, worked = {}, monotonic(), False
        with ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix='decks') as pool:
            while True:
                while not stopping.is_set() and monotonic() < deadline and (key := self._claim()):
                    running[pool.submit(self._run_as_owner, key)] = key
                    worked = True
                if not running:
                    break
                for future in wait(running, timeout=2, return_when=FIRST_COMPLETED).done:
                    running.pop(future)
                if running and monotonic() - beaten >= BEAT_SECONDS:
                    beaten = monotonic()
                    try:
                        self._beat(list(running.values()))
                    except Exception:
                        logging.warning('The progress of the decks being scored could not be saved.')
        if worked and monotonic() >= deadline and not stopping.is_set():
            self._start()
        return worked


def worker_tasks(store, settings, stopping, deadline):
    """What the worker does besides research. Matching comes first, because someone is usually waiting for it."""
    from prism.deck_evaluation import model_clients
    matching, decks = CloudMatching(store.engine), CloudDecks(store.engine, model_clients(settings), deck_files())
    return (lambda: matching.run_next(stopping),
            lambda: decks.accepts_uploads and decks.run_waiting(stopping, deadline))
