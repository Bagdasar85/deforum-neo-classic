"""Performance report accuracy: optimization outcomes, pause accounting, postprocessing and Total Job Time boundaries,
and benchmark-runner compatibility. No Forge: run_deforum.py runs under the stubbed Harness of generation_report_test.py;
the pause checkpoint is the real job_lifecycle one, driven with a fake clock."""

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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generation_report_test import FakeClock, Harness, _load, _text, apw, gr_mod, pil_image  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
lc = _load("job_lifecycle")
options = _load("async_png_options")


@pytest.fixture(scope="session", autouse=True)
def start_server():
    """Override the API-test fixture from conftest.py: no running Forge server is needed."""
    yield


def report_json(h):
    return json.loads((h.outdir / f"{h.timestring}_report.json").read_text(encoding="utf-8"))


def make(tmp_path, monkeypatch, name="a", **kw):
    (tmp_path / name).mkdir()
    return Harness(tmp_path / name, monkeypatch, **kw)


def write_frames(h, root, count=3, submit=True):
    for n in range(count):
        (h.outdir / f"{h.timestring}_{n:09d}.png").write_bytes(b"x")
    if submit and root.async_png_writer is not None:
        root.async_png_writer.submit_pil(pil_image(), str(h.outdir / f"{h.timestring}_000000010.png"))


def assert_writer(h, out, status, reason=None):
    text, data = _text(out[3]), report_json(h)
    line = f"Async PNG Writer: {status}" + (f" ({reason})" if reason else "")
    assert line + "\n" in text
    assert data["async_png_writer_state"]["status"] == status
    assert data["async_png_writer_state"].get("reason") == reason
    return data


# --------------------------------------------------------------------------- Async PNG Writer outcome

@pytest.mark.parametrize("kw,status,reason,legacy", [
    (dict(async_setting=True), "ON", None, True),
    (dict(async_setting=False), "OFF", None, False),
    (dict(async_setting=False, mode="Video Input"), "OFF", None, False),     # the user's choice comes first
    (dict(async_setting=True, mode="Interpolation"), "Unsupported", "animation mode", False),
    (dict(async_setting=True, store_ram=True), "Bypassed", "RAM storage", False),
])
def test_writer_outcome(tmp_path, monkeypatch, kw, status, reason, legacy):
    h = make(tmp_path, monkeypatch, **kw)
    data = assert_writer(h, h.run(), status, reason)
    assert data["async_png_writer"] is legacy  # historical boolean: an instance was created


def test_writer_render_core_is_unsupported(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, async_setting=True)
    sys.modules["fakedeforum.render"].is_use_experimental_render_core = lambda a: True
    assert_writer(h, h.run(), "Unsupported", "render core")


def test_writer_without_work_is_not_used(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, async_setting=True, render_hook=lambda h, root: write_frames(h, root, submit=False))
    data = assert_writer(h, h.run(), "Not used", "no frame writes")
    assert data["async_png_writer"] is True and data["async_png_writer_state"]["writes_completed"] == 0


def test_writer_error_keeps_counters_and_timings(tmp_path, monkeypatch):
    def render(h, root):
        root.async_png_writer.submit_pil(pil_image(), str(h.outdir / "missing" / "x.png"))

    h = make(tmp_path, monkeypatch, async_setting=True, render_hook=render)
    out = h.run()
    data = assert_writer(h, out, "Error", "writer error")
    assert data["status"] == "Failed" and data["async_png_writer_state"]["writes_failed"] == 1
    assert data["timings"]["writer_worker"] > 0


def test_writer_that_cannot_start_is_an_error(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, async_setting=True)

    def broken():
        raise RuntimeError("no threads")

    h.mod.AsyncPngWriter = broken
    out = h.run()
    assert "Status: Failed" in _text(out[3]) and "Async PNG Writer: Error (writer error)" in _text(out[3])


@pytest.mark.parametrize("setting,expected", [(True, None), (False, "OFF")])
def test_early_failure_never_invents_a_status(tmp_path, monkeypatch, setting, expected):
    h = make(tmp_path, monkeypatch, async_setting=setting, cond_setting=setting)

    def boom(*args):
        raise ValueError("before eligibility is known")

    sys.modules["fakedeforum.render"].is_use_experimental_render_core = lambda a: False
    h.mod.job_registry.allow_pause = boom  # nothing has been read yet: not even the preferences
    text = _text(h.run()[3])
    assert "Status: Failed" in text and "Async PNG Writer" not in text and "Conditioning Cache" not in text


@pytest.mark.parametrize("setting", [True, False])
def test_failure_between_preference_and_eligibility(tmp_path, monkeypatch, setting):
    h = make(tmp_path, monkeypatch, async_setting=setting, cond_setting=setting)

    calls = []

    def core(anim):
        calls.append(1)
        if len(calls) > 1:  # the first call only picks the progress bar
            raise ValueError("core check")
        return False

    sys.modules["fakedeforum.render"].is_use_experimental_render_core = core
    text = _text(h.run()[3])
    assert "Status: Failed" in text
    if setting:  # enabled, but unknown whether it would have applied: nothing is claimed
        assert "Async PNG Writer" not in text and "Conditioning Cache" not in text
    else:
        assert "Async PNG Writer: OFF" in text and "Conditioning Cache: OFF" in text


def test_precondition_matches_the_activation_rule():
    for enabled in (True, False):
        for mode in ("2D", "3D", "Video Input"):
            for core in (True, False):
                for ram in (True, False):
                    ruled_out = options.async_png_precondition(enabled, mode, core, ram)
                    assert (ruled_out is None) == apw.should_use_async_png_writer(enabled, mode, core, ram)


# --------------------------------------------------------------------------- Conditioning Cache outcome

def cache_module():
    pytest.importorskip("torch")
    return _load("conditioning_cache")


def counters(cc, hits=0, misses=0, bypassed=0, unsupported=False, reasons=()):
    cache = cc.JobConditioningCache()
    cache.hits, cache.misses, cache.bypassed, cache.unsupported_model = hits, misses, bypassed, unsupported
    cache.bypass_reasons = set(reasons)
    return cache


def test_cache_outcomes():
    cc = cache_module()
    state = lambda **kw: cc.cache_state(None, counters(cc, **kw))
    assert state(misses=4) == {"status": "ON"}                                   # participated, no hit yet
    assert state(hits=1, bypassed=5, unsupported=True) == {"status": "ON"}       # participation wins over a later model
    assert state(bypassed=2, reasons={"textual inversion", "LoRA / patched text encoder"}) == {
        "status": "Bypassed", "reason": "LoRA / patched text encoder, textual inversion"}
    assert state(unsupported=True) == {"status": "Unsupported", "reason": "model family"}
    assert state() == {"status": "Not used", "reason": "no conditioning requests"}
    rules = lambda **kw: cc.cache_state(cc.job_precondition(**{**dict(
        enabled=True, animation_mode="2D", experimental_core=False, mask_video=False, looper=False, controlnet=False), **kw}), None)
    assert rules(enabled=False) == {"status": "OFF"}
    assert rules(animation_mode="Video Input") == {"status": "Unsupported", "reason": "animation mode"}
    assert rules(experimental_core=True) == {"status": "Unsupported", "reason": "render core"}
    assert rules(mask_video=True) == {"status": "Bypassed", "reason": "Mask Video"}
    assert rules(looper=True) == {"status": "Bypassed", "reason": "Looper"}
    assert rules(controlnet=True) == {"status": "Bypassed", "reason": "ControlNet"}


def test_cache_records_an_unsupported_model_without_counting_a_bypass(monkeypatch):
    cc = cache_module()
    shared = types.ModuleType("modules.shared")
    shared.sd_model = object()
    modules = types.ModuleType("modules")
    modules.shared = shared
    monkeypatch.setitem(sys.modules, "modules", modules)
    monkeypatch.setitem(sys.modules, "modules.shared", shared)
    cache = cc.JobConditioningCache()
    cache.ensure_attached()
    assert cache.unsupported_model and (cache.hits, cache.misses, cache.bypassed) == (0, 0, 0)


# --------------------------------------------------------------------------- pause accounting (job_lifecycle)

def wait_for(check, timeout=5.0):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.002)


def paused_renderer(reg, job_id="task(a)", interrupted=lambda: False):
    thread = threading.Thread(target=reg.pause_point, args=(interrupted,), daemon=True)
    thread.start()
    wait_for(lambda: reg.status(job_id)["phase"] == lc.PAUSED)
    return thread


def registry():
    clock = FakeClock()
    reg = lc.JobRegistry(clock=clock)
    job = reg.start("task(a)")
    reg.allow_pause(job, True)
    return reg, job, clock


def test_only_the_wait_at_the_checkpoint_is_counted():
    reg, job, clock = registry()
    clock.t += 10
    assert reg.paused_seconds(job) == 0
    reg.request_pause("task(a)")
    clock.t += 30                                    # still finishing the current render unit
    assert reg.paused_seconds(job) == 0
    total = 0
    for length in (5, 7):                            # repeated pauses accumulate
        reg.request_pause("task(a)")
        thread = paused_renderer(reg)
        clock.t += length
        assert reg.status("task(a)")["paused_seconds"] == pytest.approx(total + length)  # also while still paused
        reg.request_resume("task(a)")
        thread.join(5)
        total += length
        clock.t += 100
        assert reg.paused_seconds(job) == pytest.approx(total)


def test_interrupt_failure_and_termination_close_the_interval():
    reg, job, clock = registry()
    reg.request_pause("task(a)")
    thread = paused_renderer(reg)
    clock.t += 4
    reg.request_interrupt("task(a)", lambda: None)
    thread.join(5)
    clock.t += 50
    assert reg.paused_seconds(job) == pytest.approx(4)
    reg.finish(job)

    reg, job, clock = registry()
    fail = []

    def interrupted():
        if fail:
            raise RuntimeError("renderer host died")
        return False

    reg.request_pause("task(a)")
    errors = []

    def run():
        try:
            reg.pause_point(interrupted)
        except RuntimeError as e:
            errors.append(e)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    wait_for(lambda: reg.status("task(a)")["phase"] == lc.PAUSED)
    clock.t += 6
    fail.append(1)
    thread.join(5)
    clock.t += 50
    assert errors and reg.paused_seconds(job) == pytest.approx(6)
    reg.finish(job)


def test_pause_time_does_not_leak_into_the_next_job():
    reg, job, clock = registry()
    reg.request_pause("task(a)")
    thread = paused_renderer(reg)
    clock.t += 9
    reg.request_resume("task(a)")
    thread.join(5)
    reg.finish(job)
    assert reg.status("task(a)")["paused_seconds"] is None
    second = reg.start("task(b)")
    assert reg.paused_seconds(second) == 0 and reg.status("task(b)")["paused_seconds"] == 0


class HookedLock:
    """The registry lock, running a callback right after the waiting thread releases it."""

    def __init__(self):
        self.lock = threading.Lock()
        self.after_release = None

    def __enter__(self):
        self.lock.acquire()

    def __exit__(self, *exc):
        self.lock.release()
        hook = self.after_release
        if hook is not None:
            hook()


def test_pause_arriving_as_the_wait_ends_is_not_lost():
    reg, job, clock = registry()
    lock = reg._lock = HookedLock()
    reg.request_pause("task(a)")
    thread = paused_renderer(reg)
    accepted = []

    def pause_again():
        if threading.current_thread() is thread and not job.pause_requested and not accepted:
            accepted.append(reg.request_pause("task(a)"))

    lock.after_release = pause_again                 # fires as soon as the renderer has seen the resume
    reg.request_resume("task(a)")
    thread.join(5)
    lock.after_release = None
    assert accepted == [True] and reg.status("task(a)")["phase"] == lc.PAUSING
    again = paused_renderer(reg)                     # honoured at the next boundary
    reg.request_resume("task(a)")
    again.join(5)


def test_timing_finish_derives_active_times_only_after_a_pause():
    clock = FakeClock()
    timing = gr_mod.JobTiming(clock)
    timing.start("total"); timing.start("render_loop"); clock.t += 180; timing.stop("render_loop"); clock.t += 5
    timing.pause_source = lambda: 120.0
    timing.finish()
    assert {n: timing.get(n) for n in ("render_loop", "paused", "active_render", "total", "active_total")} == {
        "render_loop": 180, "paused": 120, "active_render": 60, "total": 185, "active_total": 65}
    text = gr_mod.build_report("Completed", timing).to_text()
    assert "Paused Time: 120.00 s" in text and "Active Render Time: 60.00 s" in text and "Active Job Time: 65.00 s" in text

    for paused in (0.0, 1e9):
        timing = gr_mod.JobTiming(clock)
        timing.start("total"); timing.start("render_loop"); clock.t += 2
        timing.pause_source = lambda: paused
        timing.finish()
        if paused:
            assert timing.get("active_render") == 0 and timing.get("active_total") == 0  # never negative
        else:
            assert "Paused" not in gr_mod.build_report("Completed", timing).to_text()
            assert timing.get("active_render") is None and timing.get("active_total") is None


@pytest.mark.parametrize("outcome", ["completed", "render_failure", "post_failure"])
def test_run_reports_the_pause_of_its_own_batch_item(tmp_path, monkeypatch, outcome):
    paused = [30.0]                                  # what earlier items of this task had already waited

    def render(h, root):
        write_frames(h, root)
        time.sleep(0.05)
        paused[0] += 0.02
        if outcome == "render_failure":
            raise ValueError("render")

    h = make(tmp_path, monkeypatch, render_hook=render,
             post_error=OSError("post") if outcome == "post_failure" else None)
    monkeypatch.setattr(h.mod.job_registry, "paused_seconds", lambda job: paused[0])
    h.run()
    timings = report_json(h)["timings"]
    assert timings["paused"] == pytest.approx(0.02)
    assert timings["active_render"] == pytest.approx(timings["render_loop"] - 0.02)
    assert timings["active_total"] == pytest.approx(timings["total"] - 0.02)


# --------------------------------------------------------------------------- postprocessing and Total Job Time

def slow(module_attr, h, seconds=0.06):
    original = getattr(h.mod, module_attr)

    def wrapper(*a, **k):
        time.sleep(seconds)
        return original(*a, **k)

    setattr(h.mod, module_attr, wrapper)


INTERP = dict(frame_interpolation_engine="RIFE v4.6", frame_interpolation_x_amount=2, frame_interpolation_slow_mo_enabled=False,
              frame_interpolation_slow_mo_amount=2, frame_interpolation_keep_imgs=False, frame_interpolation_use_upscaled=False)
UPSCALE = dict(r_upscale_video=True, r_upscale_factor="x2", r_upscale_model="m", r_upscale_keep_imgs=True)


@pytest.mark.parametrize("fail", [False, True])
def test_postprocessing_durations(tmp_path, monkeypatch, fail):
    h = make(tmp_path, monkeypatch, make_gif=True, video_extra={**INTERP, **UPSCALE},
             interp_error=RuntimeError("interp") if fail else None)
    for name in ("make_gifski_gif", "make_upscale_v2", "process_video_interpolation"):
        slow(name, h)
    if fail:
        for name in ("make_gifski_gif", "make_upscale_v2"):
            original = getattr(h.mod, name)

            def broken(*a, _original=original, **k):
                _original(*a, **k)
                raise RuntimeError("failed late")

            setattr(h.mod, name, broken)
    out = h.run()
    text, timings = _text(out[3]), report_json(h)["timings"]
    for key, label in (("gif", "GIF Creation"), ("upscale", "Upscale"), ("interpolation", "Frame Interpolation")):
        assert timings[key] >= 0.05 and f"\n{label}: " in text
    assert timings["ffmpeg"] < 0.05                  # the base video only
    assert timings["total"] >= timings["gif"] + timings["upscale"] + timings["interpolation"]


def test_cancelled_interpolation_keeps_its_time(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, video_extra=INTERP)

    def cancel(**kw):
        time.sleep(0.06)
        h.mod.job_registry.request_cancel_interpolation("job")
        kw["cancel"].raise_if_cancelled()

    h.mod.process_video_interpolation = cancel
    assert "Interpolation cancelled" in _text(h.run()[3])
    assert report_json(h)["timings"]["interpolation"] >= 0.05


def test_skipped_and_unrequested_operations_have_no_row(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, store_ram=True, make_gif=True, video_extra={**INTERP, **UPSCALE})
    text, timings = _text(h.run()[3]), report_json(h)["timings"]
    assert "Skipped (Store frames in RAM)" in text
    assert not {"gif", "upscale", "interpolation", "paused"} & set(timings)


@pytest.mark.parametrize("kw", [dict(render_error=ValueError("render")), dict(post_error=OSError("post")),
                                dict(close_error=RuntimeError("close"))])
def test_total_job_time_includes_cleanup_after_a_failure(tmp_path, monkeypatch, kw):
    h = make(tmp_path, monkeypatch, **kw)
    close = h.mod._close_pipeline

    def slow_close(p):
        time.sleep(0.15)
        return close(p)

    h.mod._close_pipeline = slow_close
    assert "Status: Failed" in _text(h.run()[3])
    assert report_json(h)["timings"]["total"] >= 0.14


@pytest.mark.parametrize("interrupted", [False, True])
def test_total_job_time_includes_output_folder_cleanup(tmp_path, monkeypatch, interrupted):
    h = make(tmp_path, monkeypatch, interrupted=interrupted, render_error=None if interrupted else ValueError("x"),
             render_hook=(lambda h, root: setattr(sys.modules["modules.shared"].state, "interrupted", True)) if interrupted
             else (lambda h, root: (_ for _ in ()).throw(ValueError("x"))))
    order = []
    monkeypatch.setattr(h.mod, "_discard_output", lambda *a: order.append("cleanup") or False)
    finish = h.mod.JobTiming.finish
    monkeypatch.setattr(h.mod.JobTiming, "finish", lambda self: order.append("end") or finish(self))
    h.run()
    assert order == ["cleanup", "end"]


# --------------------------------------------------------------------------- compatibility with the benchmark runner

def runner():
    import importlib.util
    spec = importlib.util.spec_from_file_location("_bench_run", REPO / "tools" / "benchmark" / "generation" / "run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HISTORICAL = {"schema_version": 1, "status": "Completed", "frames": 3, "async_png_writer": True,
              "conditioning_cache": {"status": "BYPASSED", "hits": 0, "misses": 0, "bypasses": 0},
              "timings": {"total": 3.0, "render_loop": 2.0, "model_call": 1.5}}


def test_benchmark_runner_reads_historical_and_new_reports(tmp_path, monkeypatch):
    bench = runner()
    monkeypatch.setattr(bench, "png_decodes", lambda path: True)
    monkeypatch.setattr(bench, "mp4_ok", lambda path: True)
    h = make(tmp_path, monkeypatch, async_setting=True)
    h.run()
    new = report_json(h)
    new["timings"]["model_call"] = 0.1               # the stubbed renderer makes no model call
    for name, report, frames in (("new", new, new["frames"]), ("old", HISTORICAL, 3)):
        outdir = tmp_path / name
        outdir.mkdir()
        for n in range(frames):
            (outdir / f"ts_{n:09d}.png").write_bytes(b"x")
        (outdir / "v.mp4").write_bytes(b"x")
        (outdir / "ts_report.json").write_text(json.dumps(report), encoding="utf-8")
        loaded = bench.read_report(str(outdir), "ts")
        assert bench.verify_outputs(str(outdir), "ts", loaded, frames)[3] == []
        assert loaded["async_png_writer"] is True
        summary = bench.summarize([{"timings": loaded["timings"], "render_minus_model": 0.5}])
        assert set(summary) == set(bench.METRICS)
    assert set(HISTORICAL["conditioning_cache"]) == set(new["conditioning_cache"])
