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

"""PARTIAL-VIDEO-FINALIZATION-001: interrupted / failed jobs keep their results and attempt a partial base MP4.

No Forge installation is required: pure helper tests, run_deforum.py under the stubbed Harness of
generation_report_test.py, source-structure checks for render.py, and an optional real FFmpeg stitch."""

import ast
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from generation_report_test import Harness, _text, apw

REPO = Path(__file__).resolve().parent.parent
HELPERS = REPO / "scripts" / "deforum_helpers"

_spec = importlib.util.spec_from_file_location("_partial_output_under_test", HELPERS / "partial_output.py")
po = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(po)

TS = "20260101000000"
INTERP = {"frame_interpolation_engine": "RIFE v4.6", "frame_interpolation_x_amount": 2, "frame_interpolation_slow_mo_enabled": False,
          "frame_interpolation_slow_mo_amount": 2, "frame_interpolation_keep_imgs": False, "frame_interpolation_use_upscaled": False,
          "frame_interpolation_on_interrupt": True}


@pytest.fixture(scope="session", autouse=True)
def start_server():
    yield


REAL_PROBE = po.probe_video


@pytest.fixture(autouse=True)
def fake_probe(monkeypatch):
    """The helper tests write placeholder bytes instead of real videos (the real FFmpeg test restores the probe)."""
    monkeypatch.setattr(po, "probe_video", lambda path: po.VideoInfo())


def touch_frames(outdir, indices, ts=TS):
    for n in indices:
        (Path(outdir) / f"{ts}_{n:09d}.png").write_bytes(b"x")


def frames_hook(indices):
    def hook(h, root):
        touch_frames(h.outdir, indices)
    return hook


def make(tmp_path, monkeypatch, **kw):
    (tmp_path / "j").mkdir()
    return Harness(tmp_path / "j", monkeypatch, **kw)


def report_json(h):
    return json.loads((h.outdir / f"{h.timestring}_report.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- frame sequence

def test_sequence_ignores_unrelated_files(tmp_path):
    touch_frames(tmp_path, range(4))
    touch_frames(tmp_path, range(10, 12), ts="20250101000000")  # another output identity
    (tmp_path / f"{TS}_depth_000000001.png").write_bytes(b"x")
    (tmp_path / f"{TS}_000000004.png.part").write_bytes(b"x")
    (tmp_path / f"{TS}.mp4").write_bytes(b"x")
    (tmp_path / "notes.png").write_bytes(b"x")
    seq = po.find_frame_sequence(str(tmp_path), TS)
    assert (seq.start, seq.count, seq.total, seq.contiguous) == (0, 4, 4, True)


def test_sequence_resume_numbering_and_gaps(tmp_path):
    touch_frames(tmp_path, [5, 6, 7])
    assert po.find_frame_sequence(str(tmp_path), TS).start == 5
    touch_frames(tmp_path, [9, 10])  # gap at 8: never stitched across
    seq = po.find_frame_sequence(str(tmp_path), TS)
    assert (seq.start, seq.count, seq.total, seq.contiguous, seq.last) == (5, 3, 5, False, 7)


def test_sequence_empty_and_missing_dir(tmp_path):
    assert po.find_frame_sequence(str(tmp_path), TS).count == 0
    assert po.find_frame_sequence(str(tmp_path / "nope"), TS).count == 0
    assert po.find_frame_sequence(None, TS).count == 0


# --------------------------------------------------------------------------- stitch helper

def test_stitch_passes_start_and_count_not_max_frames(tmp_path):
    touch_frames(tmp_path, range(7, 12))
    calls = []

    def stitch(**kw):
        calls.append(kw)
        Path(kw["outmp4_path"]).write_bytes(b"video")

    out = tmp_path / f"{TS}.mp4"
    res = po.stitch_base_video(stitch, str(tmp_path), TS, str(out), fps=10)
    assert res.created and res.frames == 5 and res.error is None
    assert calls[0]["stitch_from_frame"] == 7 and calls[0]["stitch_to_frame"] == 5 and calls[0]["fps"] == 10
    assert out.read_bytes() == b"video" and not list(tmp_path.glob(".*_partial_*"))


def test_stitch_zero_frames_does_not_invoke_ffmpeg(tmp_path):
    def stitch(**kw):
        raise AssertionError("must not be called")
    res = po.stitch_base_video(stitch, str(tmp_path), TS, str(tmp_path / "o.mp4"))
    assert not res.created and not res.attempted and res.error is None


def test_stitch_failure_preserves_pngs_and_existing_mp4(tmp_path):
    touch_frames(tmp_path, range(3))
    existing = tmp_path / f"{TS}.mp4"
    existing.write_bytes(b"valid-old")

    def stitch(**kw):
        Path(kw["outmp4_path"]).write_bytes(b"half")
        raise RuntimeError("ffmpeg died")

    res = po.stitch_base_video(stitch, str(tmp_path), TS, str(existing))
    assert not res.created and isinstance(res.error, RuntimeError)
    assert existing.read_bytes() == b"valid-old"
    assert len(list(tmp_path.glob("*.png"))) == 3 and not list(tmp_path.glob(".*_partial_*"))


def test_stitch_empty_output_is_a_failure(tmp_path):
    touch_frames(tmp_path, range(2))
    res = po.stitch_base_video(lambda **kw: None, str(tmp_path), TS, str(tmp_path / "o.mp4"))
    assert not res.created and res.error is not None and not (tmp_path / "o.mp4").exists()


def test_temp_output_is_unique_and_legacy_file_untouched(tmp_path):
    touch_frames(tmp_path, range(2))
    legacy = tmp_path / f"{TS}_partial_tmp.mp4"
    legacy.write_bytes(b"legacy")
    seen = []

    def stitch(**kw):
        seen.append(kw["outmp4_path"])
        Path(kw["outmp4_path"]).write_bytes(b"v")
        Path(kw["outmp4_path"] + ".temp.mp4").write_bytes(b"sidecar")  # audio/subtitle sidecar of this attempt

    out = tmp_path / f"{TS}.mp4"
    assert po.stitch_base_video(stitch, str(tmp_path), TS, str(out)).created
    assert po.stitch_base_video(stitch, str(tmp_path), TS, str(out)).created
    assert seen[0] != seen[1] and legacy.read_bytes() == b"legacy" and Path(seen[0]).parent == tmp_path
    assert Path(seen[0]).suffix == ".mp4" and Path(seen[0]) != legacy
    assert sorted(p.name for p in tmp_path.glob("*.mp4")) == sorted([legacy.name, out.name])
    assert not list(tmp_path.glob(".*partial*"))


def test_failed_stitch_cleans_only_own_files(tmp_path):
    touch_frames(tmp_path, range(2))
    other = tmp_path / f".{TS}_partial_other.mp4"
    other.write_bytes(b"not mine")
    existing = tmp_path / f"{TS}.mp4"
    existing.write_bytes(b"valid-old")

    def stitch(**kw):
        Path(kw["outmp4_path"] + ".temp.mp4").write_bytes(b"x")
        raise RuntimeError("fail")

    assert not po.stitch_base_video(stitch, str(tmp_path), TS, str(existing)).created
    assert other.read_bytes() == b"not mine" and existing.read_bytes() == b"valid-old"
    assert sorted(p.name for p in tmp_path.glob(".*")) == [other.name]


# --------------------------------------------------------------------------- writer safety on every path

@pytest.mark.parametrize("kind", ["false", "raises"])
@pytest.mark.parametrize("interrupted", [False, True])
def test_unsafe_writer_shutdown_blocks_all_postprocessing(tmp_path, monkeypatch, kind, interrupted):
    h = make(tmp_path, monkeypatch, async_setting=True, interrupted=interrupted, make_gif=True,
             video_extra=dict(INTERP, delete_imgs=True, r_upscale_video=True))
    seen = []
    h.mod.make_gifski_gif = lambda **k: seen.append("gif")
    h.mod.make_upscale_v2 = lambda **k: seen.append("upscale")
    h.mod.handle_imgs_deletion = lambda **k: seen.append("delete")
    def bad(self, timeout=None):
        if kind == "raises":
            raise OSError("join failed")
        return False
    monkeypatch.setattr(apw.AsyncPngWriter, "shutdown", bad)
    out = h.run()
    text = _text(out[3])
    assert out[0] is None and "Status: Failed" in text and "Completed" not in text and "Interrupted" not in text
    assert ("join failed" in text) if kind == "raises" else ("did not stop in time" in text)
    assert h.stitch_calls == [] and h.interp_calls == [] and seen == []
    assert "fail_job" in h.calls and "complete_job" not in h.calls
    assert len(list(h.outdir.glob(f"{TS}_00000000?.png"))) == 3  # artifacts preserved


def test_safe_writer_still_completes_and_interrupts(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, async_setting=True)
    assert "Status: Completed" in _text(h.run()[3])
    (tmp_path / "i").mkdir()
    h = Harness(tmp_path / "i", monkeypatch, async_setting=True, interrupted=True)
    assert "Status: Interrupted" in _text(h.run()[3]) and len(h.stitch_calls) == 1


def test_existing_failure_diagnostic_preserved_when_shutdown_unsafe(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, async_setting=True, render_error=ValueError("original problem"))
    monkeypatch.setattr(apw.AsyncPngWriter, "shutdown", lambda self, timeout=None: False)
    text = _text(h.run()[3])
    assert "original problem" in text and h.stitch_calls == []


# --------------------------------------------------------------------------- run_deforum lifecycle

def test_normal_completion_keeps_legacy_stitch(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch)
    out = h.run()
    text = _text(out[3])
    assert "Status: Completed" in text and "complete_job" in h.calls
    assert len(h.stitch_calls) == 1
    kw = h.stitch_calls[0]
    assert kw["stitch_from_frame"] == 0 and kw["stitch_to_frame"] == 3 and kw["outmp4_path"].endswith("v.mp4")
    assert report_json(h)["output_duration_seconds"] == pytest.approx(0.3)


@pytest.mark.parametrize("async_on", [False, True])
def test_interrupt_after_frames_builds_partial_video(tmp_path, monkeypatch, async_on):
    h = make(tmp_path, monkeypatch, interrupted=True, async_setting=async_on)
    out = h.run()
    text = _text(out[3])
    assert "Status: Interrupted" in text and "complete_job" not in h.calls and "fail_job" not in h.calls
    kw = h.stitch_calls[0]
    assert kw["stitch_from_frame"] == 0 and kw["stitch_to_frame"] == 3  # frames 0-2; depth map and .part excluded
    assert re.search(r"\.\d+_partial_\w+\.mp4$", kw["outmp4_path"])
    data = report_json(h)
    assert data["status"] == "Interrupted" and data["output_duration_seconds"] == pytest.approx(0.3)
    assert out[0] is not None  # existing Generate callback arity / payload
    assert len(out) == 4
    assert len(list(h.outdir.glob(f"{TS}_0000000??.png"))) >= 3


def test_interrupt_with_resume_numbering_and_gap(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, interrupted=True, render_hook=frames_hook([4, 5, 6, 9]))
    out = h.run()
    kw = h.stitch_calls[0]
    assert kw["stitch_from_frame"] == 4 and kw["stitch_to_frame"] == 3
    data = report_json(h)
    assert data["frames"] == 4 and data["output_duration_seconds"] == pytest.approx(0.3)  # duration of the stitched run only
    assert "Status: Interrupted" in _text(out[3])


def test_interrupt_before_first_frame_does_not_call_ffmpeg(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, interrupted=True, render_hook=lambda h, root: None, video_extra=INTERP)
    out = h.run()
    assert h.stitch_calls == [] and h.interp_calls == []
    text = _text(out[3])
    assert "Status: Interrupted" in text and "Output Duration" not in text


def test_skip_video_creation_is_respected(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, interrupted=True, video_extra=dict(INTERP, skip_video_creation=True))
    h.run()
    assert h.stitch_calls == [] and h.interp_calls == []


def test_ffmpeg_failure_on_interrupt_preserves_results(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, interrupted=True, ffmpeg=RuntimeError("no ffmpeg"), video_extra=INTERP)
    existing = h.outdir / "v.mp4"
    existing.write_bytes(b"valid-old")
    out = h.run()
    text = _text(out[3])
    assert "Status: Interrupted" in text and "Partial video could not be created" in text and "Output Duration" not in text
    assert existing.read_bytes() == b"valid-old"
    assert len(list(h.outdir.glob(f"{TS}_00000000?.png"))) == 3 and not list(h.outdir.glob(".*_partial_*"))
    assert h.interp_calls == []  # no safe base video -> no interpolation


def test_interrupt_does_not_delete_images_or_run_gif_upscale(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, interrupted=True, make_gif=True, video_extra={"delete_imgs": True, "delete_input_frames": True, "r_upscale_video": True})
    seen = []
    h.mod.handle_imgs_deletion = lambda **k: seen.append("imgs")
    h.mod.handle_input_frames_deletion = lambda **k: seen.append("inputs")
    h.mod.make_gifski_gif = lambda **k: seen.append("gif")
    h.mod.make_upscale_v2 = lambda **k: seen.append("upscale")
    h.run()
    assert seen == []
    h2 = make(tmp_path / "n", monkeypatch, make_gif=True, video_extra={"delete_imgs": True}) if (tmp_path / "n").mkdir() is None else None
    seen2 = []
    h2.mod.handle_imgs_deletion = lambda **k: seen2.append("imgs")
    h2.mod.make_gifski_gif = lambda **k: seen2.append("gif")
    h2.run()
    assert seen2 == ["gif"]  # a GIF that produced no file keeps the source frames


@pytest.mark.parametrize("setting,expected_calls", [(True, 1), (False, 0)])
def test_interpolate_on_interrupt_setting(tmp_path, monkeypatch, setting, expected_calls):
    h = make(tmp_path, monkeypatch, interrupted=True, video_extra=dict(INTERP, frame_interpolation_on_interrupt=setting))
    out = h.run()
    assert len(h.interp_calls) == expected_calls
    assert "Status: Interrupted" in _text(out[3])
    assert len(h.stitch_calls) == 1  # the base video is made either way


def test_interpolate_on_interrupt_missing_key_defaults_on(tmp_path, monkeypatch):
    extra = {k: v for k, v in INTERP.items() if k != "frame_interpolation_on_interrupt"}
    h = make(tmp_path, monkeypatch, interrupted=True, video_extra=extra)
    h.run()
    assert len(h.interp_calls) == 1


def test_interpolate_on_interrupt_needs_two_frames_and_no_gaps(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, interrupted=True, video_extra=INTERP, render_hook=frames_hook([0]))
    h.run()
    assert len(h.stitch_calls) == 1 and h.interp_calls == []
    (tmp_path / "g").mkdir()
    h = Harness(tmp_path / "g", monkeypatch, interrupted=True, video_extra=INTERP, render_hook=frames_hook([0, 1, 5]))
    h.run()
    assert h.interp_calls == []


def test_interpolation_failure_after_interrupt_stays_interrupted(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, interrupted=True, video_extra=INTERP, interp_error=RuntimeError("rife"))
    out = h.run()
    text = _text(out[3])
    assert "Status: Interrupted" in text and "Interpolation after the interrupt failed" in text
    assert len(h.stitch_calls) == 1


def test_normal_completion_interpolates_regardless_of_interrupt_setting(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, video_extra=dict(INTERP, frame_interpolation_on_interrupt=False))
    out = h.run()
    assert len(h.interp_calls) == 1 and "Status: Completed" in _text(out[3])


@pytest.mark.parametrize("async_on", [False, True])
def test_genuine_failure_keeps_failed_status_and_salvages_video(tmp_path, monkeypatch, async_on):
    err = ValueError("Sizes of tensors must match")
    h = make(tmp_path, monkeypatch, async_setting=async_on, render_error=err, video_extra=INTERP)
    out = h.run()
    text = _text(out[3])
    assert out[0] is None and "Status: Failed" in text and "Sizes of tensors must match" in text
    assert "fail_job" in h.calls and "complete_job" not in h.calls
    assert len(h.stitch_calls) == 1 and h.stitch_calls[0]["stitch_to_frame"] == 1
    assert h.interp_calls == []  # no interpolation after a failure in this patch
    assert report_json(h)["output_duration_seconds"] == pytest.approx(0.1)
    assert h.close_calls == 1


def test_genuine_failure_while_interrupt_flag_set_is_not_interrupted(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, interrupted=True, render_error=ValueError("boom"))
    out = h.run()
    assert "Status: Failed" in _text(out[3]) and "boom" in _text(out[3])


def test_failure_without_frames_has_no_video(tmp_path, monkeypatch):
    def hook(h, root):
        raise ValueError("early")
    h = make(tmp_path, monkeypatch, render_hook=hook)
    out = h.run()
    assert h.stitch_calls == [] and "Status: Failed" in _text(out[3]) and "Output Duration" not in _text(out[3])


def test_failure_respects_skip_video_creation(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, render_error=ValueError("x"), video_extra={"skip_video_creation": True})
    h.run()
    assert h.stitch_calls == []


def test_failed_salvage_keeps_original_diagnostic(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, render_error=ValueError("original problem"), ffmpeg=RuntimeError("ffmpeg problem"))
    out = h.run()
    text = _text(out[3])
    assert "original problem" in text and "ffmpeg problem" not in text and "Output Duration" not in text
    assert (h.outdir / f"{TS}_000000000.png").exists()


def test_writer_error_blocks_salvage_and_keeps_artifacts(tmp_path, monkeypatch):
    def hook(h, root):
        touch_frames(h.outdir, range(2))
        blocker = h.outdir / "afile"
        blocker.write_bytes(b"x")
        root.async_png_writer.submit_pil(Image.new("RGB", (4, 4)), str(blocker / "x.png"))  # cannot be written
        raise ValueError("render broke")
    h = make(tmp_path, monkeypatch, async_setting=True, render_hook=hook)
    out = h.run()
    assert h.stitch_calls == [] and "Status: Failed" in _text(out[3])
    assert len(list(h.outdir.glob(f"{TS}_00000000?.png"))) == 2


def test_writer_unconfirmed_shutdown_blocks_salvage(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, async_setting=True, render_error=ValueError("x"))
    monkeypatch.setattr(apw.AsyncPngWriter, "shutdown", lambda self, timeout=None: False)
    h.run()
    assert h.stitch_calls == []


def test_writer_drain_failure_on_interrupt_is_visible_failure(tmp_path, monkeypatch):
    def hook(h, root):
        touch_frames(h.outdir, range(2))
        blocker = h.outdir / "afile"
        blocker.write_bytes(b"x")
        root.async_png_writer.submit_pil(Image.new("RGB", (4, 4)), str(blocker / "x.png"))
    h = make(tmp_path, monkeypatch, async_setting=True, interrupted=True, render_hook=hook)
    out = h.run()
    assert h.stitch_calls == [] and "Status: Failed" in _text(out[3])


# --------------------------------------------------------------------------- render.py cooperative stop (source structure)

def test_render_generate_results_are_checked_before_use():
    src = (HELPERS / "render.py").read_text(encoding="utf-8")
    calls = [m.start() for m in re.finditer(r"= generate\(args, keys", src)]
    assert len(calls) == 3  # optical flow redo, diffusion redo, final diffusion
    for pos in calls:
        following = src[pos:].split("\n", 3)
        assert " is None" in following[1] or " is None" in following[2]  # None checked before image processing
    boundary = src.split("while frame_idx < anim_args.max_frames:")[1][:300]
    assert "if job_registry.pause_point(lambda: state.interrupted) or state.interrupted:" in boundary
    assert "state.skipped" not in src  # Forge's Skip flag is no longer a pause signal
    # a confirmed stop ends the frame before any further diffusion
    assert re.search(r"if state\.interrupted:[^\n]*\n\s+break\n\n\s+# generation\n\s+image = generate", src)


# --------------------------------------------------------------------------- setting: definition, load, visibility

def _output_args_entry():
    tree = ast.parse((HELPERS / "args.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "DeforumOutputArgs":
            for d in ast.walk(node):
                if isinstance(d, ast.Dict):
                    for k, v in zip(d.keys, d.values):
                        if isinstance(k, ast.Constant) and k.value == "frame_interpolation_on_interrupt":
                            return ast.literal_eval(v)
    return None


def test_setting_definition():
    entry = _output_args_entry()
    assert entry["label"] == "Interpolate on interrupt" and entry["type"] == "checkbox" and entry["value"] is True
    assert entry["visible"] is False  # shown only through the engine visibility rule
    ui = (HELPERS / "ui_elements.py").read_text(encoding="utf-8")
    assert ui.count("create_gr_elem(dv.frame_interpolation_on_interrupt)") == 1
    assert ui.index("frame_interpolation_on_interrupt = create_gr_elem") > ui.index("frame_interpolation_engine = create_gr_elem")


def test_old_settings_file_without_key_keeps_default_on(tmp_path):
    tree = ast.parse((HELPERS / "settings.py").read_text(encoding="utf-8"))
    fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("load_args", "get_keys_to_exclude")]
    ns = {"os": __import__("os"), "json": json, "_UNSET": object(), "set_batch_shifter_output_root": lambda v: None,
          "handle_deprecated_settings": lambda j: None, "require_animation_mode": lambda m: None, "SHIFTER_OUTPUT_ROOT_KEY": "k"}
    exec(compile(ast.Module(body=fns, type_ignores=[]), "<settings>", "exec"), ns)

    def load(jdata):
        f = tmp_path / "s.json"
        f.write_text(json.dumps(jdata), encoding="utf-8")
        video = SimpleNamespace(frame_interpolation_on_interrupt=True, fps=60)
        empty = SimpleNamespace()
        root = SimpleNamespace(animation_prompts={})
        anim = SimpleNamespace(animation_mode="2D")
        assert ns["load_args"]({}, empty, anim, empty, empty, empty, empty, empty, video, [SimpleNamespace(name=str(f))], root, 0, SimpleNamespace()) is True
        return video
    assert load({"fps": 24}).frame_interpolation_on_interrupt is True        # old file: default ON
    assert load({"frame_interpolation_on_interrupt": False}).frame_interpolation_on_interrupt is False
    assert "frame_interpolation_on_interrupt" not in ns["get_keys_to_exclude"]()  # serialized like every other output setting


def test_visibility_only_with_engine():
    from ui_initial_visibility_test import Component  # same pure-callback harness as the visibility tests
    from collections import defaultdict
    tree = ast.parse((HELPERS / "gradio_funcs.py").read_text(encoding="utf-8"))
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    ns = {"gr": SimpleNamespace(update=lambda **kw: {"__type__": "update", **kw}), "gradio_f_interp_get_fps_and_fcount": lambda *a: None}
    exec(compile(ast.Module(body=functions, type_ignores=[]), "<visibility>", "exec"), ns)
    comps = defaultdict(Component)
    for name, value in {"animation_mode": "2D", "sampler": "Euler", "diffusion_cadence": 1, "depth_algorithm": "Midas", "hybrid_composite": "None",
                        "hybrid_motion": "None", "hybrid_comp_mask_type": "None", "optical_flow_cadence": "None",
                        "optical_flow_redo_generation": "None", "frame_interpolation_engine": "None", "seed_behavior": "iter",
                        "noise_type": "perlin", "color_coherence": "None"}.items():
        comps[name].value = value
    rules = ns["handle_change_functions"](comps)
    for engine, visible in [("None", False), ("RIFE v4.6", True), ("FILM", True)]:
        comps["frame_interpolation_engine"].value = engine
        ns["apply_initial_visibility"](rules)
        assert comps["frame_interpolation_on_interrupt"].visible is visible


# --------------------------------------------------------------------------- real FFmpeg (only when a binary exists)

def _ffmpeg():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


@pytest.mark.skipif(_ffmpeg() is None, reason="FFmpeg is not available")
def test_real_ffmpeg_partial_stitch_frame_count(tmp_path, monkeypatch):
    monkeypatch.setattr(po, "probe_video", REAL_PROBE)
    exe = _ffmpeg()
    for n in range(5, 12):  # resumed numbering: frames 5..11
        Image.new("RGB", (64, 64), (n * 20, 10, 10)).save(tmp_path / f"{TS}_{n:09d}.png")
    Image.new("RGB", (64, 64)).save(tmp_path / f"{TS}_depth_000000006.png")
    Image.new("RGB", (64, 64)).save(tmp_path / f"{TS}_000000020.png")  # detached frame after a gap
    img_pattern = str(tmp_path / f"{TS}_%09d.png")

    def stitch(outmp4_path, stitch_from_frame, stitch_to_frame, fps, imgs_path):
        cmd = [exe, "-y", "-r", str(float(fps)), "-start_number", str(stitch_from_frame), "-i", imgs_path, "-frames:v", str(stitch_to_frame),
               "-c:v", "libx264", "-vf", f"fps={float(fps)}", "-pix_fmt", "yuv420p", "-pattern_type", "sequence", outmp4_path]
        done = subprocess.run(cmd, capture_output=True, text=True)
        if done.returncode != 0:
            raise RuntimeError(done.stderr)

    out = tmp_path / f"{TS}.mp4"
    res = po.stitch_base_video(stitch, str(tmp_path), TS, str(out), fps=10, imgs_path=img_pattern)
    assert res.created and res.frames == 7 and out.exists()
    probe = subprocess.run([exe, "-i", str(out), "-f", "null", "-"], capture_output=True, text=True).stderr
    frames = [int(m) for m in re.findall(r"frame=\s*(\d+)", probe)]
    assert frames and frames[-1] == 7
