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
import time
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
    report = gr_mod.build_report(gr_mod.STATUS_COMPLETED, _full_timing(), FULL_WRITER, frames=120, fps=15, video_created=True)
    assert report.to_text() == "\n".join([
        "Deforum Generation Report",
        "Status: Completed",
        "Frames: 120",
        "Output Duration: 8.00 s",
        "Render Loop: 74.31 s (1m 14s)",
        "Diffusion / Model Call (cumulative, inside Render Loop): 61.02 s (1m 01s)",
        "PNG Writer Worker Activity (cumulative, overlaps): 38.40 s",
        "Producer Wait / Backpressure (cumulative): 0.00 s",
        "Final PNG Drain: 0.52 s",
        "FFmpeg / Video Stitching: 1.80 s",
        "Total Job Time: 77.20 s (1m 17s)",
    ])


def test_interrupted_report_status():
    report = gr_mod.build_report(gr_mod.STATUS_INTERRUPTED, _full_timing(), None, frames=7, fps=10, video_created=False)
    text = report.to_text()
    assert "Status: Interrupted" in text and "Frames: 7" in text
    assert "Output Duration" not in text  # no video stitched -> no derived duration
    assert "PNG Writer" not in text and "Producer Wait" not in text  # no async writer -> not measured, not zero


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


def test_output_duration_only_when_video_created_and_fps_valid():
    t = gr_mod.JobTiming()
    for frames, fps, created, shown in ((30, 15, True, True), (30, 15, False, False), (30, 0, True, False), (None, 15, True, False)):
        text = gr_mod.build_report("Completed", t, None, frames=frames, fps=fps, video_created=created).to_text()
        assert ("Output Duration" in text) is shown


def test_report_contains_no_prompts_or_settings(tmp_path):
    prompt = "a secret positive prompt about dragons"
    report = gr_mod.build_report("Completed", _full_timing(), FULL_WRITER, frames=3, fps=10, video_created=True)
    for blob in (report.to_text(), report.to_html()):
        assert prompt not in blob and "seed" not in blob.lower() and "sampler" not in blob.lower()
        assert "\\" not in blob and ".png" not in blob and "hash" not in blob.lower()


def test_html_structure_copytext_and_escaping():
    report = gr_mod.failure_report("<script>alert(1)</script> & more", gr_mod.JobTiming())
    page = report.to_html()
    assert "<script>" not in page and "&lt;script&gt;" in page
    ok = gr_mod.build_report("Completed", _full_timing(), FULL_WRITER, frames=120, fps=15, video_created=True)
    page = ok.to_html()
    assert page.count('class="neo-report-copytext"') == 1 and "hidden" in page
    # The hidden copy text equals to_text() (HTML-escaped) and nothing else.
    inner = page.split('hidden>', 1)[1].split("</pre>", 1)[0]
    assert inner.replace("&amp;", "&") == ok.to_text()
    assert "Wall-clock" in page and "Cumulative" in page
    assert page.index("Render Loop") < page.index("Total Job Time")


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
    assert "timing.measure('final_drain')" in run_src and "timing.add('ffmpeg', ffmpeg_elapsed)" in run_src
    assert run_src.index("timing.start('total')") < run_src.index("process_args(args_dict, i)")
    assert run_src.index("timing.measure('final_drain')") < run_src.index("ffmpeg_stitch_video(ffmpeg_location")
    assert "return processed.images, root.timestring, generation_info_js, report_html" in run_src
    assert "processed.info" not in run_src.split("return processed.images")[1].split("\n")[0]


# --------------------------------------------------------------------------- UI wiring + Copy action

@pytest.fixture(scope="module")
def ui_facts():
    pytest.importorskip("gradio")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    proc = subprocess.run([sys.executable, str(REPO / "tests" / "ui_wiring_harness.py")], capture_output=True, text=True,
                          encoding="utf-8", env=env, timeout=300, cwd=str(REPO))
    lines = [l for l in proc.stdout.splitlines() if l.startswith("HARNESS_RESULT ")]
    assert lines, proc.stdout[-2000:] + proc.stderr[-2000:]
    facts = json.loads(lines[-1].split(" ", 1)[1])
    assert "error" not in facts, facts.get("error")
    return facts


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
const button = { textContent: 'Copy report', dataset: {} };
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
  console.log(JSON.stringify({ label: button.textContent, copied, ret }));
  process.exit(0);
});
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("scenario,label,copied", [
    ("ok", "Copied", ["Deforum Generation Report\nStatus: Completed"]),
    ("empty", "No report yet", []),
    ("reject", "Copy failed", ["exec:copy"]),
    ("legacy_ok", "Copied", ["exec:copy"]),
])
def test_copy_js_behaviour_in_node(ui_facts, tmp_path, scenario, label, copied):
    (tmp_path / "copy.js").write_text(ui_facts["copy_js"], encoding="utf-8")
    (tmp_path / "driver.js").write_text(NODE_DRIVER, encoding="utf-8")
    out = subprocess.run(["node", str(tmp_path / "driver.js"), str(tmp_path / "copy.js"), scenario], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got["label"] == label and got["copied"] == copied and got["ret"] == []


def test_css_report_slot_geometry_and_legacy_blocks_hidden():
    css = (REPO / "style.css").read_text(encoding="utf-8")
    assert "--neo-report-h: 136px;" in css
    slot = css.split("#tab_deforum_interface #html_log_deforum {", 1)[1].split("}", 1)[0]
    for rule in ("height: var(--neo-report-h);", "min-height: var(--neo-report-h);", "max-height: var(--neo-report-h);", "overflow: auto;"):
        assert rule in slot
    assert "#html_log_deforum .performance { display: none !important; }" in css
