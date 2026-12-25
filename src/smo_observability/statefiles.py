"""State files written in the background: callers never wait for the disk.

One worker thread applies the requests in the order they were made, so an append that follows a rewrite of the
same file lands after it. A rewrite goes through a temporary file and a rename, so a reader (or a crash) sees the
old content or the new one, never half of it. Failures are counted, not raised: state files make restarts nicer,
they are not where data is kept.
"""
from __future__ import annotations

import logging
import queue
import threading
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)


class StateWriter:
    def __init__(self) -> None:
        self._q: "queue.Queue[Optional[tuple[str, Path, str]]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.failures = 0

    def replace(self, path: Path, text: str) -> None:
        """Make the file hold `text` (written to a temporary file, then renamed over it)."""
        self._put(("replace", path, text))

    def append(self, path: Path, text: str) -> None:
        """Add `text` to the end of the file (created when missing)."""
        self._put(("append", path, text))

    def flush(self) -> None:
        """Wait until every request made so far is on disk (for shutdown and tests; blocks)."""
        if self._thread is not None:
            self._q.join()

    def close(self) -> None:
        if self._thread is not None:
            self._q.put(None)
            self._thread.join(timeout=10)
            self._thread = None

    def _put(self, item: tuple[str, Path, str]) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="state-writer", daemon=True)
                self._thread.start()
        self._q.put(item)

    def _run(self) -> None:
        while True:
            item = self._q.get()
            try:
                if item is None:
                    return
                op, path, text = item
                path.parent.mkdir(parents=True, exist_ok=True)
                if op == "append":
                    with path.open("a", encoding="utf-8") as f:
                        f.write(text)
                else:
                    tmp = path.with_name(path.name + ".tmp")
                    tmp.write_text(text, encoding="utf-8")
                    tmp.replace(path)
            except OSError as e:
                self.failures += 1
                if self.failures <= 3:
                    log.warning("state file not written: %s", e)
            finally:
                self._q.task_done()
