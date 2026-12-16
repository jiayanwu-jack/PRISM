"""Run matching in the background so organisers can look at other tabs, and stop it on request.

The solver cannot be interrupted from Python, so each solve runs in its own process, which Stop ends at once.
Run as ``python -m prism.matching_job``, this module is that process: it reads one request from standard input.
"""
import atexit
import json
import logging
import os
from subprocess import PIPE, Popen
import sys
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from prism import matching
from prism.runtime import APP_DIR


class Stopped(Exception):
    """The organiser stopped the run."""


class MatchingJob:
    """One background run. ``work`` receives the solver to use and returns the id of the draft it saved."""

    def __init__(self, work, cohort_id, actor):
        self.id, self.cohort_id, self.actor = uuid4().hex, cohort_id, actor
        self.state, self.error, self.run_id = 'running', '', None
        self.started, self._work = monotonic(), work
        self._stop, self._lock, self._process = Event(), Lock(), None
        self.thread = Thread(target=self._run, name='prism-matching', daemon=True)

    @property
    def running(self):
        return self.state == 'running'

    @property
    def elapsed(self):
        seconds = int(monotonic() - self.started)
        return f'{seconds // 60}:{seconds % 60:02d}'

    def start(self):
        atexit.register(self._end_process)
        self.thread.start()
        return self

    def stop(self, timeout=10):
        self._stop.set()
        self._end_process()
        self.thread.join(timeout)

    def _end_process(self):
        with self._lock:
            if self._process and self._process.poll() is None:
                self._process.kill()

    def _run(self):
        try:
            self.run_id = self._work(self._solve)
            self.state = 'done'
        except Stopped:
            self.state = 'stopped'
        except ValueError as exc:
            self.error, self.state = str(exc), 'failed'
        except Exception:
            logging.getLogger(__name__).exception('Matching failed')
            self.error, self.state = 'Matching ended unexpectedly and no draft was saved. Run it again.', 'failed'
        finally:
            atexit.unregister(self._end_process)

    def _solve(self, data, keep=None, prefer=()):
        request = json.dumps({'data': data, 'keep': keep, 'prefer': sorted(prefer)}).encode()
        with self._lock:
            if self._stop.is_set():
                raise Stopped
            self._process = Popen([sys.executable, '-m', 'prism.matching_job'], cwd=APP_DIR, stdin=PIPE, stdout=PIPE, stderr=PIPE,
                                  creationflags=0x08000000 if os.name == 'nt' else 0)  # No console window on Windows.
        output, errors = self._process.communicate(request)
        if self._stop.is_set():
            raise Stopped
        if self._process.returncode:
            raise RuntimeError(errors.decode(errors='replace')[-4000:])
        # The solver may print its own messages, so the reply is the last line.
        reply = json.loads(output.decode().splitlines()[-1])
        if 'refused' in reply:
            raise ValueError(reply['refused'])
        return reply['result']


def main():
    request = json.loads(sys.stdin.buffer.read())
    try:
        reply = {'result': matching.solve(request['data'], request['keep'], [tuple(key) for key in request['prefer']])}
    except ValueError as exc:
        reply = {'refused': str(exc)}
    print('\n' + json.dumps(reply), flush=True)


if __name__ == '__main__':
    main()
