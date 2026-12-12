# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, version 3 of the License.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""Owned reader / writer threads of a frame interpolation (used by RIFE). Pure Python.

Both queues are bounded. Every blocking queue operation is a short timed wait, so cancellation, a worker error or an
error on the calling thread can never leave a thread stuck on a full or empty queue. ``close()`` returns only after
both threads have terminated.
"""

import queue
import threading

class FrameIOError(OSError):
    """An interpolation frame could not be read or written."""


_END = object()
_POLL = 0.05  # seconds


class FrameWorkers:
    def __init__(self, names, load, write, cancel=None, maxsize=500):
        """``load(name) -> frame`` runs on the reader thread, ``write(index, frame)`` on the writer thread."""
        self._names, self._load, self._write_fn, self._cancel = names, load, write, cancel
        self._read_queue = queue.Queue(maxsize=maxsize)
        self._write_queue = queue.Queue(maxsize=maxsize)
        self._stop = threading.Event()
        self._error = None
        self._reader = threading.Thread(target=self._guard, args=(self._read_all,), name="deforum-interp-reader")
        self._writer = threading.Thread(target=self._guard, args=(self._write_all,), name="deforum-interp-writer")
        self._reader.start()
        self._writer.start()

    # -- worker threads -------------------------------------------------------------------------------------------
    def _guard(self, work):
        try:
            work()
        except BaseException as exc:  # reported to the calling thread by _check()
            self._error = self._error or exc
            self._stop.set()

    def _put(self, target, item):
        while not self._stop.is_set():
            try:
                target.put(item, timeout=_POLL)
                return True
            except queue.Full:
                pass
        return False

    def _read_all(self):
        for name in self._names:
            if self._stop.is_set() or not self._put(self._read_queue, self._load(name)):
                return
        self._put(self._read_queue, _END)

    def _write_all(self):
        index = 0
        while not self._stop.is_set():
            try:
                item = self._write_queue.get(timeout=_POLL)
            except queue.Empty:
                continue
            if item is _END:
                return
            self._write_fn(index, item)
            index += 1

    # -- calling thread -------------------------------------------------------------------------------------------
    def _check(self):
        if self._cancel is not None:
            self._cancel.raise_if_cancelled()
        if self._error is not None:
            raise RuntimeError(f"Interpolation worker failed: {self._error}") from self._error

    def read(self):
        """Next frame, or None after the last one."""
        while True:
            self._check()
            try:
                item = self._read_queue.get(timeout=_POLL)
            except queue.Empty:
                continue
            return None if item is _END else item

    def write(self, frame):
        while True:
            self._check()
            try:
                self._write_queue.put(frame, timeout=_POLL)
                return
            except queue.Full:
                pass

    def finish(self):
        """Normal end: returns only after every accepted frame has been written and the writer has stopped."""
        self.write(_END)
        while self._writer.is_alive():
            self._check()
            self._writer.join(_POLL)
        self._check()

    def close(self):
        """Stop both threads (discarding queued work) and wait for them. Safe to call after finish()."""
        self._stop.set()
        self._reader.join()
        self._writer.join()
        for pending in (self._read_queue, self._write_queue):
            with pending.mutex:
                pending.queue.clear()

    def alive(self):
        return self._reader.is_alive() or self._writer.is_alive()
