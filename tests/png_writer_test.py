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

"""Unit tests for the asynchronous PNG writer. No Forge installation is required."""

import importlib.util
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from PIL import Image

HELPERS = Path(__file__).resolve().parent.parent / "scripts" / "deforum_helpers"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"_png_writer_test_{name}", HELPERS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


apw = _load("async_png_writer")
save_images = _load("save_images")


@pytest.fixture(scope="session", autouse=True)
def start_server():
    """Override the API-test fixture from conftest.py: these tests are isolated and need no running Forge server."""
    yield


def writer_threads():
    return [t for t in threading.enumerate() if t.name.startswith("deforum-png-writer-")]


@pytest.fixture(autouse=True)
def no_leaked_threads():
    yield
    deadline = time.time() + 5
    while writer_threads() and time.time() < deadline:
        time.sleep(0.01)
    assert writer_threads() == [], "writer threads leaked after test"


@pytest.fixture
def writer():
    w = apw.AsyncPngWriter()
    yield w
    w.shutdown(10)


def cv2_image(seed=0, dtype=np.uint8, size=(48, 64)):
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 256, size=(*size, 3), dtype=np.uint8)
    return img if dtype == np.uint8 else img.astype(dtype)


def pil_image(seed=0, size=(64, 48)):
    rng = np.random.default_rng(seed)
    return Image.fromarray(rng.integers(0, 256, size=(size[1], size[0], 3), dtype=np.uint8), "RGB")


def read_bytes(p):
    return Path(p).read_bytes()


# --------------------------------------------------------------------------- byte / pixel equality

def test_pil_bytes_match_sync_save(writer, tmp_path):
    img = pil_image(1)
    img.save(tmp_path / "sync.png")
    writer.submit_pil(img, str(tmp_path / "async.png"))
    assert writer.drain(10)
    writer.raise_if_failed()
    assert read_bytes(tmp_path / "async.png") == read_bytes(tmp_path / "sync.png")
    assert np.array_equal(np.array(Image.open(tmp_path / "async.png")), np.array(img))


def test_pil_with_metadata_and_modes_match_sync_save(writer, tmp_path):
    for n, img in enumerate([pil_image(2).convert("L"), pil_image(3).convert("RGBA")]):
        img.save(tmp_path / f"s{n}.png")
        writer.submit_pil(img, str(tmp_path / f"a{n}.png"))
    assert writer.drain(10)
    for n in range(2):
        assert read_bytes(tmp_path / f"a{n}.png") == read_bytes(tmp_path / f"s{n}.png")


@pytest.mark.parametrize("dtype", [np.uint8, np.float64])
def test_cv2_bytes_match_sync_imwrite(writer, tmp_path, dtype):
    img = cv2_image(4, dtype)
    ok = cv2.imwrite(str(tmp_path / "sync.png"), img)
    writer.submit_cv2(img, str(tmp_path / "async.png"))
    assert writer.drain(10)
    if not ok:  # OpenCV could not write this input synchronously either: the async path must fail the same way
        assert writer.has_errors()
        assert not (tmp_path / "async.png").exists()
        return
    writer.raise_if_failed()
    assert read_bytes(tmp_path / "async.png") == read_bytes(tmp_path / "sync.png")
    assert np.array_equal(cv2.imread(str(tmp_path / "async.png")), cv2.imread(str(tmp_path / "sync.png")))


def test_cv2_blended_float_frame_like_cadence(writer, tmp_path):
    # the render loop blends two uint8 frames: img = prev * (1 - t) + next * t  (float64)
    img = cv2_image(5).astype(np.float64) * 0.7 + cv2_image(6).astype(np.float64) * 0.3
    cv2.imwrite(str(tmp_path / "sync.png"), img)
    writer.submit_cv2(img, str(tmp_path / "async.png"))
    assert writer.drain(10)
    writer.raise_if_failed()
    assert read_bytes(tmp_path / "async.png") == read_bytes(tmp_path / "sync.png")


# --------------------------------------------------------------------------- names, atomicity

def test_filenames_and_indices_preserved(writer, tmp_path):
    names = [f"20260101120000_{i:09}.png" for i in range(20)]
    for i, name in enumerate(names):
        writer.submit_cv2(cv2_image(i), str(tmp_path / name))
    assert writer.drain(20)
    writer.raise_if_failed()
    assert sorted(os.listdir(tmp_path)) == names
    for i, name in enumerate(names):
        assert np.array_equal(cv2.imread(str(tmp_path / name)), cv2_image(i))


def test_final_png_never_visible_while_incomplete(tmp_path):
    seen = []
    release = threading.Event()
    real_replace = os.replace

    class SlowWriter(apw.AsyncPngWriter):
        def _write(self, kind, image, path):
            # emulate a slow disk: observe the directory right before publication
            orig = os.replace

            def slow_replace(src, dst):
                seen.append((os.path.exists(path), os.path.exists(path + ".part")))
                release.wait(5)
                return orig(src, dst)
            apw.os.replace = slow_replace
            try:
                return super()._write(kind, image, path)
            finally:
                apw.os.replace = orig

    w = SlowWriter(num_workers=1)
    try:
        target = str(tmp_path / "f.png")
        w.submit_cv2(cv2_image(0), target)
        deadline = time.time() + 5
        while not seen and time.time() < deadline:
            time.sleep(0.01)
        assert seen == [(False, True)]  # .part exists, final does not
        assert not os.path.exists(target)
        release.set()
        assert w.drain(10)
        assert os.path.exists(target) and not os.path.exists(target + ".part")
    finally:
        release.set()
        w.shutdown(10)
        assert os.replace is real_replace


def test_temp_file_cleaned_up_on_failure(writer, tmp_path, monkeypatch):
    def boom(src, dst):
        raise PermissionError("locked")
    monkeypatch.setattr(apw.os, "replace", boom)
    writer.submit_cv2(cv2_image(0), str(tmp_path / "f.png"))
    assert writer.drain(10)
    monkeypatch.undo()
    assert os.listdir(tmp_path) == []  # neither .png nor .png.part left behind
    with pytest.raises(apw.AsyncPngWriteError, match="locked"):
        writer.raise_if_failed()


# --------------------------------------------------------------------------- queue / backpressure

def test_constants():
    assert apw.NUM_WORKERS == 2 and apw.QUEUE_CAPACITY == 8
    w = apw.AsyncPngWriter()
    try:
        assert len(writer_threads()) == 2
        assert w._queue.maxsize == 8
    finally:
        w.shutdown(10)


def test_bounded_queue_backpressure(tmp_path):
    gate = threading.Event()
    in_flight = []

    class GatedWriter(apw.AsyncPngWriter):
        def _write(self, kind, image, path):
            in_flight.append(path)
            gate.wait(10)
            return super()._write(kind, image, path)

    w = GatedWriter()
    accepted = []

    def produce():
        for i in range(30):
            w.submit_cv2(cv2_image(i, size=(8, 8)), str(tmp_path / f"{i:03}.png"))
            accepted.append(i)

    t = threading.Thread(target=produce)
    t.start()
    try:
        time.sleep(0.5)
        # 2 tasks held by the workers + 8 queued = 10 accepted, the 11th submit is blocked
        assert len(accepted) <= apw.NUM_WORKERS + apw.QUEUE_CAPACITY + 1
        assert t.is_alive()
        assert w._queue.qsize() <= apw.QUEUE_CAPACITY
        gate.set()
        t.join(10)
        assert not t.is_alive() and len(accepted) == 30
        assert w.drain(10)
        w.raise_if_failed()
        assert len(os.listdir(tmp_path)) == 30
    finally:
        gate.set()
        t.join(10)
        w.shutdown(10)


# --------------------------------------------------------------------------- snapshot / preview

def test_snapshot_wait_covers_only_earlier_writes(tmp_path):
    gate = threading.Event()

    class GatedWriter(apw.AsyncPngWriter):
        def _write(self, kind, image, path):
            if path.endswith("late.png"):
                gate.wait(10)
            return super()._write(kind, image, path)

    w = GatedWriter()
    try:
        for i in range(3):
            w.submit_cv2(cv2_image(i, size=(8, 8)), str(tmp_path / f"{i}.png"))
        snap = w.snapshot()
        w.submit_cv2(cv2_image(9, size=(8, 8)), str(tmp_path / "late.png"))  # accepted after the snapshot
        assert w.wait_for(snap, 10)
        assert all((tmp_path / f"{i}.png").exists() for i in range(3))
        assert not w.drain(0.2)  # the late write is still blocked
        gate.set()
        assert w.drain(10)
    finally:
        gate.set()
        w.shutdown(10)


def test_wait_for_times_out_and_reports_false(tmp_path):
    gate = threading.Event()

    class GatedWriter(apw.AsyncPngWriter):
        def _write(self, kind, image, path):
            gate.wait(10)
            return super()._write(kind, image, path)

    w = GatedWriter()
    try:
        w.submit_cv2(cv2_image(0, size=(8, 8)), str(tmp_path / "a.png"))
        assert w.wait_for(w.snapshot(), 0.1) is False
    finally:
        gate.set()
        w.shutdown(10)


# --------------------------------------------------------------------------- failures

def test_worker_failure_propagates_and_is_not_success(writer, tmp_path):
    writer.submit_cv2(cv2_image(0), str(tmp_path / "ok.png"))
    writer.submit_cv2(cv2_image(1), str(tmp_path / "missing_dir" / "bad.png"))
    writer.submit_cv2(cv2_image(2), str(tmp_path / "ok2.png"))
    assert writer.drain(10)
    assert writer.has_errors()
    assert [Path(p).name for p, _ in writer.errors] == ["bad.png"]
    with pytest.raises(apw.AsyncPngWriteError, match="bad.png"):
        writer.raise_if_failed()
    assert (tmp_path / "ok.png").exists() and (tmp_path / "ok2.png").exists()  # other frames still published


def test_encode_failure_is_recorded(writer, tmp_path):
    writer.submit_cv2(np.zeros((0, 0, 3), np.uint8), str(tmp_path / "empty.png"))
    assert writer.drain(10)
    assert writer.has_errors()
    assert os.listdir(tmp_path) == []


def test_submit_fails_fast_after_error(writer, tmp_path):
    writer.submit_cv2(cv2_image(0), str(tmp_path / "nodir" / "bad.png"))
    assert writer.drain(10)
    with pytest.raises(apw.AsyncPngWriteError):
        writer.submit_cv2(cv2_image(1), str(tmp_path / "next.png"))


def test_submit_after_shutdown_rejected(tmp_path):
    w = apw.AsyncPngWriter()
    assert w.shutdown(10)
    with pytest.raises(apw.AsyncPngWriteError):
        w.submit_cv2(cv2_image(0), str(tmp_path / "x.png"))


# --------------------------------------------------------------------------- lifecycle

def test_shutdown_joins_workers_drains_accepted_and_is_idempotent(tmp_path):
    w = apw.AsyncPngWriter()
    for i in range(12):
        w.submit_cv2(cv2_image(i, size=(16, 16)), str(tmp_path / f"{i:03}.png"))
    assert w.shutdown(20) is True
    assert writer_threads() == []
    assert len(os.listdir(tmp_path)) == 12  # accepted writes were completed, not dropped
    assert w.shutdown(5) is True  # second call is harmless


class _Gated(apw.AsyncPngWriter):
    """Writer whose workers block inside _write until ``gate`` is set; ``started`` counts workers inside _write."""

    def __init__(self, *a, **k):
        self.gate = threading.Event()
        self.started = threading.Semaphore(0)
        super().__init__(*a, **k)

    def _write(self, kind, image, path):
        self.started.release()
        self.gate.wait(20)
        return super()._write(kind, image, path)


def _wait_for(cond, timeout=5):
    deadline = time.monotonic() + timeout
    while not cond() and time.monotonic() < deadline:
        time.sleep(0.005)
    return cond()


def _stops_in_queue(w):
    return sum(1 for item in list(w._queue.queue) if item is None)


def test_shutdown_full_queue_blocked_worker_times_out_then_completes(tmp_path):
    w = _Gated()
    try:
        total = apw.NUM_WORKERS + apw.QUEUE_CAPACITY
        for i in range(apw.NUM_WORKERS):
            w.submit_cv2(cv2_image(i, size=(8, 8)), str(tmp_path / f"{i:03}.png"))
        for _ in range(apw.NUM_WORKERS):
            assert w.started.acquire(timeout=5)  # both workers are now stuck inside _write
        for i in range(apw.NUM_WORKERS, total):
            w.submit_cv2(cv2_image(i, size=(8, 8)), str(tmp_path / f"{i:03}.png"))
        assert w._queue.full()
        t0 = time.monotonic()
        assert w.shutdown(0.3) is False  # cannot even insert the stop signals; must not block forever
        assert time.monotonic() - t0 < 1.5
        assert _stops_in_queue(w) == 0
        with pytest.raises(apw.AsyncPngWriteError):
            w.submit_cv2(cv2_image(0), str(tmp_path / "late.png"))  # closed immediately
        w.gate.set()
        assert w.shutdown(15) is True
        assert writer_threads() == []
        assert sorted(os.listdir(tmp_path)) == [f"{i:03}.png" for i in range(total)]
        w.raise_if_failed()
    finally:
        w.gate.set()
        w.shutdown(15)


def test_shutdown_timeout_is_one_total_deadline(tmp_path):
    w = _Gated()
    try:
        for i in range(apw.NUM_WORKERS):
            w.submit_cv2(cv2_image(i, size=(8, 8)), str(tmp_path / f"{i}.png"))
        for _ in range(apw.NUM_WORKERS):
            assert w.started.acquire(timeout=5)
        timeout = 0.4
        t0 = time.monotonic()
        assert w.shutdown(timeout) is False
        elapsed = time.monotonic() - t0
        assert elapsed >= timeout * 0.9
        assert elapsed < timeout * 1.6  # per-thread timeouts would give ~ timeout * NUM_WORKERS (0.8)
        w.gate.set()
        assert w.shutdown(15) is True
        assert len(os.listdir(tmp_path)) == apw.NUM_WORKERS
    finally:
        w.gate.set()
        w.shutdown(15)


def test_shutdown_does_not_strand_submission_blocked_in_put(tmp_path):
    w = _Gated(num_workers=1, queue_capacity=1)
    result = {}
    try:
        w.submit_cv2(cv2_image(0, size=(8, 8)), str(tmp_path / "0.png"))
        assert w.started.acquire(timeout=5)  # the worker holds frame 0
        w.submit_cv2(cv2_image(1, size=(8, 8)), str(tmp_path / "1.png"))  # fills the queue

        def producer():
            try:
                w.submit_cv2(cv2_image(2, size=(8, 8)), str(tmp_path / "2.png"))  # blocks in queue.put
                result["submit"] = "accepted"
            except apw.AsyncPngWriteError:
                result["submit"] = "rejected"

        p = threading.Thread(target=producer)
        p.start()
        assert _wait_for(lambda: w.snapshot() == 3 and w._putting == 1)  # accepted, blocked in put()
        s = threading.Thread(target=lambda: result.update(shutdown=w.shutdown(15)))
        s.start()
        assert _wait_for(lambda: w._closed)
        time.sleep(0.1)
        assert s.is_alive() and "shutdown" not in result  # shutdown waits for the in-flight submission
        assert _stops_in_queue(w) == 0  # no stop signal overtook it
        w.gate.set()
        p.join(15)
        s.join(15)
        assert not p.is_alive() and not s.is_alive()
        assert result == {"submit": "accepted", "shutdown": True}
        assert sorted(os.listdir(tmp_path)) == ["0.png", "1.png", "2.png"]
        w.raise_if_failed()
        assert w._queue.empty()
    finally:
        w.gate.set()
        w.shutdown(15)


def test_repeated_shutdown_after_timeout_does_not_duplicate_stop_signals(tmp_path):
    w = _Gated()
    try:
        for i in range(apw.NUM_WORKERS):
            w.submit_cv2(cv2_image(i, size=(8, 8)), str(tmp_path / f"{i}.png"))
        for _ in range(apw.NUM_WORKERS):
            assert w.started.acquire(timeout=5)
        for _ in range(4):
            assert w.shutdown(0.05) is False  # never falsely reports completion
            assert w._shutdown_done is False
            assert _stops_in_queue(w) == apw.NUM_WORKERS
            assert w._stops_sent == apw.NUM_WORKERS
        w.gate.set()
        assert w.shutdown(15) is True
        assert w._shutdown_done is True
        assert w._stops_sent == apw.NUM_WORKERS
        assert w.shutdown(1) is True
    finally:
        w.gate.set()
        w.shutdown(15)


def test_repeated_writer_lifecycle(tmp_path):
    for run in range(5):
        w = apw.AsyncPngWriter()
        out = tmp_path / f"run{run}"
        out.mkdir()
        for i in range(6):
            w.submit_pil(pil_image(i), str(out / f"{i}.png"))
        assert w.drain(10)
        w.raise_if_failed()
        assert w.shutdown(10)
        assert writer_threads() == []
        assert len(os.listdir(out)) == 6


def test_writers_are_independent_instances(tmp_path):
    a, b = apw.AsyncPngWriter(), apw.AsyncPngWriter()
    try:
        assert a is not b and a._queue is not b._queue
        a.submit_cv2(cv2_image(0), str(tmp_path / "nodir" / "bad.png"))
        assert a.drain(10) and a.has_errors()
        assert not b.has_errors()
    finally:
        a.shutdown(10)
        b.shutdown(10)


# --------------------------------------------------------------------------- activation / sync fallback

@pytest.mark.parametrize("enabled,mode,experimental,ram,expected", [
    (True, "2D", False, False, True),
    (True, "3D", False, False, True),
    (False, "2D", False, False, False),   # setting off (default)
    (True, "2D", True, False, False),     # experimental render core
    (True, "3D", False, True, False),     # store frames in RAM
    (True, "Video Input", False, False, False),
    (True, "Interpolation", False, False, False),
    (True, "Wan Video", False, False, False),
    (True, "None", False, False, False),
])
def test_activation_conditions(enabled, mode, experimental, ram, expected):
    assert apw.should_use_async_png_writer(enabled, mode, experimental, ram) is expected


def _args(tmp_path):
    return SimpleNamespace(outdir=str(tmp_path))


def test_save_image_without_writer_is_synchronous(tmp_path):
    img = pil_image(7)
    root = SimpleNamespace(frames_cache=[])
    save_images.save_image(img, "PIL", "a.png", _args(tmp_path), SimpleNamespace(store_frames_in_ram=False), root)
    assert (tmp_path / "a.png").exists()  # written before save_image returned
    img.save(tmp_path / "ref.png")
    assert read_bytes(tmp_path / "a.png") == read_bytes(tmp_path / "ref.png")


def test_save_image_with_writer_uses_async_path(writer, tmp_path):
    img = pil_image(8)
    root = SimpleNamespace(frames_cache=[], async_png_writer=writer)
    save_images.save_image(img, "PIL", "b.png", _args(tmp_path), SimpleNamespace(store_frames_in_ram=False), root)
    assert writer.drain(10)
    img.save(tmp_path / "ref.png")
    assert read_bytes(tmp_path / "b.png") == read_bytes(tmp_path / "ref.png")


def test_save_image_ram_branch_unchanged_even_with_writer(writer, tmp_path):
    img = pil_image(9)
    root = SimpleNamespace(frames_cache=[], async_png_writer=writer)
    save_images.save_image(img, "PIL", "c.png", _args(tmp_path), SimpleNamespace(store_frames_in_ram=True), root)
    assert os.listdir(tmp_path) == []
    assert root.frames_cache == [{'path': os.path.join(str(tmp_path), "c.png"), 'image': img, 'image_type': 'PIL'}]
    assert writer.snapshot() == 0  # nothing was submitted
