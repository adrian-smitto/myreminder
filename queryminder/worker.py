"""One background thread for file access, so a slow or unreachable NAS never freezes the card.

Jobs run one at a time, in order. Results are handed back on the Tk thread by ``drain()``,
which the UI calls from an ``after()`` loop (Tk is not thread safe). No Tk import."""

from __future__ import annotations

import queue
import threading
import time
from typing import Any, Callable

Done = Callable[[Any, "BaseException | None"], None]


class Worker:
    def __init__(self) -> None:
        self._jobs: queue.Queue = queue.Queue()
        self._results: queue.Queue = queue.Queue()
        self.pending = 0  # jobs whose result was not delivered yet (Tk thread only)
        self._since = 0.0
        threading.Thread(target=self._run, daemon=True, name="file-io").start()

    def submit(self, job: Callable[[], Any], done: Done) -> None:
        if not self.pending:
            self._since = time.monotonic()
        self.pending += 1
        self._jobs.put((job, done))

    def waiting(self) -> float:
        """Seconds since the last sign of progress, 0 when idle."""
        return time.monotonic() - self._since if self.pending else 0.0

    def drain(self) -> None:
        while True:
            try:
                done, value, error = self._results.get_nowait()
            except queue.Empty:
                return
            self.pending -= 1
            self._since = time.monotonic()
            done(value, error)

    def finish(self, timeout: float) -> None:
        """Deliver outstanding results, waiting at most ``timeout`` seconds (used on exit)."""
        end = time.monotonic() + timeout
        while self.pending and time.monotonic() < end:
            self.drain()
            time.sleep(0.02)

    def _run(self) -> None:
        while True:
            job, done = self._jobs.get()
            try:
                self._results.put((done, job(), None))
            except Exception as e:  # delivered to the UI, which reports it
                self._results.put((done, None, e))
