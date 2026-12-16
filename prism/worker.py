"""Durable database queue consumer, run separately from the Streamlit service."""
import argparse
from datetime import datetime, timedelta, timezone
import logging
import signal
import threading
import time

from sqlalchemy import select, update


def recover_interrupted(store, *, stale_seconds=180):
    """Expire abandoned executions; never automatically repeat paid research."""
    from sourcing.store import jobs, locks
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=stale_seconds)).isoformat()
    count = 0
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        for raw in conn.execute(select(jobs).where(jobs.c.status == 'running')).mappings():
            job = store.decode(raw)
            if job.get('worker_heartbeat', job['updated_at']) >= cutoff:
                continue
            job.update(status='partial' if job.get('results') else 'failed',
                message='Research worker was interrupted. Saved results are retained; use Retry run to continue.',
                finished_at=datetime.now(timezone.utc).isoformat())
            store._put(conn, jobs, raw['workspace'], job, expected=job['_revision'], status=job['status'], actor=job['actor'])
            count += 1
    return count


def process_next(manager):
    from sourcing.store import jobs
    with manager.store.engine.connect() as conn:
        item = conn.execute(select(jobs.c.id, jobs.c.workspace, jobs.c.actor).where(jobs.c.status == 'queued')
                            .order_by(jobs.c.updated_at, jobs.c.id).limit(1)).first()
    if not item:
        return False
    # JobManager's queued -> running transition is atomic across workers.
    stop = threading.Event()
    def heartbeat():
        while not stop.wait(20):
            try:
                manager._update_active(item.workspace, item.id,
                    lambda job: job.update(worker_heartbeat=datetime.now(timezone.utc).isoformat()))
            except Exception:
                logging.warning('Research heartbeat could not be saved; the database queue retains the job.')
    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    from prism.access import _principal, Principal
    identity_token = _principal.set(Principal(item.actor))
    try:
        result = manager.run(item.workspace, item.id)
    finally:
        stop.set()
        thread.join(timeout=2)
        _principal.reset(identity_token)
    return result is not None


def organiser_tasks(store, settings, stopping, deadline):
    """Matching and deck scoring, which recruitment-only releases ship without."""
    from importlib.util import find_spec
    if not find_spec('prism.cloud_work'):
        return (lambda: False,) * 2
    from prism.cloud_work import worker_tasks
    return worker_tasks(store, settings, stopping, deadline)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--idle-seconds', type=int, default=20)
    parser.add_argument('--max-seconds', type=int, default=3000)
    args = parser.parse_args()
    from prism.runtime import configure, prepare_runtime
    configure()
    prepare_runtime()
    from sourcing.config import DATABASE_URL, DATA_DIR
    from sourcing.store import Store
    from sourcing.settings import Settings
    from sourcing.jobs import JobManager
    store = Store(DATABASE_URL, immediate_outreach=True)
    manager = JobManager(store, Settings(store, data_dir=DATA_DIR))
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    start, last_work = time.monotonic(), time.monotonic()
    matching, decks = organiser_tasks(store, manager.settings, stopping, start + args.max_seconds)
    while not stopping.is_set() and time.monotonic() - start < args.max_seconds:
        recover_interrupted(store)
        if matching() or process_next(manager) or decks():
            last_work = time.monotonic()
        elif time.monotonic() - last_work >= args.idle_seconds:
            break
        else:
            stopping.wait(2)
    store.engine.dispose()


if __name__ == '__main__':
    main()
