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

"""Tests for the compact Generation Report: timing accumulation, asynchronous writer statistics, report construction,
the Copy action and the UI wiring. No Forge installation is required (the UI test uses stubbed Forge modules)."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import re
import time
import types
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

REPO = Path(__file__).resolve().parent.parent
HELPERS = REPO / "scripts" / "deforum_helpers"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"_gen_report_test_{name}", HELPERS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gr_mod = _load("generation_report")
apw = _load("async_png_writer")


@pytest.fixture(scope="session", autouse=True)
def start_server():
    """Override the API-test fixture from conftest.py: these tests are isolated and need no running Forge server."""
    yield


def pil_image(seed=0):
    rng = np.random.default_rng(seed)
    return Image.fromarray(rng.integers(0, 256, size=(48, 64, 3), dtype=np.uint8), "RGB")


class FakeClock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


# --------------------------------------------------------------------------- JobTiming

def test_timing_accumulates_and_absent_metric_is_none():
    clock = FakeClock()
    timing = gr_mod.JobTiming(clock)
    assert timing.get("render_loop") is None
    timing.start("render_loop"); clock.t += 2.5; timing.stop("render_loop")
    timing.add("model_call", 1.0); timing.add("model_call", 0.5)
    assert timing.get("render_loop") == pytest.approx(2.5)
    assert timing.get("model_call") == pytest.approx(1.5)
    assert timing.get("ffmpeg") is None


def test_timing_stop_is_idempotent_and_safe_without_start():
    clock = FakeClock()
    timing = gr_mod.JobTiming(clock)
    timing.stop("render_loop")  # never started
    assert timing.get("render_loop") is None
    timing.start("render_loop"); clock.t += 1; timing.stop("render_loop"); clock.t += 5; timing.stop("render_loop")
    assert timing.get("render_loop") == pytest.approx(1.0)


def test_measure_counts_failed_calls_and_accumulates_retries():
    clock = FakeClock()
    timing = gr_mod.JobTiming(clock)
    root = SimpleNamespace(job_timing=timing)
    with gr_mod.measure(root, "model_call"):
        clock.t += 2
    with pytest.raises(RuntimeError):
        with gr_mod.measure(root, "model_call"):
            clock.t += 3
            raise RuntimeError("boom")
    assert timing.get("model_call") == pytest.approx(5.0)


def test_measure_is_noop_without_timing_object():
    with gr_mod.measure(SimpleNamespace(), "model_call"):
        pass  # no AttributeError


def test_timing_is_thread_safe():
    timing = gr_mod.JobTiming()
    def work():
        for _ in range(1000):
            timing.add("model_call", 0.001)
    threads = [threading.Thread(target=work) for _ in range(8)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert timing.get("model_call") == pytest.approx(8.0, rel=1e-6)


# --------------------------------------------------------------------------- AsyncPngWriter statistics

def _slow_write(delay):
    def write(self, kind, image, path):
        time.sleep(delay)
        Path(path).write_bytes(b"x")
    return write


def test_writer_stats_with_overlapping_workers(tmp_path, monkeypatch):
    monkeypatch.setattr(apw.AsyncPngWriter, "_write", _slow_write(0.15))
    writer = apw.AsyncPngWriter(num_workers=2, queue_capacity=8)
    try:
        wall = time.perf_counter()
        for n in range(4):
            writer.submit_pil(pil_image(n), str(tmp_path / f"f{n}.png"))
        assert writer.drain(10)
        wall = time.perf_counter() - wall
        stats = writer.stats()
    finally:
        writer.shutdown(10)
    assert stats["writes_completed"] == 4 and stats["writes_failed"] == 0
    # 4 writes x 0.15 s of worker time, executed by 2 workers => worker activity (>=0.6) exceeds the wall clock (~0.3 s).
    assert stats["worker_seconds"] >= 0.58
    assert stats["worker_seconds"] > wall * 1.4
    assert stats["producer_wait_seconds"] < 0.1  # queue never full


def test_writer_producer_wait_measures_backpressure(tmp_path, monkeypatch):
    monkeypatch.setattr(apw.AsyncPngWriter, "_write", _slow_write(0.2))
    writer = apw.AsyncPngWriter(num_workers=1, queue_capacity=1)
    try:
        for n in range(4):  # 1 in flight + 1 queued; the 3rd/4th submissions must wait
            writer.submit_pil(pil_image(n), str(tmp_path / f"f{n}.png"))
        assert writer.drain(10)
        stats = writer.stats()
    finally:
        writer.shutdown(10)
    assert stats["producer_wait_seconds"] >= 0.25
    assert stats["worker_seconds"] >= 0.78


def test_writer_stats_complete_immediately_after_drain_and_count_failures(tmp_path):
    writer = apw.AsyncPngWriter(num_workers=2, queue_capacity=8)
    try:
        writer.submit_pil(pil_image(1), str(tmp_path / "ok.png"))
        writer.submit_pil(pil_image(2), str(tmp_path / "missing_dir" / "bad.png"))
        assert writer.drain(10)
        stats = writer.stats()
        assert stats["writes_completed"] == 1 and stats["writes_failed"] == 1
        assert stats["worker_seconds"] > 0
        with pytest.raises(apw.AsyncPngWriteError):
            writer.raise_if_failed()
    finally:
        writer.shutdown(10)
    assert not list(tmp_path.glob("*.part"))


def test_writer_behaviour_unchanged_by_stats(tmp_path):
    img = pil_image(7)
    img.save(tmp_path / "sync.png")
    writer = apw.AsyncPngWriter()
    try:
        writer.submit_pil(img, str(tmp_path / "async.png"))
        assert writer.drain(10)
    finally:
        writer.shutdown(10)
    assert (tmp_path / "async.png").read_bytes() == (tmp_path / "sync.png").read_bytes()
    assert apw.NUM_WORKERS == 2 and apw.QUEUE_CAPACITY == 8


# --------------------------------------------------------------------------- frame counting

def test_count_produced_frames(tmp_path):
    ts = "20261210120000"
    for n in range(5):
        (tmp_path / f"{ts}_{n:09}.png").write_bytes(b"x")
    (tmp_path / f"{ts}_000000005.png.part").write_bytes(b"x")      # unfinished async write
    (tmp_path / f"{ts}_depth_000000001.png").write_bytes(b"x")     # depth map
    (tmp_path / f"{ts}_settings.txt").write_bytes(b"x")
    (tmp_path / f"20260101000000_{0:09}.png").write_bytes(b"x")    # other run
    assert gr_mod.count_produced_frames(str(tmp_path), ts) == 5


def test_count_produced_frames_unavailable_cases(tmp_path):
    assert gr_mod.count_produced_frames(str(tmp_path), "nothing") is None
    assert gr_mod.count_produced_frames(str(tmp_path / "does_not_exist"), "x") is None
    assert gr_mod.count_produced_frames(None, "x") is None


# --------------------------------------------------------------------------- report construction

def _full_timing():
    t = gr_mod.JobTiming()
    for name, v in (("render_loop", 74.31), ("model_call", 61.02), ("final_drain", 0.52), ("ffmpeg", 1.8), ("total", 77.2)):
        t.add(name, v)
    return t


FULL_WRITER = {"worker_seconds": 38.4, "producer_wait_seconds": 0.0}


def test_success_report_text_is_stable_and_complete():
    report = gr_mod.build_report(gr_mod.STATUS_COMPLETED, _full_timing(), FULL_WRITER, frames=120, output_seconds=8.0)
    assert report.to_text() == "\n".join([
        "Deforum Generation Report",
        "Status: Completed",
        "Frames: 120",
        "Output Duration: 8.00 s",
        "Render Loop: 74.31 s (1m 14s)",
        "Model Pipeline (cumulative, inside Render Loop): 61.02 s (1m 01s)",
        "PNG Writer Activity (cumulative, overlaps): 38.40 s",
        "Producer Wait (cumulative): 0.00 s",
        "Final PNG Drain: 0.52 s",
        "Base Video: 1.80 s",
        "Total Job Time: 77.20 s (1m 17s)",
    ])


def test_interrupted_report_status():
    report = gr_mod.build_report(gr_mod.STATUS_INTERRUPTED, _full_timing(), None, frames=7)
    text = report.to_text()
    assert "Status: Interrupted" in text and "Frames: 7" in text
    assert "Output Duration" not in text  # no video stitched -> no derived duration
    assert "PNG Writer" not in text and "Producer Wait" not in text and "Paused" not in text  # no async writer -> not measured, not zero


def test_failure_report_has_short_note_no_traceback_no_paths():
    timing = gr_mod.JobTiming(); timing.add("render_loop", 3.0); timing.add("total", 3.4)
    msg = "bad value\nTraceback (most recent call last):\n  File \"C:\\Users\\x\\secret\\file.py\", line 3\n" + "z" * 400
    report = gr_mod.failure_report(msg, timing, {"worker_seconds": 0.2, "producer_wait_seconds": 0.0})
    text, page = report.to_text(), report.to_html()
    assert "Status: Failed" in text and "Note: Error: " in text
    assert "\n" not in report.note and len(report.note) <= gr_mod.MAX_NOTE_CHARS
    assert "C:\\Users" not in text and "<path>" in text
    assert "Render Loop: 3.00 s" in text and "Total Job Time: 3.40 s" in text
    assert "Error" in page  # ui_elements.generate_wan_video detects failures through this word


def test_failure_report_without_any_timing():
    report = gr_mod.failure_report("Invalid settings file")
    assert report.to_text() == "Deforum Generation Report\nStatus: Failed\nNote: Error: Invalid settings file"


def test_absent_fields_are_omitted_never_zero():
    report = gr_mod.build_report(gr_mod.STATUS_COMPLETED, gr_mod.JobTiming(), None)
    assert report.to_text() == "Deforum Generation Report\nStatus: Completed"
    page = report.to_html()
    assert "neo-report-row" not in page and "frames" not in page and " s<" not in page


def test_output_duration_only_when_measured():
    t = gr_mod.JobTiming()
    for seconds, shown in ((2.0, True), (None, False)):
        text = gr_mod.build_report("Completed", t, None, frames=30, output_seconds=seconds).to_text()
        assert ("Output Duration" in text) is shown


def test_report_contains_no_prompts_or_settings(tmp_path):
    prompt = "a secret positive prompt about dragons"
    report = gr_mod.build_report("Completed", _full_timing(), FULL_WRITER, frames=3, output_seconds=0.3)
    for blob in (report.to_text(), report.to_html()):
        assert prompt not in blob and "seed" not in blob.lower() and "sampler" not in blob.lower()
        assert "\\" not in blob and ".png" not in blob and "hash" not in blob.lower()


def test_html_structure_copytext_and_escaping():
    report = gr_mod.failure_report("<script>alert(1)</script> & more", gr_mod.JobTiming())
    page = report.to_html()
    assert "<script>" not in page and "&lt;script&gt;" in page
    ok = gr_mod.build_report("Completed", _full_timing(), FULL_WRITER, frames=120, output_seconds=8.0)
    page = ok.to_html()
    assert page.count('class="neo-report-copytext"') == 1 and "hidden" in page
    # The hidden copy text equals to_text() (HTML-escaped) and nothing else.
    inner = page.split('hidden>', 1)[1].split("</pre>", 1)[0]
    assert inner.replace("&amp;", "&") == ok.to_text()
    assert "Wall-clock" in page and "Cumulative" in page
    assert page.index("Render Loop") < page.index("Total Job Time")


def test_json_report_roundtrip_and_optional_fields(tmp_path):
    report = gr_mod.GenerationReport("Completed", frames=96, output_seconds=4.0,
                                     async_writer=False, total=45.041234, final_drain=0.0)
    assert gr_mod.save_report_json(report, tmp_path, "20260101000000")
    path = tmp_path / "20260101000000_report.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "schema_version": 1, "status": "Completed", "frames": 96,
        "output_duration_seconds": 4.0, "async_png_writer": False,
        "timings": {"total": 45.041234, "final_drain": 0.0}}
    assert gr_mod.save_report_json(gr_mod.failure_report("bad"), tmp_path, "20260101000000")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["status"] == "Failed" and "frames" not in data and "async_png_writer" not in data
    assert list(tmp_path.iterdir()) == [path]


def test_json_write_failure_is_nonfatal(tmp_path, monkeypatch):
    def fail(*args):
        raise OSError("disk error")
    monkeypatch.setattr(gr_mod.os, "replace", fail)
    assert not gr_mod.save_report_json(gr_mod.GenerationReport("Completed"), tmp_path, "20260101000000")
    assert list(tmp_path.iterdir()) == []


def test_unknown_timing_field_rejected():
    with pytest.raises(TypeError):
        gr_mod.GenerationReport("Completed", bogus=1.0)


# --------------------------------------------------------------------------- wiring in run_deforum / generate (source shape)

def test_timing_boundaries_wired_in_sources():
    run_src = (HELPERS / "run_deforum.py").read_text(encoding="utf-8")
    gen_src = (HELPERS / "generate.py").read_text(encoding="utf-8")
    assert gen_src.count("processing.process_images(") == 2 and gen_src.count("measure_job_time(root, 'model_call')") == 2
    assert "mock_process_images(args, p, init_image)" in gen_src and "measure_job_time" not in gen_src.split("def mock_process_images")[1]
    assert "timing.start('render_loop')" in run_src and "timing.stop('render_loop')" in run_src
    assert "timing.measure('final_drain')" in run_src and "timing.measure('ffmpeg')" in run_src
    assert run_src.index("timing.start('total')") < run_src.index("process_args(args_dict, i)")
    assert run_src.index("timing.measure('final_drain')") < run_src.index("publish_video(ffmpeg_stitch_video, mp4_path")
    assert "return processed.images, root.timestring, generation_info_js, report_html" in run_src
    assert "processed.info" not in run_src.split("return processed.images")[1].split("\n")[0]


# --------------------------------------------------------------------------- run_deforum behaviour (stubbed Forge)

def _stub(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    parent, _, leaf = name.rpartition(".")
    if parent and parent in sys.modules:
        setattr(sys.modules[parent], leaf, mod)
    return mod


class Harness:
    """Loads run_deforum.py under a fake package with every Forge-dependent import stubbed (no real Forge involved)."""

    def __init__(self, tmp_path, monkeypatch, *, async_setting=False, mode="2D", ffmpeg=None, make_gif=False,
                 close_error=None, render_error=None, post_error=None, store_ram=False,
                 cond_setting=False, cond_counts=(0, 0, 0), interrupted=False, render_hook=None, video_extra=None, interp_error=None):
        self.tmp = tmp_path
        self.calls = []
        self.stitch_calls = []
        self.interp_calls = []
        self.close_calls = 0
        pkg = "fakedeforum"
        names = ["torch", "modules", "modules.shared", "modules.sd_models", "modules.processing", "scripts", "scripts.deforum_api",
                 "scripts.deforum_api_models", pkg, pkg + ".rendering", pkg + ".rendering.util", pkg + ".rendering.util.log_utils"]
        for n in list(sys.modules):
            if n == pkg or n.startswith(pkg + "."):
                names.append(n)
        saved = {n: sys.modules.get(n) for n in set(names)}
        self._saved = saved
        monkeypatch.setattr(sys, "modules", dict(sys.modules))  # restored automatically
        h = self
        outdir = tmp_path / "out"
        outdir.mkdir()
        self.outdir = outdir
        state = SimpleNamespace(interrupted=False)
        opts = SimpleNamespace(data={"deforum_async_png_writer_enabled": async_setting, "deforum_enable_persistent_settings": True,
                                     "deforum_persistent_settings_path": "x", "deforum_conditioning_cache_enabled": cond_setting}, outdir_samples="", outdir_img2img_samples="")
        _stub("modules")
        shared = _stub("modules.shared", opts=opts, state=state, sd_model=object(),
                       total_tqdm=SimpleNamespace(clear=lambda: None))

        class P:
            def __init__(self, **kw):
                pass

            def close(self):
                h.close_calls += 1
                if close_error:
                    raise close_error

        class Processed:
            def __init__(self, p, images, seed, info):
                self.images = images

            def js(self):
                return "{}"

        _stub("torch", cuda=SimpleNamespace(empty_cache=lambda: None))
        _stub("modules.sd_models", forge_model_reload=lambda: None, FakeInitialModel=type("F", (), {}))
        _stub("modules.processing", Processed=Processed, StableDiffusionProcessingImg2Img=P)
        _stub("scripts")
        tracker = SimpleNamespace(update_phase=lambda *a, **k: h.calls.append("phase"), update_output_info=lambda *a, **k: None,
                                  fail_job=lambda *a, **k: h.calls.append("fail_job"), complete_job=lambda *a, **k: h.calls.append("complete_job"))
        _stub("scripts.deforum_api", JobStatusTracker=lambda: tracker)
        _stub("scripts.deforum_api_models", DeforumJobPhase=SimpleNamespace(PREPARING=1, GENERATING=2, POST_PROCESSING=3))
        fp = types.ModuleType(pkg)
        fp.__path__ = [str(HELPERS)]
        sys.modules[pkg] = fp
        _stub(pkg + ".rendering")
        _stub(pkg + ".rendering.util")
        _stub(pkg + ".rendering.util.log_utils", UNDERLINE="", YELLOW="", ORANGE="", RED="", RESET_COLOR="")
        sys.modules[pkg + ".generation_report"] = gr_mod
        sys.modules[pkg + ".async_png_writer"] = apw
        timestring = "20260101000000"
        self.timestring = timestring

        def process_args(args_dict, i):
            root = SimpleNamespace(timestring=timestring, tmp_deforum_run_duplicated_folder=str(tmp_path / "dup"), models_path="m",
                                   current_user_os="win", initial_info="", first_frame=None, async_png_writer=None)
            args = SimpleNamespace(outdir=str(outdir))
            anim = SimpleNamespace(animation_mode=mode, use_mask_video=False, max_frames=3)
            video = SimpleNamespace(**{**dict(store_frames_in_ram=store_ram, skip_video_creation=False, frame_interpolation_engine="None",
                                              make_gif=make_gif, r_upscale_video=False, delete_imgs=False, delete_input_frames=False, fps=10,
                                              add_soundtrack="None"), **(video_extra or {})})
            return True, root, args, anim, video, None, SimpleNamespace(use_looper=False), None, None, None, None

        def render(args, anim, video, parseq, loop, cn, freeu, kohya, root):
            cache = getattr(root, "conditioning_cache", None)
            if cache is not None:
                cache.hits, cache.misses, cache.bypassed = cond_counts
            state.interrupted = interrupted
            if render_hook:
                render_hook(h, root)
                return
            if render_error:
                (outdir / f"{timestring}_000000000.png").write_bytes(b"x")
                raise render_error
            for n in range(3):
                (outdir / f"{timestring}_{n:09d}.png").write_bytes(b"x")
            (outdir / f"{timestring}_depth_000000000.png").write_bytes(b"x")
            (outdir / f"{timestring}_000000009.png.part").write_bytes(b"x")
            if root.async_png_writer is not None:
                root.async_png_writer.submit_pil(pil_image(), str(outdir / f"{timestring}_000000010.png"))

        def stitch(**kw):
            h.stitch_calls.append(kw)
            time.sleep(0.02)
            if ffmpeg:
                raise ffmpeg
            start, n = kw["stitch_from_frame"], 0
            while n < kw["stitch_to_frame"] and (outdir / f"{timestring}_{start + n:09d}.png").exists():
                n += 1
            h.video_frames = n
            Path(kw["outmp4_path"]).write_bytes(b"mp4")

        def interpolate(**kw):
            h.interp_calls.append(kw)
            if interp_error:
                raise interp_error
            path = outdir / "interp.mp4"
            path.write_bytes(b"mp4")
            kw["status"].update(expected=5, frames=5)
            return str(path)

        self.video_frames = None

        def boom(*a, **k):
            raise post_error

        mp4 = outdir / "v.mp4"
        mp4.write_bytes(b"mp4")
        _stub(pkg + ".args", get_component_names=lambda: ["custom_settings_file", "override_settings_with_file"], process_args=process_args)
        _stub(pkg + ".deforum_tqdm", DeforumTQDM=lambda *a: SimpleNamespace(clear=lambda: None))
        _stub(pkg + ".save_images", dump_frames_cache=lambda root: None, reset_frames_cache=lambda root: None)
        _stub(pkg + ".frame_interpolation", process_video_interpolation=interpolate)
        _stub(pkg + ".general_utils", get_deforum_version=lambda: "v", get_commit_date=lambda: "d")
        upscaled = SimpleNamespace(info=SimpleNamespace(frames=3), stitch=None, frames_dir=None)
        gif = outdir / "g.gif"
        gif.write_bytes(b"gif")
        _stub(pkg + ".upscaling", make_upscale_v2=lambda **k: upscaled)
        _stub(pkg + ".video_audio_utilities", ffmpeg_stitch_video=stitch, make_gifski_gif=boom if (make_gif and post_error) else (lambda **k: str(gif)),
              handle_imgs_deletion=lambda **k: None, handle_input_frames_deletion=lambda **k: None, handle_cn_frames_deletion=lambda *a: None,
              get_ffmpeg_params=lambda: ("ff", 1, "p"), get_ffmpeg_paths=lambda *a: ("img", str(mp4), None, None))
        _stub(pkg + ".settings", save_settings_from_animation_run=boom if (post_error and not make_gif) else (lambda *a, **k: None))
        _stub(pkg + ".deforum_controlnet", num_of_models=1)
        _stub(pkg + ".render", render_animation=render, is_use_experimental_render_core=lambda a: False)
        _stub(pkg + ".render_modes", render_input_video=render, render_animation_with_video_mask=render, render_interpolation=render)
        spec = importlib.util.spec_from_file_location(pkg + ".run_deforum", HELPERS / "run_deforum.py")
        self.mod = importlib.util.module_from_spec(spec)
        sys.modules[pkg + ".run_deforum"] = self.mod
        spec.loader.exec_module(self.mod)
        partial = sys.modules[pkg + ".partial_output"]

        def probe(path):
            if not path or not os.path.isfile(path) or os.path.getsize(path) <= 0:
                return None
            return partial.VideoInfo(frames=h.video_frames, fps=10.0)

        partial.probe_video = self.mod.probe_video = probe

    def run(self):
        args = ["job", None, None, False]
        return self.mod.run_deforum(*args)


def _text(html_out):
    m = re.search(r'<pre class="neo-report-copytext" hidden>(.*?)</pre>', html_out, re.S)
    import html as _h
    return _h.unescape(m.group(1))


def test_run_success_async_writer_on_and_off(tmp_path, monkeypatch):
    on = Harness(tmp_path / "a", monkeypatch, async_setting=True) if (tmp_path / "a").mkdir() is None else None
    text = _text(on.run()[3])
    assert "Status: Completed" in text and "Async PNG Writer: ON" in text and "PNG Writer Activity" in text
    assert "Frames: 4" in text
    data = json.loads((on.outdir / f"{on.timestring}_report.json").read_text(encoding="utf-8"))
    assert data["status"] == "Completed" and data["frames"] == 4 and data["async_png_writer"] is True
    assert "total" in data["timings"]
    off = Harness(tmp_path / "b", monkeypatch, async_setting=False) if (tmp_path / "b").mkdir() is None else None
    text = _text(off.run()[3])
    assert "Async PNG Writer: OFF" in text and "PNG Writer Activity" not in text


@pytest.mark.parametrize("enabled,mode,counts,legacy,shown", [
    (False, "2D", (0, 0, 0), "OFF", "OFF"),
    (True, "2D", (8, 2, 1), "ON", "ON"),
    (True, "2D", (0, 1, 0), "ON", "ON"),
    (True, "2D", (0, 0, 3), "BYPASSED", "Bypassed"),
    (True, "2D", (0, 0, 0), "BYPASSED", "Not used (no conditioning requests)"),
    (True, "Video Input", (0, 0, 0), "BYPASSED", "Unsupported (animation mode)"),
])
def test_conditioning_cache_report_actual_state(tmp_path, monkeypatch, enabled, mode, counts, legacy, shown):
    h = Harness(tmp_path, monkeypatch, cond_setting=enabled, mode=mode, cond_counts=counts)
    page = h.run()[3]
    text = _text(page)
    assert f"Conditioning Cache: {shown}\n" in text
    assert f"Conditioning Cache <b>{shown.split(' (')[0]}</b>" in page
    data = json.loads((h.outdir / f"{h.timestring}_report.json").read_text(encoding="utf-8"))
    assert data["conditioning_cache"] == dict(zip(("status", "hits", "misses", "bypasses"), (legacy, *counts)))
    assert data["conditioning_cache_state"]["status"] == shown.split(" (")[0]
    if any(counts):
        for label, count in zip(("Hits", "Misses", "Bypasses"), counts):
            assert f"Cache {label}: {count}" in text
    else:
        assert "Cache Hits:" not in text and "Misses" not in page.split("hidden>")[0]


@pytest.mark.parametrize("outcome", ["render_failure", "post_failure", "interrupted"])
def test_conditioning_cache_report_partial_job(tmp_path, monkeypatch, outcome):
    h = Harness(tmp_path, monkeypatch, cond_setting=True, cond_counts=(2, 1, 0),
                render_error=ValueError("render") if outcome == "render_failure" else None,
                post_error=ValueError("post") if outcome == "post_failure" else None,
                interrupted=outcome == "interrupted")
    text = _text(h.run()[3])
    assert "Status: " + ("Interrupted" if outcome == "interrupted" else "Failed") in text
    assert "Conditioning Cache: ON" in text and "Cache Hits: 2" in text
    data = json.loads((h.outdir / f"{h.timestring}_report.json").read_text(encoding="utf-8"))
    assert data["conditioning_cache"] == {"status": "ON", "hits": 2, "misses": 1, "bypasses": 0}


def test_writer_state_follows_actual_activation_not_setting(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    # setting on, but Video Input mode does not permit the async writer -> not a user OFF
    h = Harness(tmp_path / "a", monkeypatch, async_setting=True, mode="Video Input")
    assert "Async PNG Writer: Unsupported (animation mode)" in _text(h.run()[3])


def test_failure_report_includes_writer_state_frames_and_copy_text(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    h = Harness(tmp_path / "a", monkeypatch, async_setting=True, render_error=ValueError("bad schedule"))
    out = h.run()
    html_out = out[3]
    text = _text(html_out)
    # the renderer failed before handing a frame to the writer: created, but it did no work
    assert out[0] is None and "Status: Failed" in text and "Async PNG Writer: Not used (no frame writes)" in text
    assert "Frames: 1" in text and "Async PNG Writer <b>Not used</b> (no frame writes)" in html_out
    data = json.loads((h.outdir / f"{h.timestring}_report.json").read_text(encoding="utf-8"))
    assert data["status"] == "Failed" and data["frames"] == 1 and data["async_png_writer"] is True
    assert h.close_calls == 1  # closed on render failure too
    (tmp_path / "b").mkdir()
    h = Harness(tmp_path / "b", monkeypatch, async_setting=False, render_error=ValueError("bad"))
    assert "Async PNG Writer: OFF" in _text(h.run()[3])


def test_ffmpeg_time_recorded_when_stitch_raises_and_job_continues(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    h = Harness(tmp_path / "a", monkeypatch, ffmpeg=RuntimeError("no ffmpeg"))
    out = h.run()
    text = _text(out[3])
    assert "Status: Completed" in text and "Base Video:" in text
    assert "Output Duration" not in text  # video_created stays false


def test_ffmpeg_timing_excludes_mp4_reading(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    h = Harness(tmp_path / "a", monkeypatch)
    real_open = open
    mp4_str = str(h.outdir / "v.mp4")

    def slow_open(path, *a, **k):
        if str(path) == mp4_str and "rb" in a:
            time.sleep(0.5)
        return real_open(path, *a, **k)

    monkeypatch.setattr("builtins.open", slow_open)
    out = h.run()
    monkeypatch.undo()
    m = re.search(r"Base Video: ([\d.]+) s", _text(out[3]))
    assert m and float(m.group(1)) < 0.4  # stitch itself sleeps 0.02 s; the 0.5 s read is excluded


def test_ffmpeg_not_invoked_is_omitted(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    h = Harness(tmp_path / "a", monkeypatch)
    h.mod.get_ffmpeg_paths = lambda *a: (_ for _ in ()).throw(RuntimeError("paths"))
    assert "Base Video:" not in _text(h.run()[3])


def test_post_processing_failure_report_closes_total_and_pipeline(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    h = Harness(tmp_path / "a", monkeypatch, async_setting=True, post_error=OSError("disk full C:\\secret\\x"))
    out = h.run()
    text = _text(out[3])
    assert out[0] is None and "Status: Failed" in text and "Note: Error: OSError: disk full <path>" in text
    assert "Total Job Time:" in text and "Async PNG Writer: ON" in text and "Frames: 4" in text
    assert h.close_calls == 1 and "complete_job" not in h.calls and "fail_job" in h.calls


def test_gif_failure_is_reported(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    h = Harness(tmp_path / "a", monkeypatch, make_gif=True, post_error=RuntimeError("gifski broke"))
    text = _text(h.run()[3])
    assert "Status: Completed · Warning" in text and "gifski broke" in text and "GIF: Failed" in text and h.close_calls == 1
    assert "complete_job" in h.calls and "fail_job" not in h.calls


def test_cleanup_failure_does_not_mask_original_exception(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    h = Harness(tmp_path / "a", monkeypatch, post_error=OSError("original"), close_error=RuntimeError("close broke"))
    text = _text(h.run()[3])
    assert "original" in text and "close broke" not in text
    (tmp_path / "b").mkdir()
    h = Harness(tmp_path / "b", monkeypatch, render_error=ValueError("render original"), close_error=RuntimeError("close broke"))
    text = _text(h.run()[3])
    assert "render original" in text and "close broke" not in text


def test_close_failure_alone_is_a_failed_job(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    h = Harness(tmp_path / "a", monkeypatch, close_error=RuntimeError("close broke"))
    out = h.run()
    text = _text(out[3])
    assert out[0] is None and "Status: Failed" in text and "close broke" in text and "complete_job" not in h.calls
    assert "Frames: 3" in text  # writer OFF: 3 published frames; depth map and .part excluded


# --------------------------------------------------------------------------- UI wiring + Copy action

def run_ui_harness(wan=None, startup=False):
    pytest.importorskip("gradio")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    env.pop("HARNESS_WAN", None)
    if wan is not None:
        env["HARNESS_WAN"] = wan
    env["HARNESS_WAN_STARTUP"] = "1" if startup else "0"
    proc = subprocess.run([sys.executable, str(REPO / "tests" / "ui_wiring_harness.py")], capture_output=True, text=True,
                          encoding="utf-8", env=env, timeout=300, cwd=str(REPO))
    lines = [l for l in proc.stdout.splitlines() if l.startswith("HARNESS_RESULT ")]
    assert lines, proc.stdout[-2000:] + proc.stderr[-2000:]
    facts = json.loads(lines[-1].split(" ", 1)[1])
    assert "error" not in facts, facts.get("error")
    facts["startup_log"] = proc.stdout.split("HARNESS_RESULT ", 1)[0] + proc.stderr
    return facts


@pytest.fixture(scope="module", params=[None, "on"], ids=["wan-default-off", "wan-on"])
def ui_facts(request):
    return run_ui_harness(request.param)


def test_ui_no_duplicate_ids_and_single_settings_file(ui_facts):
    assert ui_facts["duplicate_elem_ids"] == []
    assert ui_facts["overview_settings_path_components"] == 0
    assert ui_facts["settings_file_labels"] == ["deforum_settings_path"]


def test_ui_generate_contract_unchanged(ui_facts):
    assert ui_facts["generate_output_count"] == [4]
    assert ui_facts["generate_output_elem_ids"][0][0] == "deforum_gallery" and ui_facts["generate_output_elem_ids"][0][3] == "html_log_deforum"
    assert ui_facts["generate_js"] == ["submit_deforum"]
    assert ui_facts["report_slot_count"] == 1 and ui_facts["report_slot_is_html"] == "html"


def test_ui_settings_operations_still_target_original_field(ui_facts):
    for key in ("save", "load_all", "load_video", "paste"):
        assert ui_facts[key + "_first_input_is_settings_path"] == [True]
        assert ui_facts[key + "_outputs_contain_overview_path"] == [False]
    assert ui_facts["paste_outputs_contain_settings_path"] == [True]
    assert all(ui_facts["handler_arity_ok"].values())


def test_ui_copy_button_is_client_side_only(ui_facts):
    assert ui_facts["copy_dependencies"] == 1
    assert ui_facts["copy_js_reads_report"] == [True]
    assert ui_facts["copy_has_server_fn"] == [False]


NODE_DRIVER = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const scenario = process.argv[3];
const text = 'Deforum Generation Report\nStatus: Completed';
const button = { textContent: 'Copy report', dataset: {}, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; }, removeAttribute(k) { delete this.attrs[k]; } };
const copied = [];
global.document = {
  getElementById: (id) => (id === 'deforum_copy_report_btn' ? button : null),
  querySelector: (sel) => (sel === '#html_log_deforum .neo-report-copytext' && scenario !== 'empty' ? { textContent: '\n' + text + '\n' } : null),
  createElement: () => ({ style: {}, setAttribute() {}, select() {}, value: '' }),
  body: { appendChild() {}, removeChild() {} },
  execCommand: (c) => { copied.push('exec:' + c); return scenario === 'legacy_ok'; },
};
Object.defineProperty(global, 'navigator', { configurable: true, value: scenario.startsWith('legacy') ? {} : { clipboard: { writeText: async (t) => {
  if (scenario === 'reject') { throw new Error('denied'); }
  copied.push(t);
} } } });
const fn = eval('(' + src + ')');
fn().then((ret) => {
  console.log(JSON.stringify({ text: button.textContent, flash: button.dataset.neoFlash, label: button.attrs['aria-label'], copied, ret }));
  process.exit(0);
});
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("scenario,flash,label,copied", [
    ("ok", "ok", "Copied", ["Deforum Generation Report\nStatus: Completed"]),
    ("empty", "empty", "No report yet", []),
    ("reject", "fail", "Copy failed", ["exec:copy"]),
    ("legacy_ok", "ok", "Copied", ["exec:copy"]),
])
def test_copy_js_behaviour_in_node(ui_facts, tmp_path, scenario, flash, label, copied):
    (tmp_path / "copy.js").write_text(ui_facts["copy_js"], encoding="utf-8")
    (tmp_path / "driver.js").write_text(NODE_DRIVER, encoding="utf-8")
    out = subprocess.run(["node", str(tmp_path / "driver.js"), str(tmp_path / "copy.js"), scenario], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got["flash"] == flash and got["label"] == label and got["copied"] == copied and got["ret"] == []
    assert got["text"] == "Copy report"  # feedback never rewrites the button text (the icon and size stay intact)


def test_css_report_slot_geometry_and_legacy_blocks_hidden():
    css = (REPO / "style.css").read_text(encoding="utf-8")
    assert "--neo-report-h: 190px;" in css
    slot = css.split("#tab_deforum_interface #html_log_deforum {", 1)[1].split("}", 1)[0]
    for rule in ("height: var(--neo-report-h);", "min-height: var(--neo-report-h);", "max-height: var(--neo-report-h);", "overflow-x: hidden !important;", "overflow-y: auto !important;"):
        assert rule in slot  # !important: Gradio writes inline `overflow: visible` on this Block (found in a real browser)
    assert "#html_log_deforum .performance { display: none !important; }" in css


def test_ui_single_toolbar_row(ui_facts):
    assert ui_facts["toolbar_count"] == 1 and ui_facts["video_controls_row_present"] is False
    kids = ui_facts["toolbar_children"]
    stock = ["deforum_open_folder", "save_deforum", "save_zip_deforum", "deforum_send_to_img2img", "deforum_send_to_inpaint", "deforum_send_to_extras"]
    # The Deforum folder button sits where Forge's (now hidden) one is; Forge's own buttons keep their ids and order.
    assert kids[:7] == ["deforum_open_generation_folder"] + stock
    assert kids[7:] == ["deforum_show_video_btn", "deforum_update_video_btn", "deforum_close_video_btn", "deforum_copy_report_btn"]
    btns = ui_facts["toolbar_buttons"]
    assert btns["deforum_open_folder"]["visible"] is False and btns["deforum_open_generation_folder"]["visible"] is True
    assert [btns[k]["visible"] for k in kids[7:]] == [True, False, False, True]
    assert [btns[k]["value"] for k in kids[7:]] == ["Show video", "Update video", "Close video", "Copy report"]


def test_ui_video_buttons_wiring(ui_facts):
    expected = ["deforum_video_area", "deforum_close_video_btn", "deforum_update_video_btn", "deforum_show_video_btn"]
    assert ui_facts["show_deps"] == ui_facts["update_deps"] == ui_facts["close_deps"] == [expected]
    assert ui_facts["video_close_after_generate"] == [True]  # an open viewer is closed once the new result arrives


def test_toolbar_icons_tooltips_and_css():
    import re
    from scripts.deforum_helpers import ui_icons
    css = (REPO / "style.css").read_text(encoding="utf-8")
    src = (REPO / "scripts" / "deforum_helpers" / "ui_right.py").read_text(encoding="utf-8")
    for eid, name in ui_icons.RESULT_TOOL_ICONS.items():
        assert name in ui_icons.icon_names(), name
    style = ui_icons.button_icon_style(ui_icons.RESULT_TOOL_ICONS, flash_icons=ui_icons.COPY_FLASH_ICONS)
    for eid in ui_icons.RESULT_TOOL_ICONS:
        assert f"#{eid}::before" in style
    assert style.count('data-neo-flash=') == 3 and "http" not in style.replace("http://www.w3.org/2000/svg", "")
    for tip in ("Show video", "Update video", "Close video", "Copy report"):
        assert f'tooltip="{tip}"' in src
    assert "deforum_video_controls" not in src and "neo-video-controls" not in css
    assert "#image_buttons_deforum::before" in css and "font-size: 0 !important;" in css and "button:focus-visible" in css
    notices = (REPO / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    for name in set(ui_icons.RESULT_TOOL_ICONS.values()) | set(ui_icons.COPY_FLASH_ICONS.values()):
        assert name in notices, name


def test_schedule_failure_presentation_and_legacy_json():
    class ScheduleError(ValueError):
        parameter = "strength_schedule"
        label = "Strength schedule"
        keyframe = 157
        evaluation_frame = 157
        expression = "(0.8ч5)"
        stage = "evaluation"
        original_error = "ValueError: forbidden control characters"
    error = ScheduleError("Invalid schedule: Strength schedule")
    report = gr_mod.failure_report(f"ScheduleError: {error}", error=error)
    text = report.to_text()
    assert "Parameter: Strength schedule" in text
    assert "Keyframe: 157" in text and "Evaluation frame:" not in text
    assert "Invalid entry: 157: (0.8ч5)" in text
    assert "Parameter ID: strength_schedule" in text
    assert "<summary>Technical details</summary>" in report.to_html()
    assert report.to_dict()["schema_version"] == 1
    assert "diagnostic" not in report.to_dict()


def test_unknown_failure_details_are_escaped():
    report = gr_mod.failure_report("ValueError: <script>", error=ValueError("<script>"))
    assert "<script>" not in report.to_html()
    assert "&lt;script&gt;" in report.to_html()
    assert "Original error: ValueError: <script>" in report.to_text()


def test_compact_navigation_and_show_info_default(ui_facts):
    assert ui_facts["main_tabs"] == ["Overview", "Keyframes", "Prompts", "Init", "ControlNet", "Output", "Advanced"]
    wan_tabs = ["Wan Video"] if ui_facts["wan_enabled"] else []
    assert ui_facts["advanced_tabs"] == ["FreeU", "Kohya HR Fix", "Hybrid Video", "Distribution",
                                        *wan_tabs, "Camera Shakify", "Parseq"]
    assert ui_facts["show_info_default"] is False
    assert ui_facts["show_info_excluded_from_ui_defaults"] is True
    defaults = json.loads((REPO / "scripts" / "default_settings.txt").read_text(encoding="utf-8"))
    assert defaults["show_info_on_ui"] is False


# --------------------------------------------------------------------------- OVERVIEW-CONSOLIDATION-001

def test_run_tab_removed_and_overview_layout(ui_facts):
    assert "Run" not in ui_facts["main_tabs"]
    assert ui_facts["overview_child_ids"][-3:] == ["deforum_overview_field_icon_style", "deforum_overview_extras", "deforum_overview_performance"]
    assert ui_facts["extras_label"] == "Batch, Resume & Extras" and ui_facts["extras_open"] is False
    assert ui_facts["seed_batch_same_row"] is True
    assert ui_facts["seed_group_children"] == ["deforum_overview_seed", "deforum_overview_seed_random"]
    assert ui_facts["batch_group_children"] == ["deforum_overview_batch_name", "deforum_overview_append_timestring"]


def test_canonical_base_parameters_have_exactly_one_component(ui_facts):
    counts = ui_facts["label_counts"]
    for label in ("Sampler", "Scheduler", "Steps", "Width", "Height", "Seed", "Batch name", "Restore faces", "Tiling"):
        assert counts[label] == 1, label
    for label in ("Animation mode", "Max frames", "FPS", "Cadence"):  # canonical on Overview only (OVERVIEW-CANONICAL-001)
        assert counts[label] == 1, label
    assert ui_facts["canonical_overview_fields"][:11] == ["sampler", "scheduler", "steps", "W", "H", "seed", "batch_name",
                                                         "animation_mode", "max_frames", "fps", "diffusion_cadence"]
    assert all(ui_facts["canonical_overview_in_generate"].values())
    assert ui_facts["duplicate_elem_ids"] == []


def test_generate_and_load_wiring_after_consolidation(ui_facts):
    assert ui_facts["generate_input_count"] == [ui_facts["component_names_count"] + 2]
    assert ui_facts["generate_output_count"] == [4]
    # settings components + error dialog only: no mirror outputs / loader fan-out
    assert ui_facts["load_all_outputs"] == [ui_facts["settings_names_count"] + 1]
    assert ui_facts["load_all_io_counts"][0][1] == ui_facts["load_all_outputs"][0]
    assert ui_facts["handler_arity_ok"] == {"load_all": True, "paste": True, "load_video": True}
    assert ui_facts["failed_load_untouched"] and ui_facts["failed_load_error_shown"] and ui_facts["failed_load_len"]


def test_no_mirror_infrastructure_left(ui_facts):
    assert ui_facts["mirror_api_removed"] is True
    # Only the Performance options still use Overview .input callbacks; FPS has a single submit normalizer.
    overview_inputs = [e for e in ui_facts["input_event_targets"] if e.startswith("deforum_overview_")]
    assert overview_inputs == ["deforum_overview_async_png", "deforum_overview_conditioning_cache"]
    assert ui_facts["fps_events"] == [["change", "Make GIF"], ["submit", "FPS"]]
    assert ui_facts["fps_submit_io"] == [[True, True]]
    assert ui_facts["dangling_refs"] == [] and ui_facts["duplicate_outputs"] == [] and ui_facts["duplicate_elem_ids"] == []


def test_canonical_overview_components_and_keyframes_output_cleanup(ui_facts):
    assert all(ui_facts["canonical_elem_ids"].values())  # exactly one component per preserved Overview elem_id
    for name in ("animation_mode", "max_frames", "fps", "diffusion_cadence"):
        assert ui_facts["canonical_paths"][name][-2:] == ["Overview", "row"], name
    assert ui_facts["keyframes_has_base_params"] == [] and ui_facts["output_has_fps"] is False
    fps = ui_facts["fps_component"]
    assert (fps["type"], fps["precision"], fps["min"], fps["max"], fps["value"]) == ("number", 0, 1, 240, 60)
    assert ui_facts["am_component"]["type"] == "radio"
    wan_modes = ["Wan Video"] if ui_facts["wan_enabled"] else []
    assert ui_facts["am_component"]["choices"] == ["2D", "3D", "Video Input", "Interpolation", *wan_modes]


def test_border_mode_is_dropdown_in_keyframes_motion(ui_facts):
    assert ui_facts["canonical_paths"]["border"][-4:-1] == ["Keyframes", "motion_noise_etc", "Motion"]
    border = ui_facts["border"]
    assert border["type"] == "dropdown" and border["label"] == "Border mode"
    assert [c[0] for c in border["choices"]] == ["replicate", "wrap"]
    assert ui_facts["border_always_visible"] is True  # no animation-mode handler targets Border (unchanged from 1.026)
    assert ui_facts["save_inputs_contain"] == [True] * 5


def test_fps_normalization_and_consumers(ui_facts):
    assert ui_facts["normalize_fps"] == [60, 60, 60, 60, 60, 1, 1, 1, 24, 240, 240]
    assert ui_facts["normalize_fps_fallback"] == [24, 60, 5]
    assert ui_facts["fps_submit_values"] == [60, 60, 1, 240, 25, 60, 30]
    assert ui_facts["fps_in_generate_inputs"] == 1
    consumers = ui_facts["fps_consumers"]
    for fn in ("direct_stitch_vid_from_frames", "upload_pics_to_interpolate", "save_settings", "change_gif_button_visibility"):
        assert fn in consumers, fn
    assert ("wan_generate_wrapper" in consumers) is ui_facts["wan_enabled"]
    assert ui_facts["wan_inputs_canonical"] == ([[True, True, True, True]] if ui_facts["wan_enabled"] else [])


def test_fps_loading_every_path_and_failed_load(ui_facts):
    expected = {"float": 24, "high": 240, "zero": 1, "none": 60, "text": 60, "legacy30": 30, "str": 48}
    for case, value in expected.items():
        assert ui_facts["fps_loaded"][case] == {"load_all": value, "paste": value, "load_video": value, "startup": value}, case
    assert ui_facts["fps_missing_key"] == {"load_all": 60, "load_video": 60}
    assert ui_facts["failed_fps"] == {k: {"__type__": "update"} for k in ("load_all", "paste", "load_video")}
    # FPS occurs exactly once in every loader's output list (Load Video Settings lost its redundant Overview output).
    assert ui_facts["fps_in_outputs"] == {"load_all": [1], "load_video": [1], "paste": [1]}
    assert ui_facts["load_video_io"] == [[ui_facts["video_names_count"] + 1, ui_facts["video_names_count"] + 1]]


def test_settings_roundtrip_and_mode_visibility(ui_facts):
    assert ui_facts["roundtrip_values"] == {"animation_mode": "3D", "max_frames": 77, "fps": 25, "diffusion_cadence": 4, "border": "wrap"}
    assert ui_facts["video_roundtrip_fps"] == 25
    assert ui_facts["am_load_outputs"] == {"load_all": [1], "paste": [1]}  # loaders write the canonical radio -> .change handlers fire
    assert ui_facts["am_dep_outputs_exist"] is True and ui_facts["am_unnamed_outputs"] == []
    vis = ui_facts["mode_visibility"]
    assert vis["2D"]["max_frames"] == vis["3D"]["max_frames"] == [True]
    assert vis["Video Input"] == {"max_frames": [False], "diffusion_cadence": [False], "guided_images_accord": [False]}
    assert vis["Interpolation"]["max_frames"] == [True] and vis["Interpolation"]["diffusion_cadence"] == [False]
    if ui_facts["wan_enabled"]:
        assert vis["Wan Video"]["max_frames"] == [True] and vis["Wan Video"]["diffusion_cadence"] == [True]
    else:
        assert "Wan Video" not in vis


def test_wan_option_and_settings_contract(ui_facts):
    enabled = ui_facts["wan_enabled"]
    assert ui_facts["wan_option"] is enabled
    assert ui_facts["wan_option_after_edit"] is enabled
    assert ui_facts["wan_registration"] == [False, "Enable experimental Wan Video integration", ["deforum", "Deforum"]]
    assert ui_facts["option_in_json"] is False
    assert ui_facts["generate_inputs_ordered"] is True
    assert ui_facts["component_names_count"] == 304
    assert ui_facts["dangling_refs"] == []
    assert bool(ui_facts["wan_fields_visible"]) is enabled
    assert bool(ui_facts["wan_events"]) is enabled
    assert ui_facts["blocked_imports"] == []
    assert ui_facts["wan_roundtrip"] == {
        "wan_seed": 473, "wan_qwen_model": "legacy-model", "wan_fixed_strength": 0.42, "wan_auto_download": False,
    }
    for unchanged, dialog in ui_facts["wan_loads"].values():
        assert unchanged is not enabled
        if enabled:
            assert dialog == ""
        else:
            assert "Wan Video integration is disabled." in dialog
    if not enabled:
        for marker in ("Connecting Wan", "for Wan generation", "Movement schedule references set up",
                       "WanModelValidator not available", "Flash Attention"):
            assert marker not in ui_facts["startup_log"]
        for key in ("direct_generation", "file_generation"):
            status, message, outdir, report = ui_facts[key]
            assert status == "FAILED" and outdir is None
            assert "Wan Video integration is disabled." in message
            assert "Wan Video integration is disabled." in report
        assert ui_facts["api_generation"] == [ui_facts["direct_generation"][:3]] * 2
        assert ui_facts["simple_api_generation"] == [400, ui_facts["direct_generation"][1]]
        assert ui_facts["rejected_generation_side_effects"] == [False, False, False]


def test_explicit_wan_off_rejects_startup_settings():
    facts = run_ui_harness("off", startup=True)
    assert facts["wan_option"] is False
    assert facts["startup_animation_mode"] in ("2D", "3D", "Video Input", "Interpolation")
    assert facts["startup_max_frames"] != 77
    assert facts["startup_rejected"] is True
    assert "Wan Video integration is disabled." in facts["startup_error"]
    assert facts["startup_unblock"] == [[False, {"__type__": "update"}]] * 2
    assert facts["startup_file"] == '{"animation_mode":"Wan Video","max_frames":77}'
    assert "Wan Video integration is disabled." in facts["startup_generation"][-1]


def test_random_seed_and_append_timestring(ui_facts):
    assert ui_facts["random_outputs"] == [["deforum_overview_seed"]] and ui_facts["random_inputs"] == [0]
    assert ui_facts["random_value"] == [-1]
    assert ui_facts["append_io"] == [[["deforum_overview_batch_name"], ["deforum_overview_batch_name"]]]
    assert ui_facts["append_results"] == ["MyAnimation_{timestring}", "MyAnimation_{timestring}", "_{timestring}", "_{timestring}",
                                          "a_{timestring}_x_{timestring}"]
    src = (REPO / "scripts" / "deforum_helpers" / "ui_overview.py").read_text(encoding="utf-8")
    assert 'tooltip="Random seed (-1)"' in src and 'tooltip="Append timestring"' in src
    from scripts.deforum_helpers import ui_icons
    assert ui_icons.FIELD_BUTTON_ICONS == {"deforum_overview_seed_random": "dice-5", "deforum_overview_append_timestring": "calendar-clock",
                                           "deforum_output_root_browse": "folder-open", "deforum_output_root_clear": "x",
                                           "deforum_overview_copy_output_dir": "clipboard-copy",
                                           "deforum_overview_open_output_dir": "folder-open"}
    assert all(n in ui_icons.icon_names() for n in ui_icons.FIELD_BUTTON_ICONS.values())
    assert "dice-5" in (REPO / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")


def test_eta_schedules_live_in_keyframes_sampler_with_conditional_visibility(ui_facts):
    for name, path in ui_facts["eta_paths"].items():
        assert path[3:6] == ["Keyframes", "tabs", "Sampler"], name
    assert ui_facts["sampler_change_outputs"] == ["enable_ddim_eta_scheduling", "enable_ancestral_eta_scheduling",
                                                "ancestral_eta_schedule", "ddim_eta_schedule"]
    assert ui_facts["eta_handlers"]["ddim"] == [["ddim_eta_schedule"]]
    assert ui_facts["eta_handlers"]["anc"] == [["ancestral_eta_schedule"]]
    for name, path in ui_facts["extras_paths"].items():
        assert "Batch, Resume & Extras" in path, name


def test_version_is_1_039():
    assert (REPO / "VERSION").read_text(encoding="utf-8").strip() == "1.039"
