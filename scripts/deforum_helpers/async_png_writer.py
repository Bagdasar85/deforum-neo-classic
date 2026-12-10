# Copyright (C) 2023 Deforum LLC
#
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

# Contact the authors: https://deforum.github.io/

"""Bounded asynchronous PNG writer for the Legacy 2D/3D render path.

PNG encoding and disk writes are moved to background threads so they overlap with diffusion.

* One writer instance per generation job (no global singleton); owned via ``root.async_png_writer``.
* Two worker threads, a queue bounded to 8 tasks (producers block when it is full).
* The encoded bytes are identical to the synchronous ``cv2.imwrite`` / ``PIL.Image.save`` output: default OpenCV and
  Pillow PNG settings are used and no compression tuning is applied.
* Each frame is written to ``<name>.png.part`` and published with ``os.replace`` so a final ``.png`` is never visible
  while incomplete.

Ownership contract: the producer hands an image over and must not mutate it afterwards. The Legacy render loop only
ever rebinds image variables to freshly created arrays/PIL images (warps, blends, colour conversions all return new
objects), so no defensive copy is made. Callers that cannot guarantee this must pass a copy.
"""

import os
import queue
import threading
import time
from io import BytesIO

import cv2

NUM_WORKERS = 2
QUEUE_CAPACITY = 8
PART_SUFFIX = ".part"  # applied to the final path, e.g. frame.png -> frame.png.part


def should_use_async_png_writer(setting_enabled, animation_mode, use_experimental_render_core, store_frames_in_ram):
    """Activation rule: enabled setting, Legacy 2D/3D only, and not the experimental core or RAM frame storage."""
    return bool(setting_enabled) \
        and animation_mode in ('2D', '3D') \
        and not use_experimental_render_core \
        and not store_frames_in_ram


class AsyncPngWriteError(RuntimeError):
    """Raised when one or more background PNG writes failed (or the writer cannot accept work)."""


class AsyncPngWriter:
    def __init__(self, num_workers=NUM_WORKERS, queue_capacity=QUEUE_CAPACITY):
        self._queue = queue.Queue(maxsize=queue_capacity)
        self._cond = threading.Condition()
        self._next_seq = 0          # sequence number of the last accepted task
        self._pending = set()       # sequence numbers accepted but not yet finished (success or failure)
        self._errors = []           # list of (path, exception)
        self._closed = False
        self._shutdown_done = False
        self._putting = 0           # accepted submissions that have not yet finished their queue.put()
        self._stops_sent = 0        # stop signals already inserted (never exceeds the worker count)
        self._shutdown_lock = threading.Lock()  # serialises concurrent shutdown() callers
        # Timing statistics (perf_counter seconds), guarded by self._cond. See stats().
        self._worker_seconds = 0.0          # cumulative _write() execution time over all workers
        self._producer_wait_seconds = 0.0   # cumulative time producers were blocked in queue.put()
        self._writes_completed = 0
        self._writes_failed = 0
        self._workers = []
        for n in range(num_workers):
            t = threading.Thread(target=self._worker_loop, name=f"deforum-png-writer-{n}", daemon=True)
            t.start()
            self._workers.append(t)

    # ------------------------------------------------------------------ producer API

    def submit_cv2(self, image, path):
        """Queue an OpenCV (numpy) image; encoded with ``cv2.imencode('.png', image)``."""
        self._submit(("cv2", image, path))

    def submit_pil(self, image, path):
        """Queue a PIL image; encoded with ``image.save(BytesIO, format='PNG')``."""
        image.load()  # make sure no lazy file access happens on a worker thread
        self._submit(("pil", image, path))

    def snapshot(self):
        """Marker covering every write accepted so far; pass it to :meth:`wait_for`."""
        with self._cond:
            return self._next_seq

    def wait_for(self, snapshot, timeout=None):
        """Block until every write accepted up to ``snapshot`` has finished (published or failed).

        Returns True if they all finished, False on timeout. Use :meth:`has_errors` afterwards to see whether
        any write failed.
        """
        with self._cond:
            return self._cond.wait_for(lambda: not self._pending or min(self._pending) > snapshot, timeout)

    def drain(self, timeout=None):
        """Wait for all accepted writes. Returns True if everything finished, False on timeout."""
        return self.wait_for(self.snapshot(), timeout)

    def stats(self):
        """Thread-safe snapshot of the timing statistics.

        ``worker_seconds``: cumulative execution time of ``_write()`` (encode + disk publish) summed over all workers.
        Workers run concurrently with the producer and with each other, so this is worker activity, not wall time.
        It is added in the same critical section that marks a write finished, so after :meth:`drain` it is complete.
        ``producer_wait_seconds``: cumulative time producers were blocked on the full bounded queue (backpressure).
        """
        with self._cond:
            return {
                "worker_seconds": self._worker_seconds,
                "producer_wait_seconds": self._producer_wait_seconds,
                "writes_completed": self._writes_completed,
                "writes_failed": self._writes_failed,
            }

    def has_errors(self):
        with self._cond:
            return bool(self._errors)

    @property
    def errors(self):
        with self._cond:
            return list(self._errors)

    def raise_if_failed(self):
        with self._cond:
            self._raise_if_failed_locked()

    def shutdown(self, timeout=None):
        """Stop accepting work, let accepted writes finish and join the workers. Idempotent.

        ``timeout`` is one total deadline (``time.monotonic``) covering: waiting for in-flight submissions, inserting
        the stop signals and joining the workers. Returns True only if every worker thread has exited; on timeout it
        returns False and a later call continues where this one stopped (stop signals are never duplicated).
        """
        deadline = None if timeout is None else time.monotonic() + timeout

        def remaining():
            return None if deadline is None else max(0.0, deadline - time.monotonic())

        with self._cond:
            if self._shutdown_done:
                return True
            self._closed = True  # from now on no new submission is accepted
            # submissions accepted earlier may still be blocked in queue.put(): they must land before the stop signals
            if not self._cond.wait_for(lambda: self._putting == 0, remaining()):
                return False

        if not self._shutdown_lock.acquire(timeout=-1 if deadline is None else remaining()):
            return False
        try:
            while self._stops_sent < len(self._workers):
                try:
                    self._queue.put(None, timeout=remaining())
                except queue.Full:
                    return False
                self._stops_sent += 1
            for t in self._workers:
                t.join(remaining())
            if any(t.is_alive() for t in self._workers):
                return False
            with self._cond:
                self._shutdown_done = True
            return True
        finally:
            self._shutdown_lock.release()

    # ------------------------------------------------------------------ internals

    def _submit(self, task):
        with self._cond:
            if self._closed:
                raise AsyncPngWriteError("PNG writer is shut down")
            if self._errors:  # fail fast: do not keep rendering frames that cannot be saved
                self._raise_if_failed_locked()
            self._next_seq += 1
            seq = self._next_seq
            self._pending.add(seq)
            self._putting += 1
        put_started = time.perf_counter()
        try:
            self._queue.put((seq,) + task)  # blocks while the queue is full (backpressure)
        except BaseException:
            self._finish(seq, None, None)
            raise
        finally:
            waited = time.perf_counter() - put_started
            with self._cond:
                self._producer_wait_seconds += waited
                self._putting -= 1
                self._cond.notify_all()

    def _raise_if_failed_locked(self):
        if not self._errors:
            return
        first_path, first_exc = self._errors[0]
        raise AsyncPngWriteError(
            f"{len(self._errors)} PNG write(s) failed; first: {first_path}: {type(first_exc).__name__}: {first_exc}"
        ) from first_exc

    def _finish(self, seq, path, exc, worked=None):
        with self._cond:
            if worked is not None:  # a worker executed _write(); accounted atomically with the pending removal
                self._worker_seconds += worked
                if exc is None:
                    self._writes_completed += 1
                else:
                    self._writes_failed += 1
            if exc is not None:
                self._errors.append((path, exc))
            self._pending.discard(seq)
            self._cond.notify_all()

    def _worker_loop(self):
        while True:
            item = self._queue.get()
            if item is None:
                return
            seq, kind, image, path = item
            exc = None
            started = time.perf_counter()
            try:
                self._write(kind, image, path)
            except BaseException as e:  # record everything; the worker itself must survive
                exc = e
            finally:
                worked = time.perf_counter() - started
                del image, item  # release the frame as soon as it is written
            self._finish(seq, path, exc, worked)

    @staticmethod
    def _encode(kind, image):
        if kind == "cv2":
            ok, buf = cv2.imencode(".png", image)
            if not ok:
                raise IOError("cv2.imencode failed to encode PNG")
            return buf.tobytes()
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    def _write(self, kind, image, path):
        data = self._encode(kind, image)
        tmp_path = path + PART_SUFFIX
        try:
            with open(tmp_path, "wb") as f:
                f.write(data)
            os.replace(tmp_path, path)
        except BaseException:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            raise
