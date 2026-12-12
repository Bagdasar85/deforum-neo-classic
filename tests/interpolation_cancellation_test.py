"""Job lifecycle, contextual action button and cooperative interpolation cancellation (no Forge runtime, no GPU).

The RIFE and FILM tests run the real engine code on CPU with a fake model in place of the network and a fake FFmpeg.
Run: python -m pytest --noconftest tests/interpolation_cancellation_test.py
"""

import json
import shutil
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from generation_report_test import Harness, _text

REPO = Path(__file__).resolve().parent.parent
HELPERS = REPO / "scripts" / "deforum_helpers"


@pytest.fixture(scope="session", autouse=True)
def start_server():
    yield


def _load(name):
    import importlib.util
    spec = importlib.util.spec_from_file_location("_uut_" + name, HELPERS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lc = _load("job_lifecycle")
io = _load("interpolation_io")
po = _load("partial_output")

TS = "20260101000000"


def interp_threads():
    return [t for t in threading.enumerate() if t.name.startswith("deforum-interp")]


# --------------------------------------------------------------------------- lifecycle

def test_interrupt_is_job_scoped_idempotent_and_only_while_generating():
    reg, stops = lc.JobRegistry(), []
    job = reg.start("task(a)")
    assert reg.request_interrupt("task(a)", lambda: stops.append(1)) and reg.request_interrupt("task(a)", lambda: stops.append(1))
    assert stops == [1] and reg.status("task(a)")["phase"] == lc.STOPPING
    reg.set_phase(job, lc.SAVING)
    assert not reg.request_interrupt("task(a)", lambda: stops.append(2))
    reg.set_phase(job, lc.GENERATING)  # next batch item: the stop still applies
    assert reg.status("task(a)")["phase"] == lc.STOPPING
    reg.finish(job)
    assert reg.status("task(a)")["phase"] == lc.DONE and not reg.request_interrupt("task(a)", lambda: stops.append(3))
    job = reg.start("task(b)")
    assert not reg.request_interrupt("task(a)", lambda: stops.append(4))  # late request of the previous job
    assert stops == [1] and not job.stop_requested and reg.status("task(b)")["phase"] == lc.GENERATING
    reg.finish(job)


def test_stop_of_a_queued_job_does_not_touch_the_running_one():
    reg, stops = lc.JobRegistry(), []
    running = reg.start("task(a)")
    assert reg.request_interrupt("task(queued)", lambda: stops.append(1))
    assert stops == [] and reg.status("task(a)")["phase"] == lc.GENERATING and reg.status("task(queued)")["phase"] == lc.STOPPING
    reg.finish(running)
    job = reg.start("task(queued)")
    assert job.stop_requested and reg.status("task(queued)")["phase"] == lc.STOPPING
    reg.finish(job)


def test_external_interrupt_is_reported():
    reg = lc.JobRegistry()
    job = reg.start("task(a)")
    assert reg.status("task(a)", lambda: True)["phase"] == lc.STOPPING
    reg.finish(job)


def test_cancel_token_commit_and_no_leak():
    reg = lc.JobRegistry()
    job = reg.start("task(a)")
    assert not reg.request_cancel_interpolation("task(a)")  # not interpolating
    token = reg.begin_interpolation(job)
    assert not reg.request_cancel_interpolation("task(zzz)")
    assert reg.request_cancel_interpolation("task(a)") and reg.request_cancel_interpolation("task(a)")
    assert token.cancelled() and reg.status("task(a)")["phase"] == lc.CANCELLING
    with pytest.raises(lc.InterpolationCancelled):
        token.commit()
    second = reg.begin_interpolation(job)
    assert not second.cancelled()
    second.commit()  # stitching started: too late to cancel
    assert not reg.request_cancel_interpolation("task(a)") and not second.cancelled()
    reg.finish(job)


def test_jobs_never_overlap():
    reg, order = lc.JobRegistry(), []
    first = reg.start("task(a)")
    thread = threading.Thread(target=lambda: (order.append("second"), reg.finish(reg.start("task(b)")), order.append("second done")))
    thread.start()
    time.sleep(0.2)
    order.append("first done")
    reg.finish(first)
    thread.join(5)
    assert order == ["second", "first done", "second done"]


def test_routes():
    fastapi = pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    app, reg = fastapi.FastAPI(), lc.JobRegistry()
    state = SimpleNamespace(interrupted=False)
    state.interrupt = lambda: setattr(state, "interrupted", True)
    lc.register_routes(app, state, reg)
    lc.register_routes(app, state, reg)  # UI reload: registered once
    assert len([r for r in app.routes if r.path.startswith(lc.ROUTE)]) == 6
    client = TestClient(app)
    job = reg.start("task(a)")
    assert client.get(lc.ROUTE, params={"id": "task(a)"}).json()["phase"] == "generating"
    assert client.post(lc.ROUTE + "/interrupt", json={"id": ""}).json()["accepted"] is False and not state.interrupted
    assert client.post(lc.ROUTE + "/cancel-interpolation", json={"id": "task(a)"}).json()["accepted"] is False
    answer = client.post(lc.ROUTE + "/interrupt", json={"id": "task(a)"}).json()
    assert answer["accepted"] and answer["phase"] == "stopping" and state.interrupted
    token = reg.begin_interpolation(job)
    assert client.post(lc.ROUTE + "/cancel-interpolation", json={"id": "task(a)"}).json()["phase"] == "cancelling"
    assert token.cancelled()
    reg.finish(job)


# --------------------------------------------------------------------------- frontend controller (real deforum.js)

def test_action_button_transitions():
    if not shutil.which("node"):
        pytest.skip("node is not available")
    proc = subprocess.run(["node", str(REPO / "tests" / "deforum_action_harness.js")], capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    f = json.loads(proc.stdout)

    def disabled(label):
        return {"button": "interrupting", "count": 1, "label": label, "enabled": False, "generate": False, "pause": None, "full": True}

    interrupt = {"button": "interrupt", "count": 1, "label": "Interrupt", "enabled": True, "generate": False,
                 "pause": ["Pause", False], "full": False}  # pause stays disabled until the renderer declares it
    cancel = {"button": "cancel_interpolation", "count": 1, "label": "Cancel interpolation", "enabled": True, "generate": False,
              "pause": None, "full": True}
    idle = {"button": None, "generate": True, "pause": None}
    assert f["submitted"] == f["queued"] == interrupt
    assert f["clicked"] == disabled("Interrupting…")  # immediately, before any backend answer
    assert f["posts_after_repeat"] == 1
    assert f["after_stale_poll"] == f["confirmed"] == f["after_progress_end_unanswered"] == disabled("Interrupting…")
    assert f["saving"] == disabled("Saving frames…") and f["finalizing"] == disabled("Finalizing video…")
    assert f["posts_late"] == 0
    assert f["interpolating"] == cancel
    assert f["cancel_clicked"] == disabled("Cancelling…") and f["cancel_posts"] == 1
    assert f["cancel_failed"] == f["cancel_rejected"] == cancel
    assert f["cancelling"] == disabled("Cancelling…")
    assert f["done_not_settled"] == disabled("Finishing…")  # Generate waits for Gradio's callback
    assert f["done"] == idle
    assert f["other_job_answer"] == interrupt and f["second_progress_end"] == {**interrupt, "pause": ["Pause", True]}
    assert f["second_unknown_after_end"] == idle


# --------------------------------------------------------------------------- RIFE worker threads

class Cancel:
    def __init__(self):
        self.event = threading.Event()

    def cancelled(self):
        return self.event.is_set()

    def raise_if_cancelled(self):
        if self.event.is_set():
            raise lc.InterpolationCancelled()

    def commit(self):
        self.raise_if_cancelled()


def test_workers_normal_order_and_termination():
    written = []
    workers = io.FrameWorkers(range(50), load=lambda n: n * 10, write=lambda i, v: written.append((i, v)), maxsize=2)
    while (frame := workers.read()) is not None:
        workers.write(frame)
    workers.finish()
    workers.close()
    assert written == [(i, i * 10) for i in range(50)] and not workers.alive()


@pytest.mark.parametrize("where", ["write", "finish"])
def test_workers_cancel_under_backpressure(where):
    release, cancel, written = threading.Event(), Cancel(), []

    def slow_write(i, v):
        release.wait(5)
        written.append(i)

    workers = io.FrameWorkers(range(100), load=lambda n: n, write=slow_write, cancel=cancel, maxsize=2)
    time.sleep(0.2)  # reader is now blocked on a full queue
    for n in range(2):
        workers.write(n)
    threading.Timer(0.2, cancel.event.set).start()
    threading.Timer(0.5, release.set).start()  # the write in progress finishes safely
    with pytest.raises(lc.InterpolationCancelled):
        if where == "write":
            while True:
                workers.write(0)
        else:
            workers.finish()
            raise AssertionError("finish must not report success")
    workers.close()
    assert not workers.alive() and interp_threads() == [] and len(written) <= 1  # queued frames were discarded


@pytest.mark.parametrize("failing", ["load", "write"])
def test_workers_errors_propagate(failing):
    def boom(*a):
        raise OSError("disk")

    workers = io.FrameWorkers(range(10), load=boom if failing == "load" else (lambda n: n),
                              write=boom if failing == "write" else (lambda i, v: None), maxsize=2)
    with pytest.raises(RuntimeError, match="disk"):
        while (frame := workers.read()) is not None:
            workers.write(frame)
        workers.finish()
    workers.close()
    assert interp_threads() == []


# --------------------------------------------------------------------------- real engines on CPU

class Engines:
    """frame_interpolation.py + the real RIFE / FILM code; the networks and FFmpeg are fakes."""

    def __init__(self, tmp_path, monkeypatch):
        torch = pytest.importorskip("torch")
        pytest.importorskip("cv2")
        import cv2
        import numpy as np
        monkeypatch.setattr(sys, "modules", dict(sys.modules))
        for name in [n for n in sys.modules if n.split(".")[0] in ("deforum_helpers", "rife", "film_interpolation", "modules")]:
            del sys.modules[name]
        monkeypatch.setattr(sys, "path", [str(HELPERS / "src")] + sys.path)

        def stub(name, path=None, **attrs):
            module = types.ModuleType(name)
            module.__dict__.update(attrs)
            if path is not None:
                module.__path__ = path
            sys.modules[name] = module

        self.units = 0            # model calls
        self.on_unit = None       # hook(call number)
        self.stitches = []
        self.stitch_error = None
        engines = self

        def unit():
            engines.units += 1
            if engines.on_unit:
                engines.on_unit(engines.units)

        class RifeModel:
            version = 4.3

            def load_model(self, *a):
                pass

            def eval(self):
                pass

            def device(self):
                pass

            def inference(self, a, b, *rest):
                unit()
                return (a + b) / 2

        class FilmModel:
            def half(self):
                return self

            def cuda(self):
                return self

            def eval(self):
                pass

            def __call__(self, a, b, dt):
                unit()
                return (a.float() + b.float()) / 2

        self.encoded = None

        def stitch(**kw):
            engines.stitches.append(kw)
            engines.encoded = len(list(Path(kw["imgs_path"]).parent.glob("*.png")))
            Path(kw["outmp4_path"]).write_bytes(b"new video")
            if engines.stitch_error:
                raise engines.stitch_error

        stub("modules", [])
        stub("modules.shared", opts=SimpleNamespace(data={}), cmd_opts=SimpleNamespace(no_half=True))
        stub("deforum_helpers", [str(HELPERS)])
        stub("deforum_helpers.rendering", [])
        stub("deforum_helpers.rendering.util", [], log_utils=SimpleNamespace(debug=print))
        stub("deforum_helpers.video_audio_utilities", ffmpeg_stitch_video=stitch, get_quick_vid_info=None, vid2frames=None,
             media_file_has_audio=None, extract_number=None)
        stub("rife.rife_new_gen.RIFE_HDv3", Model=RifeModel)
        monkeypatch.setattr(torch.jit, "load", lambda *a, **k: FilmModel())
        monkeypatch.setattr(torch.Tensor, "cuda", lambda self, *a, **k: self)
        import deforum_helpers.frame_interpolation as fi
        import deforum_helpers.partial_output as partial
        monkeypatch.setattr(partial, "probe_video", lambda path: partial.VideoInfo(frames=self.encoded))
        self.fi = fi

        self.outdir = tmp_path / "out"
        self.outdir.mkdir()
        self.models = tmp_path / "models"
        (self.models / "film_interpolation").mkdir(parents=True)
        (self.models / "film_interpolation" / "film_net_fp16.pt").write_bytes(b"x")
        rng = np.random.default_rng(0)
        for n in range(5):
            cv2.imwrite(str(self.outdir / f"{TS}_{n:09d}.png"), rng.integers(0, 255, (64, 64, 3), np.uint8))
        self.originals = self.pngs()

    def pngs(self):
        return {p.name: p.read_bytes() for p in self.outdir.glob(f"{TS}_*.png")}

    def run(self, engine, cancel=None, keep=False):
        return self.fi.process_video_interpolation(
            frame_interpolation_engine=engine, frame_interpolation_x_amount=3, frame_interpolation_slow_mo_enabled=False,
            frame_interpolation_slow_mo_amount=2, orig_vid_fps=10, deforum_models_path=str(self.models), real_audio_track=None,
            raw_output_imgs_path=str(self.outdir), img_batch_id=TS, ffmpeg_location="ff", ffmpeg_crf=1, ffmpeg_preset="p",
            keep_interp_imgs=keep, orig_vid_name=None, resolution=None, srt_path=None, cancel=cancel)

    def folders(self):
        return sorted(p.name for p in self.outdir.iterdir() if p.is_dir())


ENGINES = ["RIFE v4.6", "FILM"]


@pytest.mark.parametrize("keep", [False, True])
@pytest.mark.parametrize("engine", ENGINES)
def test_engine_normal_run(tmp_path, monkeypatch, engine, keep):
    e = Engines(tmp_path, monkeypatch)
    out = e.run(engine, cancel=Cancel(), keep=keep)
    assert Path(out).read_bytes() == b"new video" and Path(out).parent == e.outdir and len(e.stitches) == 1
    frames = e.folders()
    assert frames == ([f"interpolated_frames_{engine.split()[0].lower()}_{TS}"] if keep else [])
    if keep:
        assert len(list((e.outdir / frames[0]).glob("*.png"))) == 13  # (5 - 1) * 3 + 1
    assert e.pngs() == e.originals and interp_threads() == []


@pytest.mark.parametrize("engine", ENGINES)
def test_engine_cancel_before_start(tmp_path, monkeypatch, engine):
    e, cancel = Engines(tmp_path, monkeypatch), Cancel()
    cancel.event.set()
    with pytest.raises(lc.InterpolationCancelled):
        e.run(engine, cancel=cancel)
    assert e.units == 0 and e.stitches == [] and e.folders() == [] and e.pngs() == e.originals


@pytest.mark.parametrize("keep", [False, True])
@pytest.mark.parametrize("engine", ENGINES)
def test_engine_cancel_during_processing(tmp_path, monkeypatch, engine, keep):
    e, cancel = Engines(tmp_path, monkeypatch), Cancel()
    old = e.outdir / f"{TS}_{engine.split()[0]}_x3.mp4"
    old.write_bytes(b"old valid video")
    e.on_unit = lambda n: n == 3 and cancel.event.set()
    with pytest.raises(lc.InterpolationCancelled):
        e.run(engine, cancel=cancel, keep=keep)
    assert e.units <= 4 and e.stitches == [] and old.read_bytes() == b"old valid video" and e.pngs() == e.originals
    assert interp_threads() == []
    if keep:
        assert all(name.endswith("_cancelled") for name in e.folders())
    else:
        assert e.folders() == []
    # the next attempt is clean and complete
    e.on_unit = None
    assert Path(e.run(engine, cancel=Cancel())).read_bytes() == b"new video"


@pytest.mark.parametrize("engine", ENGINES)
def test_engine_keeps_pre_existing_folders(tmp_path, monkeypatch, engine):
    e, cancel = Engines(tmp_path, monkeypatch), Cancel()
    short = engine.split()[0].lower()
    for name in (f"tmp_{short}_folder", f"interpolated_frames_{short}_{TS}"):
        (e.outdir / name).mkdir()
        (e.outdir / name / "mine.txt").write_text("keep")
    e.on_unit = lambda n: cancel.event.set()
    with pytest.raises(lc.InterpolationCancelled):
        e.run(engine, cancel=cancel)
    assert e.folders() == [f"interpolated_frames_{short}_{TS}", f"tmp_{short}_folder"]
    assert all((e.outdir / name / "mine.txt").read_text() == "keep" for name in e.folders())


@pytest.mark.parametrize("engine", ENGINES)
def test_engine_stitch_failure_preserves_existing_video(tmp_path, monkeypatch, engine):
    e = Engines(tmp_path, monkeypatch)
    old = e.outdir / f"{TS}_{engine.split()[0]}_x3.mp4"
    old.write_bytes(b"old valid video")
    e.stitch_error = RuntimeError("ffmpeg died")
    assert e.run(engine, cancel=Cancel()) is None
    assert old.read_bytes() == b"old valid video" and not list(e.outdir.glob(".deforum_video_*"))


def test_rife_writer_error_terminates_workers(tmp_path, monkeypatch):
    e = Engines(tmp_path, monkeypatch)
    import rife.inference_video as iv
    imwrite = iv.cv2.imwrite
    monkeypatch.setattr(iv.cv2, "imwrite", lambda name, *a: False if "interpolated" in name else imwrite(name, *a))
    with pytest.raises(RuntimeError, match="Could not write"):
        iv.run_rife_new_video_infer(model="RIFE46", deforum_models_path="m", raw_output_imgs_path=str(e.outdir), img_batch_id=TS,
                                    fps=10, interp_x_amount=2)
    assert interp_threads() == [] and e.stitches == [] and e.pngs() == e.originals


# --------------------------------------------------------------------------- run_deforum

INTERP = {"frame_interpolation_engine": "RIFE v4.6", "frame_interpolation_x_amount": 2, "frame_interpolation_slow_mo_enabled": False,
          "frame_interpolation_slow_mo_amount": 2, "frame_interpolation_keep_imgs": False, "frame_interpolation_use_upscaled": False,
          "frame_interpolation_on_interrupt": True, "delete_imgs": True}


def spy(h, calls):
    """Record the phase after every transition of this run."""
    registry = h.mod.job_registry
    for name in ("set_phase", "begin_interpolation"):
        original = getattr(registry, name)

        def wrapped(job, *a, _original=original, **k):
            result = _original(job, *a, **k)
            calls.append(job.phase)
            return result

        setattr(registry, name, wrapped)
    return registry


@pytest.fixture
def job_harness(tmp_path, monkeypatch):
    def build(**kw):
        h = Harness(tmp_path, monkeypatch, video_extra=dict(INTERP), **kw)
        h.phases, h.deleted = [], []
        h.registry = spy(h, h.phases)
        h.mod.handle_imgs_deletion = lambda **k: h.deleted.append(k)
        return h

    yield build


@pytest.mark.parametrize("interrupted", [False, True])
def test_run_cancel_interpolation(job_harness, interrupted):
    h = job_harness(interrupted=interrupted)
    seen = []

    def interpolate(**kw):
        seen.append(kw["cancel"].cancelled())  # the generation interrupt never cancels the interpolation
        assert h.registry.request_cancel_interpolation("job")
        kw["cancel"].raise_if_cancelled()

    h.mod.process_video_interpolation = interpolate
    out = h.run()
    text = _text(out[3])
    assert seen == [False]
    assert f"Status: {'Interrupted' if interrupted else 'Completed'}" in text
    assert "Interpolation cancelled; PNG frames and the base video are preserved." in text
    assert h.deleted == [] and len(list(h.outdir.glob(f"{h.timestring}_00000000?.png"))) == 3 and (h.outdir / "v.mp4").read_bytes() == b"mp4"
    assert ("complete_job" in h.calls) == (not interrupted) and "fail_job" not in h.calls
    assert h.phases == ["generating", "saving", "saving", "finalizing", "interpolating", "finalizing"]
    assert h.registry.status("job")["phase"] == "done"


def test_run_without_cancel_is_unchanged_and_next_job_is_clean(job_harness):
    h = job_harness()
    results = []

    def interpolate(**kw):
        results.append(kw["cancel"].cancelled())
        if len(results) == 1:
            h.registry.request_cancel_interpolation("job")
        interpolated.write_bytes(b"mp4")
        kw["status"].update(expected=5, frames=5)
        return str(interpolated)

    h.mod.process_video_interpolation = interpolate  # an engine that never looks: the note stays truthful
    interpolated = h.outdir / "interp.mp4"
    assert "Interpolation cancelled" in _text(h.run()[3]) and h.deleted == []
    text = _text(h.run()[3])
    assert results == [False, False] and "Interpolation cancelled" not in text and len(h.deleted) == 1


def test_run_interpolation_error_is_a_warning_not_a_failure(job_harness):
    h = job_harness()

    def interpolate(**kw):
        raise RuntimeError("model broke")

    h.mod.process_video_interpolation = interpolate
    text = _text(h.run()[3])
    assert "Status: Completed · Warning" in text and "RIFE x2: Failed" in text and h.deleted == []
    assert "complete_job" in h.calls and "fail_job" not in h.calls
    assert h.registry.status("job")["phase"] == "done"


def test_run_releases_the_job_when_it_raises(job_harness):
    h = job_harness()
    h.mod._run_deforum = lambda *a: (_ for _ in ()).throw(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        h.run()
    assert h.registry.status("job")["phase"] == "done"
    h.registry.finish(h.registry.start("job"))  # not blocked


def test_run_applies_a_stop_accepted_while_queued(job_harness):
    h = job_harness()
    stops = []
    sys.modules["modules.shared"].state.interrupt = lambda: stops.append(1)
    assert h.registry.request_interrupt("job", lambda: stops.append("early"))
    h.run()
    assert stops == [1]
