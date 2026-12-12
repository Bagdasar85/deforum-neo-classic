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

"""POST-PROCESSING-WARNINGS-001: generation status and postprocessing results are separate and truthful.

Three kinds of tests, none needs Forge or a GPU:
* mocked failure injection: run_deforum.py under the stubbed Harness of generation_report_test.py;
* stubbed models: the real RIFE / FILM engine code (interpolation_cancellation_test.Engines);
* real FFmpeg: the real stitch / mux / publication code on synthetic PNGs and audio (skipped without a binary).
"""

import importlib.util
import json
import shutil
import sys
import types
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from generation_report_test import Harness, _text, gr_mod
from interpolation_cancellation_test import ENGINES, TS as ENGINE_TS, Cancel, Engines

REPO = Path(__file__).resolve().parent.parent
HELPERS = REPO / "scripts" / "deforum_helpers"
TS = "20260101000000"
PKG = "fakedeforum"
INTERP = {"frame_interpolation_engine": "RIFE v4.6", "frame_interpolation_x_amount": 2, "frame_interpolation_slow_mo_enabled": False,
          "frame_interpolation_slow_mo_amount": 2, "frame_interpolation_keep_imgs": False, "frame_interpolation_use_upscaled": False,
          "frame_interpolation_on_interrupt": True}
UPSCALE = {"r_upscale_video": True, "r_upscale_factor": "x2", "r_upscale_model": "m", "r_upscale_keep_imgs": True}


@pytest.fixture(scope="session", autouse=True)
def start_server():
    yield


def make(tmp_path, monkeypatch, name="j", **kw):
    """Harness whose Delete images really deletes, so the tests see what survives."""
    (tmp_path / name).mkdir()
    h = Harness(tmp_path / name, monkeypatch, **kw)

    def delete(vid_path=None, imgs_folder_path=None, batch_id=None):
        for path in Path(imgs_folder_path).glob(f"{batch_id}_*.png"):
            path.unlink()

    h.mod.handle_imgs_deletion = delete
    return h


def frames(h):
    return len(list(h.outdir.glob(f"{TS}_00000000?.png")))


def data(h):
    return json.loads((h.outdir / f"{TS}_report.json").read_text(encoding="utf-8"))


def results(h):
    return {item["id"]: item["result"] for item in data(h).get("outputs", [])}


def stitch_with(h, body):
    def stitch(**kw):
        h.stitch_calls.append(kw)
        h.video_frames = 3
        return body(kw)

    h.mod.ffmpeg_stitch_video = stitch


def status(h, **kw):
    return sys.modules[PKG + ".partial_output"].StitchStatus(**kw)


# --------------------------------------------------------------------------- base video (mocked)

def test_success_is_clean_and_reports_base_video(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch)
    text = _text(h.run()[3])
    assert "Status: Completed\n" in text and "Base video: Created" in text and "Source PNG frames: Preserved" in text
    assert "Warning" not in text and "Output Duration: 0.30 s" in text and frames(h) == 3
    assert data(h) | {"timings": 0} == {"schema_version": 1, "status": "Completed", "frames": 3, "output_duration_seconds": 0.3,
                                        "async_png_writer": False, "conditioning_cache": {"status": "OFF", "hits": 0, "misses": 0, "bypasses": 0},
                                        "async_png_writer_state": {"status": "OFF"}, "conditioning_cache_state": {"status": "OFF"},
                                        "outputs": [{"id": "base_video", "label": "Base video", "result": "created"}],
                                        "source_frames": "preserved", "timings": 0}


def test_delete_images_runs_on_verified_complete_success(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, video_extra={"delete_imgs": True})
    text = _text(h.run()[3])
    assert "Status: Completed\n" in text and "Source PNG frames: Deleted" in text and frames(h) == 0
    assert data(h)["source_frames"] == "deleted" and "complete_job" in h.calls


def _raise(error):
    def body(kw):
        Path(kw["outmp4_path"]).write_bytes(b"half")
        raise error
    return body


@pytest.mark.parametrize("body", [
    _raise(FileNotFoundError("FFmpeg not found.")),
    _raise(RuntimeError("FFmpeg failed with return code 1")),
    lambda kw: None,                                        # success without a file
    lambda kw: Path(kw["outmp4_path"]).write_bytes(b""),    # empty file
], ids=["missing", "nonzero", "no-file", "empty"])
def test_base_video_failure_warns_preserves_old_video_and_frames(tmp_path, monkeypatch, body):
    h = make(tmp_path, monkeypatch, video_extra={"delete_imgs": True})
    (h.outdir / "v.mp4").write_bytes(b"old valid")
    stitch_with(h, body)
    out = h.run()
    text = _text(out[3])
    assert out[0] is not None and "Status: Completed · Warning" in text and "Base video: Not created" in text
    assert "Video stitching failed" in text and "Source PNG frames: Preserved" in text and "Output Duration" not in text
    assert "complete_job" in h.calls and "fail_job" not in h.calls
    assert (h.outdir / "v.mp4").read_bytes() == b"old valid" and frames(h) == 3 and not list(h.outdir.glob(".deforum_*"))
    assert results(h) == {"base_video": "failed"} and data(h)["status"] == "Completed" and "output_duration_seconds" not in data(h)


def test_invalid_video_is_not_reported_as_created(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch)
    (h.outdir / "v.mp4").write_bytes(b"old valid")
    real = importlib.util.spec_from_file_location("_po_real", HELPERS / "partial_output.py")
    po = importlib.util.module_from_spec(real)
    real.loader.exec_module(po)
    sys.modules[PKG + ".partial_output"].probe_video = po.probe_video  # the real probe on garbage bytes
    text = _text(h.run()[3])
    assert "Base video: Not created" in text and "no readable video stream" in text
    assert (h.outdir / "v.mp4").read_bytes() == b"old valid"


def test_noncontiguous_frames_are_reported_and_kept(tmp_path, monkeypatch):
    def hook(h, root):
        for n in (0, 1, 2, 5):  # a resumed or existing output identity with a gap
            (h.outdir / f"{TS}_{n:09d}.png").write_bytes(b"x")

    h = make(tmp_path, monkeypatch, render_hook=hook, video_extra={"delete_imgs": True})
    text = _text(h.run()[3])
    assert "Status: Completed · Warning" in text and "not contiguous" in text and "Output Duration: 0.30 s" in text and frames(h) == 4


@pytest.mark.parametrize("video_frames", [2, None], ids=["truncated", "metadata-unavailable"])
def test_unestablished_frame_coverage_keeps_frames(tmp_path, monkeypatch, video_frames):
    h = make(tmp_path, monkeypatch, video_extra={"delete_imgs": True})
    partial = sys.modules[PKG + ".partial_output"]
    info = partial.VideoInfo(frames=video_frames, fps=10.0)
    partial.probe_video = lambda path: info
    text = _text(h.run()[3])
    assert "Status: Completed · Warning" in text and frames(h) == 3 and "Source PNG frames: Preserved" in text
    assert ("Output Duration: 0.20 s" in text) is (video_frames == 2) and ("Output Duration" in text) is (video_frames == 2)


def test_skip_video_creation_is_intentional(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, make_gif=True, video_extra=dict(INTERP, skip_video_creation=True, delete_imgs=True, **UPSCALE))
    text = _text(h.run()[3])
    assert "Status: Completed\n" in text and "Warning" not in text and "Base video" not in text and "outputs" not in data(h)
    assert frames(h) == 3 and h.stitch_calls == [] and h.interp_calls == []


def test_wan_without_png_sequence_requests_no_base_video(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, mode="Wan Video")
    sys.modules[PKG + ".ui_elements"] = types.ModuleType(PKG + ".ui_elements")
    sys.modules[PKG + ".ui_elements"].generate_wan_video = lambda *a: "out"
    original = sys.modules[PKG + ".args"].process_args

    def process_args(args_dict, i):
        values = list(original(args_dict, i))
        values[1].animation_prompts = {}
        return tuple(values)

    h.mod.process_args = process_args
    text = _text(h.run()[3])
    assert "Status: Completed\n" in text and "Base video" not in text and h.stitch_calls == []


# --------------------------------------------------------------------------- audio / subtitles (mocked status)

@pytest.mark.parametrize("audio,subtitles", [("boom", None), (None, "boom"), ("boom", "boom")])
def test_mux_failures_keep_video_and_frames(tmp_path, monkeypatch, audio, subtitles):
    h = make(tmp_path, monkeypatch, video_extra={"delete_imgs": True})

    def body(kw):
        Path(kw["outmp4_path"]).write_bytes(b"silent video")
        return status(h, audio_requested=True, audio_error=audio, subtitles_requested=True, subtitles_error=subtitles)

    stitch_with(h, body)
    text = _text(h.run()[3])
    assert "Status: Completed · Warning" in text and "Base video: Created" in text and frames(h) == 3
    assert f"Audio: {'Failed' if audio else 'Embedded'}" in text and f"Subtitles: {'Failed' if subtitles else 'Embedded'}" in text
    assert ("Audio embedding failed" in text) is bool(audio) and ("Subtitle embedding failed" in text) is bool(subtitles)
    assert len(data(h)["warnings"]) == bool(audio) + bool(subtitles)
    assert (h.outdir / "v.mp4").read_bytes() == b"silent video"


def test_no_audio_entries_when_not_requested(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch)
    stitch_with(h, lambda kw: Path(kw["outmp4_path"]).write_bytes(b"v") and status(h))
    text = _text(h.run()[3])
    assert "Audio" not in text and "Subtitles" not in text and "Warning" not in text


# --------------------------------------------------------------------------- interpolation / GIF / upscale (mocked)

def interpolation(h, stage=None, error=None, returns=None):
    def interpolate(**kw):
        h.interp_calls.append(kw)
        kw["status"].update({k: v for k, v in (("stage", stage), ("error", error)) if v is not None})
        return returns

    h.mod.process_video_interpolation = interpolate


@pytest.mark.parametrize("stage,expected", [
    ("preparation", "preparation (input frames / model loading) failed"),
    ("computation", "interpolation computation failed"),
    ("stitching", "Interpolated video could not be created"),
])
def test_interpolation_returning_none_is_a_staged_warning(tmp_path, monkeypatch, stage, expected):
    h = make(tmp_path, monkeypatch, video_extra=dict(INTERP, delete_imgs=True))
    interpolation(h, stage=stage, error=RuntimeError("<b>engine said no</b>"))
    page = h.run()[3]
    text = _text(page)
    assert "Status: Completed · Warning" in text and "Base video: Created" in text and "RIFE x2: Failed" in text
    assert expected in text and "engine said no" in text and "<b>engine" not in page and "&lt;b&gt;engine" in page
    assert frames(h) == 3 and "complete_job" in h.calls and results(h)["interpolation"] == "failed"
    assert (h.outdir / "v.mp4").is_file()


def test_missing_interpolated_file_is_not_reported_as_created(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, video_extra=INTERP)
    interpolation(h, returns=str(h.outdir / "never_written.mp4"))
    assert "RIFE x2: Failed" in _text(h.run()[3])


def test_successful_interpolation(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, video_extra=dict(INTERP, delete_imgs=True))
    text = _text(h.run()[3])
    assert "RIFE x2: Created" in text and "Status: Completed\n" in text and frames(h) == 0


def test_cancellation_is_distinct_from_failure(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, video_extra=dict(INTERP, delete_imgs=True))

    def interpolate(**kw):
        assert h.mod.job_registry.request_cancel_interpolation("job")
        kw["cancel"].raise_if_cancelled()

    h.mod.process_video_interpolation = interpolate
    page = h.run()[3]
    text = _text(page)
    assert "Status: Completed · Interpolation cancelled" in text and "RIFE x2: Cancelled" in text and "Warning" not in text
    assert "neo-report-alert" not in page and frames(h) == 3 and results(h)["interpolation"] == "cancelled"


def test_multiple_failures_stay_visible_together(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, make_gif=True, video_extra=dict(INTERP, delete_imgs=True, delete_input_frames=True, **UPSCALE))
    (h.outdir / "inputframes").mkdir()

    def fail(message):
        def call(**kw):
            raise RuntimeError(message)
        return call

    h.mod.make_gifski_gif = fail("gifski broke")
    h.mod.make_upscale_v2 = fail("ncnn broke")
    interpolation(h, stage="computation", error=RuntimeError("model broke"))
    page = h.run()[3]
    text, report = _text(page), data(h)
    for line in ("GIF: Failed", "Upscale x2: Failed", "RIFE x2: Failed", "Base video: Created", "Input frames: Preserved"):
        assert line in text
    assert len(report["warnings"]) == 3 and all(f"Warning: {w}" in text for w in report["warnings"])
    assert all(w in page for w in report["warnings"]) and "neo-report-alert" in page and frames(h) == 3
    assert (h.outdir / "inputframes").is_dir() and "complete_job" in h.calls


def test_failed_upscale_is_not_silently_replaced_by_original_frames(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, video_extra=dict(INTERP, **UPSCALE, frame_interpolation_use_upscaled=True))

    def upscale(**kw):
        raise RuntimeError("ncnn broke")

    h.mod.make_upscale_v2 = upscale
    text = _text(h.run()[3])
    assert h.interp_calls == [] and "RIFE x2: Skipped" in text and "upscaled frames are unavailable" in text


def test_frames_in_ram_reports_skipped_operations(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, store_ram=True, make_gif=True, video_extra=dict(INTERP, delete_imgs=True))
    text = _text(h.run()[3])
    assert "GIF: Skipped (Store frames in RAM)" in text and "RIFE x2: Skipped (Store frames in RAM)" in text and frames(h) == 3


# --------------------------------------------------------------------------- generation outcome stays separate

def test_interrupted_with_partial_video_failure_and_warning(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, interrupted=True, ffmpeg=RuntimeError("no ffmpeg"), video_extra=INTERP)
    text = _text(h.run()[3])
    assert "Status: Interrupted · Warning" in text and "Partial video: Not created" in text and "RIFE x2: Skipped" in text
    assert data(h)["status"] == "Interrupted" and "complete_job" not in h.calls and "fail_job" not in h.calls


def test_interrupted_with_partial_video_stays_plain(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, interrupted=True)
    text = _text(h.run()[3])
    assert "Status: Interrupted\n" in text and "Partial video: Created" in text


@pytest.mark.parametrize("salvage_ok", [True, False])
def test_failed_generation_keeps_failed_status_and_lists_salvage(tmp_path, monkeypatch, salvage_ok):
    h = make(tmp_path, monkeypatch, render_error=ValueError("render broke"), video_extra={"delete_imgs": True},
             ffmpeg=None if salvage_ok else RuntimeError("ffmpeg also broke"))
    out = h.run()
    text = _text(out[3])
    assert out[0] is None and "Status: Failed\n" in text and "render broke" in text and frames(h) == 1
    assert f"Partial video: {'Created' if salvage_ok else 'Not created'}" in text and "Source PNG frames: Preserved" in text
    assert "ffmpeg also broke" not in text and "fail_job" in h.calls and data(h)["status"] == "Failed"


def test_required_persistence_failure_after_video_stays_failed_and_deletes_nothing(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, post_error=OSError("settings disk full"), video_extra={"delete_imgs": True})
    text = _text(h.run()[3])
    assert "Status: Failed" in text and "settings disk full" in text and frames(h) == 3 and "Base video: Created" in text
    assert "complete_job" not in h.calls


def test_warnings_are_bounded_escaped_and_path_free():
    spec = importlib.util.spec_from_file_location("_pr", HELPERS / "postprocess_results.py")
    pr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pr)
    outputs = pr.PostResults()
    for n in range(30):
        outputs.add(f"x{n}", "<x>", pr.FAILED, warning=f"<script> {n}", detail="C:\\Users\\secret\\file " + "z" * 5000)
    report = gr_mod.GenerationReport("Completed", outputs=outputs)
    page = report.to_html()
    assert "<script>" not in page and "secret" not in report.to_text() and len(report.warnings) == gr_mod.MAX_WARNINGS
    assert len(report.to_text()) < 10000
    tail = gr_mod.bounded_detail("banner " * 200 + "Invalid data found when processing input")
    assert tail.startswith("banner") and tail.endswith("Invalid data found when processing input") and len(tail) <= 400


# --------------------------------------------------------------------------- real engine code, stubbed models

def video_name(engine):
    return f"{ENGINE_TS}_{engine.split()[0]}_x3.mp4"


def run_engine(e, engine, status):
    return e.fi.process_video_interpolation(
        frame_interpolation_engine=engine, frame_interpolation_x_amount=3, frame_interpolation_slow_mo_enabled=False,
        frame_interpolation_slow_mo_amount=2, orig_vid_fps=10, deforum_models_path=str(e.models), real_audio_track=None,
        raw_output_imgs_path=str(e.outdir), img_batch_id=ENGINE_TS, ffmpeg_location="ff", ffmpeg_crf=1, ffmpeg_preset="p",
        keep_interp_imgs=False, orig_vid_name=None, resolution=None, srt_path=None, cancel=Cancel(), status=status)


@pytest.mark.parametrize("engine", ENGINES)
def test_engine_computation_failure_is_staged_and_preserves_results(tmp_path, monkeypatch, engine):
    e, state = Engines(tmp_path, monkeypatch), {}
    old = e.outdir / video_name(engine)
    old.write_bytes(b"old valid video")
    (e.outdir / f"{ENGINE_TS}.mp4").write_bytes(b"base")

    def boom(n):
        raise RuntimeError("CUDA out of memory")

    e.on_unit = boom
    with pytest.raises(RuntimeError, match="out of memory"):
        run_engine(e, engine, state)
    assert state["stage"] == "computation" and e.stitches == []
    assert old.read_bytes() == b"old valid video" and e.pngs() == e.originals and (e.outdir / f"{ENGINE_TS}.mp4").read_bytes() == b"base"


@pytest.mark.parametrize("engine", ENGINES)
def test_engine_stitch_failure_reaches_the_caller(tmp_path, monkeypatch, engine):
    e, state = Engines(tmp_path, monkeypatch), {}
    e.stitch_error = RuntimeError("ffmpeg died")
    assert run_engine(e, engine, state) is None
    assert state["stage"] == "stitching" and "ffmpeg died" in str(state["error"])
    assert any(name.startswith("interpolated_frames_") for name in e.folders()) and e.pngs() == e.originals


@pytest.mark.parametrize("engine", ENGINES)
def test_engine_frame_write_failure_stops_before_stitching(tmp_path, monkeypatch, engine):
    e, state = Engines(tmp_path, monkeypatch), {}
    import cv2
    imwrite = cv2.imwrite
    calls = []

    def failing(name, *a):
        if "interpolated_frames" in str(name):
            calls.append(name)
            if len(calls) > 2:
                return False
        return imwrite(name, *a)

    monkeypatch.setattr(cv2, "imwrite", failing)
    with pytest.raises(Exception, match="Could not write interpolated frame"):
        run_engine(e, engine, state)
    assert e.stitches == [] and e.pngs() == e.originals
    written = [p for folder in e.folders() for p in (e.outdir / folder).glob("*.png")]
    assert len(written) == 2  # useful files already written are preserved


@pytest.mark.parametrize("engine", ENGINES)
def test_input_preparation_write_failure(tmp_path, monkeypatch, engine):
    e, state = Engines(tmp_path, monkeypatch), {}
    import cv2
    monkeypatch.setattr(cv2, "imwrite", lambda name, *a: False)
    with pytest.raises(OSError, match="interpolation input frame"):
        run_engine(e, engine, state)
    assert state["stage"] == "preparation" and e.units == 0 and e.stitches == [] and e.pngs() == e.originals


# --------------------------------------------------------------------------- real FFmpeg

def _ffmpeg():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


needs_ffmpeg = pytest.mark.skipif(_ffmpeg() is None, reason="FFmpeg is not available")


@pytest.fixture
def real(tmp_path, monkeypatch):
    """The real video_audio_utilities / partial_output modules (only Forge's modules.shared is stubbed)."""
    monkeypatch.setattr(sys, "modules", dict(sys.modules))
    srt = {"on": False}

    class Data(dict):
        def get(self, key, default=None):
            return srt["on"] if key in ("deforum_save_gen_info_as_srt", "deforum_embed_srt") else default

    for name, attrs in (("modules", {}), ("modules.shared", {"opts": SimpleNamespace(data=Data()), "state": SimpleNamespace(interrupted=False)}),
                        ("realdeforum", {"__path__": [str(HELPERS)]}), ("realdeforum.rendering", {"__path__": []}),
                        ("realdeforum.rendering.util", {"log_utils": SimpleNamespace(debug=print)})):
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        sys.modules[name] = module
    import realdeforum.partial_output as po
    import realdeforum.video_audio_utilities as vau

    out = tmp_path / "выход"  # non-ASCII output paths are common
    out.mkdir()
    for n in range(20):
        Image.new("RGB", (64, 64), (n * 12, 30, 30)).save(out / f"{TS}_{n:09d}.png")

    def publish(add_soundtrack="None", audio_path=None, srt_path=None, imgs=None, ffmpeg=None):
        srt["on"] = srt_path is not None
        return po.publish_video(vau.ffmpeg_stitch_video, str(out / f"{TS}.mp4"), ffmpeg_location=ffmpeg or _ffmpeg(), fps=10,
                                stitch_from_frame=0, stitch_to_frame=20, imgs_path=imgs or str(out / f"{TS}_%09d.png"),
                                add_soundtrack=add_soundtrack, audio_path=audio_path, crf=23, preset="ultrafast", srt_path=srt_path)

    def audio(seconds):
        path = tmp_path / f"a{seconds}.wav"
        with wave.open(str(path), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(8000)
            stream.writeframes(b"\0\0" * int(8000 * seconds))
        return str(path)

    subtitles = tmp_path / "s.srt"
    subtitles.write_text("1\n00:00:00,000 --> 00:00:01,000\nframe\n", encoding="utf-8")
    return SimpleNamespace(po=po, vau=vau, out=out, publish=publish, audio=audio, srt=str(subtitles), video=out / f"{TS}.mp4")


def leftovers(out):
    return [p.name for p in out.iterdir() if p.name.startswith(".") or p.name.endswith(".temp.mp4")]


@needs_ffmpeg
def test_real_stitch_and_metadata(real):
    published = real.publish()
    assert published.info.frames == 20 and published.info.duration == pytest.approx(2.0)
    assert not published.stitch.audio_requested and not published.stitch.subtitles_requested and leftovers(real.out) == []


@needs_ffmpeg
@pytest.mark.parametrize("kwargs", [{"imgs": "missing_%09d.png"}, {"ffmpeg": "definitely-not-ffmpeg"}], ids=["nonzero", "missing"])
def test_real_failed_publication_preserves_existing_video(real, kwargs):
    real.publish()
    before = real.video.read_bytes()
    with pytest.raises(Exception):
        real.publish(**kwargs)
    assert real.video.read_bytes() == before and leftovers(real.out) == []


@needs_ffmpeg
def test_real_audio_and_subtitles(real):
    published = real.publish(add_soundtrack="File", audio_path=real.audio(3), srt_path=real.srt)
    assert published.stitch.audio_error is None and published.stitch.subtitles_error is None
    assert published.info.frames == 20 and leftovers(real.out) == []


@needs_ffmpeg
def test_real_audio_failure_keeps_silent_video(real, tmp_path):
    broken = tmp_path / "broken.wav"
    broken.write_bytes(b"not audio")
    published = real.publish(add_soundtrack="File", audio_path=str(broken))
    assert published.stitch.audio_error and published.info.frames == 20 and real.video.is_file() and leftovers(real.out) == []


@needs_ffmpeg
def test_real_subtitle_failure_keeps_embedded_audio(real, tmp_path):
    published = real.publish(add_soundtrack="File", audio_path=real.audio(3), srt_path=str(tmp_path / "missing.srt"))
    assert published.stitch.audio_error is None and published.stitch.subtitles_error and leftovers(real.out) == []
    assert real.vau.media_file_has_audio(str(real.video), _ffmpeg())


@needs_ffmpeg
def test_real_short_audio_shortens_the_reported_video(real):
    published = real.publish(add_soundtrack="File", audio_path=real.audio(0.5))  # existing -shortest policy
    assert published.stitch.audio_error is None and published.info.frames < 20 and published.info.duration < 1.5


def test_gif_failure_raises_and_keeps_earlier_gif(real, monkeypatch):
    monkeypatch.setattr(real.vau, "check_and_download_gifski", lambda *a: None)
    old = real.out / f"{TS}.gif"
    old.write_bytes(b"old gif")
    with pytest.raises(RuntimeError, match="GIF stitching failed"):
        real.vau.make_gifski_gif(str(real.out), TS, 10, str(real.out / "no_models"), "Windows")
    assert old.read_bytes() == b"old gif" and leftovers(real.out) == []
    monkeypatch.setattr(real.vau.subprocess, "run", lambda *a, **k: None)  # "success" without any output
    with pytest.raises(RuntimeError, match="produced no GIF"):
        real.vau.make_gifski_gif(str(real.out), TS, 10, str(real.out / "no_models"), "Windows")
    assert old.read_bytes() == b"old gif"


@needs_ffmpeg
def test_real_upscale_publication(real, monkeypatch, tmp_path):
    """make_upscale_v2 with the ncnn executable replaced by a frame copy; stitching and publication are real."""
    stub = types.ModuleType("realdeforum.frame_interpolation")
    stub.clean_folder_name = str
    sys.modules["realdeforum.frame_interpolation"] = stub
    import realdeforum.upscaling as up
    monkeypatch.setattr(up, "check_and_download_realesrgan_ncnn", lambda *a: None)

    def ncnn(cmd, **kw):
        source, target = Path(cmd[cmd.index("-i") + 1]), Path(cmd[cmd.index("-o") + 1])
        for frame in source.glob("*.png"):
            shutil.copy(frame, target / frame.name)

    monkeypatch.setattr(up.subprocess, "run", ncnn)

    def upscale(ffmpeg):
        return up.make_upscale_v2(upscale_factor="x2", upscale_model="m", keep_imgs=False, imgs_raw_path=str(real.out), imgs_batch_id=TS,
                                  deforum_models_path=str(tmp_path), current_user_os="Windows", ffmpeg_location=ffmpeg, ffmpeg_crf=23,
                                  ffmpeg_preset="ultrafast", fps=10, stitch_from_frame=0, stitch_to_frame=20, audio_path=None,
                                  add_soundtrack="None")

    result = upscale(_ffmpeg())
    assert result.info.frames == 20 and not Path(result.frames_dir).exists()  # keep_imgs=False: own frames and folder removed
    video = real.out / f"{TS}_Upscaled_x2.mp4"
    before = video.read_bytes()
    with pytest.raises(Exception):
        upscale("definitely-not-ffmpeg")
    assert video.read_bytes() == before and leftovers(real.out) == []
    assert not (real.out / f"{TS}_upscaled" / "temp_raw_imgs_to_upscale").exists()
    assert len(list((real.out / f"{TS}_upscaled").glob("*.png"))) == 20  # a failed publication keeps the upscaled frames
    assert len(list(real.out.glob(f"{TS}_0*.png"))) == 20


@needs_ffmpeg
@pytest.mark.parametrize("audio_seconds,clean", [(3, True), (0.2, False)], ids=["full-audio", "short-audio"])
def test_real_run_deforum_delete_images(real, tmp_path, monkeypatch, audio_seconds, clean):
    """run_deforum with the real stitch, mux, verification and deletion code (Forge itself stays stubbed)."""
    audio = real.audio(audio_seconds)

    def render(h, root):
        for n in range(20):
            Image.new("RGB", (64, 64), (n * 12, 30, 30)).save(h.outdir / f"{TS}_{n:09d}.png")

    (tmp_path / "run").mkdir()
    h = Harness(tmp_path / "run", monkeypatch, render_hook=render, video_extra={"delete_imgs": True, "add_soundtrack": "File"})
    original = h.mod.process_args

    def process_args(args_dict, i):
        values = list(original(args_dict, i))
        values[3].max_frames = 20
        return tuple(values)

    video = h.outdir / f"{TS}.mp4"
    h.mod.process_args = process_args
    h.mod.ffmpeg_stitch_video = real.vau.ffmpeg_stitch_video
    h.mod.handle_imgs_deletion = real.vau.handle_imgs_deletion
    h.mod.get_ffmpeg_params = lambda: (_ffmpeg(), 23, "ultrafast")
    h.mod.get_ffmpeg_paths = lambda *a: (str(h.outdir / f"{TS}_%09d.png"), str(video), audio, None)
    h.mod.probe_video = sys.modules[PKG + ".partial_output"].probe_video = real.po.probe_video
    text = _text(h.run()[3])
    left = len(list(h.outdir.glob(f"{TS}_0*.png")))
    assert video.is_file() and "Audio: Embedded" in text
    if clean:
        assert "Status: Completed\n" in text and "Output Duration: 2.00 s" in text and left == 0
    else:
        assert "Status: Completed · Warning" in text and "of 20 saved frames" in text and left == 20


# --------------------------------------------------------------------------- 002: upscale -> interpolation dependency (mocked)

def write_frames(folder, numbers=range(3)):
    folder.mkdir(exist_ok=True)
    for n in numbers:
        (folder / f"{TS}_{n:09d}.png").write_bytes(b"x")


def upscaling(h, numbers=range(3)):
    """make_upscale_v2 stand-in: its own frame folder, as claim_dir would give a second attempt."""
    owned = h.outdir / f"{TS}_upscaled_1"

    def upscale(**kw):
        assert kw["keep_imgs"] is True  # retention is decided by run_deforum, after dependent processing
        write_frames(owned, numbers)
        info = sys.modules[PKG + ".partial_output"].VideoInfo(frames=len(numbers), fps=10.0)
        return SimpleNamespace(info=info, stitch=None, frames_dir=str(owned))

    h.mod.make_upscale_v2 = upscale
    return owned


def consuming_interpolation(h, fail=None, cancel=False):
    seen = []

    def interpolate(**kw):
        source = Path(kw["raw_output_imgs_path"])
        seen.append((source, len(list(source.glob(f"{TS}_00000000?.png")))))
        if cancel:
            assert h.mod.job_registry.request_cancel_interpolation("job")
            kw["cancel"].raise_if_cancelled()
        if fail:
            raise fail
        path = source / "interp.mp4"
        path.write_bytes(b"mp4")
        kw["status"].update(expected=5, frames=5)
        return str(path)

    h.mod.process_video_interpolation = interpolate
    return seen


def dependent(tmp_path, monkeypatch, keep, **upscale_kw):
    extra = dict(INTERP, **UPSCALE, frame_interpolation_use_upscaled=True)
    extra["r_upscale_keep_imgs"] = keep
    h = make(tmp_path, monkeypatch, video_extra=extra)
    write_frames(h.outdir / f"{TS}_upscaled", range(7))  # stale frames of an earlier attempt
    return h, upscaling(h, **upscale_kw)


@pytest.mark.parametrize("keep", [True, False])
def test_interpolation_consumes_this_attempts_upscaled_frames(tmp_path, monkeypatch, keep):
    h, owned = dependent(tmp_path, monkeypatch, keep)
    seen = consuming_interpolation(h)
    text = _text(h.run()[3])
    assert seen == [(owned, 3)] and "RIFE x2: Created" in text and "Status: Completed\n" in text
    assert owned.exists() is keep and (h.outdir / "interp_upscaled.mp4").is_file() and frames(h) == 3
    assert len(list((h.outdir / f"{TS}_upscaled").glob("*.png"))) == 7


@pytest.mark.parametrize("cancel", [False, True], ids=["failed", "cancelled"])
def test_unfinished_dependent_interpolation_keeps_upscaled_frames(tmp_path, monkeypatch, cancel):
    h, owned = dependent(tmp_path, monkeypatch, keep=False)
    consuming_interpolation(h, fail=None if cancel else RuntimeError("model broke"), cancel=cancel)
    text = _text(h.run()[3])
    assert f"RIFE x2: {'Cancelled' if cancel else 'Failed'}" in text and len(list(owned.glob("*.png"))) == 3 and frames(h) == 3


def test_missing_upscaled_frames_skip_the_dependent_interpolation(tmp_path, monkeypatch):
    h, owned = dependent(tmp_path, monkeypatch, keep=False, numbers=range(2))
    seen = consuming_interpolation(h)
    text = _text(h.run()[3])
    assert seen == [] and "RIFE x2: Skipped" in text and "not every frame was upscaled" in text
    assert "Status: Completed · Warning" in text and len(list(owned.glob("*.png"))) == 2 and results(h)["interpolation"] == "skipped"


def test_stale_use_upscaled_checkbox_without_upscaling_uses_the_original_frames(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, video_extra=dict(INTERP, frame_interpolation_use_upscaled=True))
    write_frames(h.outdir / f"{TS}_upscaled", range(7))
    seen = consuming_interpolation(h)
    text = _text(h.run()[3])
    assert seen == [(h.outdir, 3)] and "Status: Completed\n" in text and "Skipped" not in text


@pytest.mark.parametrize("keep", [True, False])
def test_upscale_without_dependency_applies_the_retention_setting(tmp_path, monkeypatch, keep):
    h = make(tmp_path, monkeypatch, video_extra=dict(UPSCALE, r_upscale_keep_imgs=keep))
    owned = upscaling(h)
    assert "Status: Completed\n" in _text(h.run()[3]) and owned.exists() is keep


# --------------------------------------------------------------------------- 002: interpolated video coverage (mocked report)

@pytest.mark.parametrize("video_frames,audio,expected", [
    (None, False, "could not be verified"),
    (4, False, "contains 4 of 5 interpolated frames. "),
    (4, True, "because adding the audio ended it early"),
], ids=["unknown", "short", "short-audio"])
def test_unresolved_interpolation_coverage_warns_and_blocks_deletion(tmp_path, monkeypatch, video_frames, audio, expected):
    h = make(tmp_path, monkeypatch, video_extra=dict(INTERP, delete_imgs=True))

    def interpolate(**kw):
        stitch = status(h, audio_requested=audio, encoded_frames=5 if audio else None)
        kw["status"].update(expected=5, frames=video_frames, stitch=stitch)
        (h.outdir / "interp.mp4").write_bytes(b"mp4")
        return str(h.outdir / "interp.mp4")

    h.mod.process_video_interpolation = interpolate
    page = h.run()[3]
    text = _text(page)
    assert "Status: Completed · Warning" in text and expected in text and frames(h) == 3 and "Source PNG frames: Preserved" in text
    assert any(expected in warning and warning in page for warning in data(h)["warnings"])


def test_coverage_error_is_reported_as_an_incomplete_sequence(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, video_extra=dict(INTERP, delete_imgs=True))
    po = sys.modules[PKG + ".partial_output"]
    interpolation(h, stage="stitching", error=po.FrameCoverageError("the interpolated frame sequence is incomplete (1 of 5 frames missing)."))
    text = _text(h.run()[3])
    assert "RIFE x2: Failed" in text and "1 of 5 frames missing" in text and frames(h) == 3


def test_unconfirmed_deletion_is_not_reported_as_deleted(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch, video_extra={"delete_imgs": True})
    h.mod.count_frames_on_disk = lambda *a: None  # the folder can no longer be listed
    text = _text(h.run()[3])
    assert "Source PNG frames" not in text and "could not be confirmed" in text and "source_frames" not in data(h)


def test_salvage_reports_a_known_coverage_discrepancy(tmp_path, monkeypatch):
    def render(h, root):
        write_frames(h.outdir)
        raise ValueError("render broke")

    h = make(tmp_path, monkeypatch, render_hook=render)

    def stitch(**kw):
        h.video_frames = 2
        Path(kw["outmp4_path"]).write_bytes(b"v")

    h.mod.ffmpeg_stitch_video = stitch
    text = _text(h.run()[3])
    assert "Status: Failed" in text and "Partial video: Created" in text and "2 of 3 saved frames" in text


# --------------------------------------------------------------------------- 002: Show video belongs to the current result

def preview_after(tmp_path, monkeypatch, **kw):
    h = make(tmp_path, monkeypatch, **kw)
    h.mod.last_vid_data = "PREVIOUS"
    h.run()
    return h.mod.last_vid_data


def test_successful_generation_publishes_its_own_preview(tmp_path, monkeypatch):
    assert preview_after(tmp_path, monkeypatch).startswith("<video")


def test_salvaged_partial_video_is_playable(tmp_path, monkeypatch):
    assert preview_after(tmp_path, monkeypatch, render_error=ValueError("x")).startswith("<video")
    assert preview_after(tmp_path, monkeypatch, name="i", interrupted=True).startswith("<video")


@pytest.mark.parametrize("kwargs", [
    {"video_extra": {"skip_video_creation": True}},
    {"ffmpeg": RuntimeError("no ffmpeg")},
    {"ffmpeg": RuntimeError("no ffmpeg"), "interrupted": True},
    {"ffmpeg": RuntimeError("no ffmpeg"), "render_error": ValueError("render broke")},
], ids=["skip-video", "stitch-failed", "interrupted", "render-failed"])
def test_no_video_never_shows_the_previous_one(tmp_path, monkeypatch, kwargs):
    preview = preview_after(tmp_path, monkeypatch, **kwargs)
    assert "No video was created for this generation." in preview and "PREVIOUS" not in preview


def test_preview_preparation_failure_is_not_the_previous_video(tmp_path, monkeypatch):
    h = make(tmp_path, monkeypatch)
    h.mod.last_vid_data = "PREVIOUS"

    def broken(data):
        raise MemoryError("too big")

    h.mod.b64encode = broken
    assert "Status: Completed\n" in _text(h.run()[3]) and h.mod.last_vid_data == h.mod.PREVIEW_FAILED


@pytest.mark.parametrize("loaded", [False, RuntimeError("bad prompts")], ids=["bad-json", "bad-arguments"])
def test_rejected_submission_keeps_the_previous_preview(tmp_path, monkeypatch, loaded):
    h = make(tmp_path, monkeypatch)
    original = h.mod.process_args

    def process_args(args_dict, i):
        if isinstance(loaded, Exception):
            raise loaded
        return (loaded,) + original(args_dict, i)[1:]

    h.mod.process_args = process_args
    h.mod.last_vid_data = "PREVIOUS"
    args_module = sys.modules[PKG + ".args"]
    args_module.get_component_names = h.mod.get_component_names = lambda: ["custom_settings_file", "override_settings_with_file"]
    h.mod.run_deforum("job", None, [SimpleNamespace(name="settings.txt")], True)
    assert h.mod.last_vid_data == "PREVIOUS"


# --------------------------------------------------------------------------- 002: coverage in the real engine code, stubbed models

@pytest.mark.parametrize("engine", ENGINES)
def test_engine_sequence_gap_is_not_published(tmp_path, monkeypatch, engine):
    e, state = Engines(tmp_path, monkeypatch), {}
    import cv2
    imwrite, written = cv2.imwrite, []

    def lossy(name, *a):
        if "interpolated_frames" in str(name):
            written.append(name)
            if Path(str(name)).stem.endswith("000000002"):
                return True  # "written", but no file appears
        return imwrite(name, *a)

    monkeypatch.setattr(cv2, "imwrite", lossy)
    old = e.outdir / video_name(engine)
    old.write_bytes(b"old valid video")
    assert run_engine(e, engine, state) is None
    assert type(state["error"]).__name__ == "FrameCoverageError" and "1 of" in str(state["error"]) and e.stitches == []
    assert old.read_bytes() == b"old valid video" and any(n.startswith("interpolated_frames_") for n in e.folders())


@pytest.mark.parametrize("engine", ENGINES)
def test_engine_truncated_video_never_replaces_a_valid_one(tmp_path, monkeypatch, engine):
    e, state = Engines(tmp_path, monkeypatch), {}
    po = sys.modules["deforum_helpers.partial_output"]
    po.probe_video = lambda path: po.VideoInfo(frames=e.encoded - 1)
    old = e.outdir / video_name(engine)
    old.write_bytes(b"old valid video")
    assert run_engine(e, engine, state) is None
    assert f"of {e.encoded} interpolated frames" in str(state["error"]) and old.read_bytes() == b"old valid video"
    assert any(n.startswith("interpolated_frames_") for n in e.folders()) and not list(e.outdir.glob(".*"))


@pytest.mark.parametrize("engine", ENGINES)
def test_engine_unknown_frame_count_keeps_the_frames(tmp_path, monkeypatch, engine):
    e, state = Engines(tmp_path, monkeypatch), {}
    po = sys.modules["deforum_helpers.partial_output"]
    po.probe_video = lambda path: po.VideoInfo()
    assert run_engine(e, engine, state) and state["frames"] is None and state["expected"] == e.encoded
    assert any(n.startswith("interpolated_frames_") for n in e.folders())


@pytest.mark.parametrize("engine", ENGINES)
def test_engine_verified_video_discards_frames_as_before(tmp_path, monkeypatch, engine):
    e, state = Engines(tmp_path, monkeypatch), {}
    assert run_engine(e, engine, state) and state["frames"] == state["expected"] > 0 and e.folders() == []


# --------------------------------------------------------------------------- 002: real FFmpeg

@needs_ffmpeg
@pytest.mark.parametrize("fps", [10, 23.976, 37.5, 60, 240])
def test_real_frame_count_matches_at_various_rates(real, fps):
    """A false mismatch would block a good video, so the metadata must be exact for the rates interpolation produces."""
    published = real.po.publish_video(real.vau.ffmpeg_stitch_video, str(real.video), expected_frames=20, ffmpeg_location=_ffmpeg(), fps=fps,
                                      stitch_from_frame=0, stitch_to_frame=999999999, imgs_path=str(real.out / f"{TS}_%09d.png"),
                                      add_soundtrack="None", audio_path=None, crf=23, preset="ultrafast", srt_path=None)
    assert published.info.frames == 20


def publish_expecting(real, expected, **kw):
    return real.po.publish_video(real.vau.ffmpeg_stitch_video, str(real.video), expected_frames=expected, ffmpeg_location=_ffmpeg(), fps=10,
                                 stitch_from_frame=0, stitch_to_frame=999999999, imgs_path=str(real.out / f"{TS}_%09d.png"),
                                 add_soundtrack=kw.get("add_soundtrack", "None"), audio_path=kw.get("audio_path"), crf=23,
                                 preset="ultrafast", srt_path=None)


@needs_ffmpeg
def test_real_stitch_stopping_at_a_gap_keeps_the_existing_video(real):
    publish_expecting(real, 20)
    before = real.video.read_bytes()
    (real.out / f"{TS}_{10:09d}.png").unlink()  # FFmpeg ends the input here and still exits successfully
    with pytest.raises(real.po.FrameCoverageError, match="10 of 19"):
        publish_expecting(real, 19)
    with pytest.raises(real.po.FrameCoverageError, match="incomplete"):
        real.po.require_frame_sequence(str(real.out), f"{TS}_")
    assert real.video.read_bytes() == before and leftovers(real.out) == []


@needs_ffmpeg
def test_real_short_audio_is_not_mistaken_for_missing_frames(real):
    published = publish_expecting(real, 20, add_soundtrack="File", audio_path=real.audio(0.5))
    assert published.stitch.encoded_frames == 20 and published.info.frames < 20  # published under the unchanged -shortest policy


@pytest.fixture
def upscaler(real, monkeypatch, tmp_path):
    """The real make_upscale_v2 with the ncnn executable replaced by a frame copy."""
    stub = types.ModuleType("realdeforum.frame_interpolation")
    stub.clean_folder_name = str
    sys.modules["realdeforum.frame_interpolation"] = stub
    import realdeforum.upscaling as up
    monkeypatch.setattr(up, "check_and_download_realesrgan_ncnn", lambda *a: None)
    behaviour = SimpleNamespace(fail_after=None)

    def ncnn(cmd, **kw):
        source, target = Path(cmd[cmd.index("-i") + 1]), Path(cmd[cmd.index("-o") + 1])
        for n, frame in enumerate(sorted(source.glob("*.png"))):
            if n == behaviour.fail_after:
                raise RuntimeError("ncnn crashed")
            shutil.copy(frame, target / frame.name)

    monkeypatch.setattr(up.subprocess, "run", ncnn)

    def upscale(keep_imgs=True):
        return up.make_upscale_v2(upscale_factor="x2", upscale_model="m", keep_imgs=keep_imgs, imgs_raw_path=str(real.out), imgs_batch_id=TS,
                                  deforum_models_path=str(tmp_path), current_user_os="Windows", ffmpeg_location=_ffmpeg(), ffmpeg_crf=23,
                                  ffmpeg_preset="ultrafast", fps=10, stitch_from_frame=0, stitch_to_frame=20, audio_path=None,
                                  add_soundtrack="None")

    return SimpleNamespace(run=upscale, ncnn=behaviour, out=real.out)


def snapshot(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir()}


@needs_ffmpeg
@pytest.mark.parametrize("keep", [True, False])
def test_real_upscale_never_touches_an_earlier_directory(upscaler, keep):
    earlier = upscaler.out / f"{TS}_upscaled"
    write_frames(earlier, (0, 30))
    (earlier / "notes.txt").write_bytes(b"keep me")
    before = snapshot(earlier)
    first, second = upscaler.run(keep_imgs=keep), upscaler.run(keep_imgs=keep)  # the same output identity twice
    assert snapshot(earlier) == before and first.info.frames == second.info.frames == 20
    assert [Path(r.frames_dir).name for r in (first, second)] == ([f"{TS}_upscaled_1", f"{TS}_upscaled_2"] if keep else [f"{TS}_upscaled_1"] * 2)
    assert all(Path(r.frames_dir).exists() is keep for r in (first, second))


@needs_ffmpeg
@pytest.mark.parametrize("done", [0, 7])
def test_real_failed_upscale_computation_keeps_only_useful_frames(upscaler, done):
    earlier = upscaler.out / f"{TS}_upscaled"
    write_frames(earlier, (0,))
    upscaler.ncnn.fail_after = done
    with pytest.raises(RuntimeError, match="ncnn crashed"):
        upscaler.run(keep_imgs=False)
    owned = upscaler.out / f"{TS}_upscaled_1"
    assert len(list(earlier.iterdir())) == 1 and not (upscaler.out / f"{TS}_Upscaled_x2.mp4").exists()
    assert (len(list(owned.iterdir())) == done) if done else not owned.exists()
