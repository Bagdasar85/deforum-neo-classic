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

"""Output folder ownership / failed-job cleanup. Temporary directories only; no Forge installation is required."""

import ast
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HELPERS = Path(__file__).resolve().parents[1] / "scripts" / "deforum_helpers"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, HELPERS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ol = _load("output_lifecycle")
gr = _load("generation_report")
TS = "20260101000000"


@pytest.fixture(scope="session", autouse=True)
def start_server():
    """Override the server-waiting fixture of conftest.py: these tests need no running Forge."""
    return None


def claim(tmp_path, name="batch", **kw):
    return ol.claim_output_dir(str(tmp_path / name), output_root=str(tmp_path), **kw)


def write(path, data="x"):
    Path(path).write_text(data, encoding="utf-8")


def test_new_empty_folder_is_removed(tmp_path):
    own = claim(tmp_path)
    assert own.created and (tmp_path / "batch").is_dir()
    assert ol.discard_failed_output(own, writer_confirmed=True)
    assert not (tmp_path / "batch").exists() and tmp_path.exists()


def test_new_folder_with_own_settings_and_report_is_removed(tmp_path):
    own = claim(tmp_path)
    for name in (f"{TS}_settings.txt", f"{TS}_report.json"):
        write(tmp_path / "batch" / name)
        assert own.record_file(name)
    assert ol.discard_failed_output(own, True)
    assert not (tmp_path / "batch").exists()


def test_existing_folder_is_never_removed(tmp_path):
    (tmp_path / "batch").mkdir()
    own = claim(tmp_path)
    assert not own.created
    assert not ol.discard_failed_output(own, True)
    assert (tmp_path / "batch").is_dir()


def test_existing_folder_with_user_files_survives(tmp_path):
    (tmp_path / "batch").mkdir()
    write(tmp_path / "batch" / "mine.txt")
    own = claim(tmp_path)
    assert not ol.discard_failed_output(own, True)
    assert (tmp_path / "batch" / "mine.txt").exists()


def test_resume_is_protected(tmp_path):
    own = claim(tmp_path, resume=True)
    assert not own.created
    assert not ol.discard_failed_output(own, True)
    assert (tmp_path / "batch").is_dir()


def test_claim_loses_race_when_folder_appears_meanwhile(tmp_path, monkeypatch):
    real_mkdir = os.mkdir

    def racing_mkdir(path, *a, **k):
        real_mkdir(path)  # someone else creates it first
        return real_mkdir(path)  # -> FileExistsError

    monkeypatch.setattr(ol.os, "mkdir", racing_mkdir)
    own = claim(tmp_path)
    assert not own.created
    assert not ol.discard_failed_output(own, True)


def test_claim_on_existing_file_still_raises(tmp_path):
    write(tmp_path / "batch")
    with pytest.raises(OSError):
        claim(tmp_path)


@pytest.mark.parametrize("name", [f"{TS}_000000000.png", f"{TS}_depth_000000001.png", f"{TS}.srt", f"{TS}.mp4",
                                  f"{TS}_000000002.png.part", "unknown.bin"])
def test_useful_or_unknown_files_keep_folder(tmp_path, name):
    own = claim(tmp_path)
    write(tmp_path / "batch" / f"{TS}_settings.txt")
    own.record_file(f"{TS}_settings.txt")
    write(tmp_path / "batch" / name)
    assert not ol.discard_failed_output(own, True)
    assert (tmp_path / "batch" / name).exists() and (tmp_path / "batch" / f"{TS}_settings.txt").exists()


def test_nested_folder_keeps_folder(tmp_path):
    own = claim(tmp_path)
    (tmp_path / "batch" / "inputframes").mkdir()
    assert not ol.discard_failed_output(own, True)


def test_settings_changed_after_recording_is_kept(tmp_path):
    own = claim(tmp_path)
    f = tmp_path / "batch" / f"{TS}_settings.txt"
    write(f, "a")
    own.record_file(f.name)
    write(f, "longer than before")
    assert not ol.discard_failed_output(own, True)
    assert f.exists()


def test_unrecorded_service_name_is_not_trusted(tmp_path):
    own = claim(tmp_path)
    write(tmp_path / "batch" / f"{TS}_settings.txt")  # not proven written by this job
    assert not ol.discard_failed_output(own, True)


def test_unconfirmed_writer_and_ram_frames_keep_folder(tmp_path):
    own = claim(tmp_path)
    assert not ol.discard_failed_output(own, writer_confirmed=False)
    assert not ol.discard_failed_output(own, True, ram_frames_present=True)
    assert (tmp_path / "batch").is_dir()
    assert ol.discard_failed_output(own, True)


def test_output_root_is_never_removed(tmp_path):
    own = ol.claim_output_dir(str(tmp_path / "root"), output_root=str(tmp_path / "root"))
    assert own.created
    assert not ol.discard_failed_output(own, True)
    assert (tmp_path / "root").is_dir()


def test_parents_are_not_removed(tmp_path):
    own = ol.claim_output_dir(str(tmp_path / "a" / "b"), output_root=str(tmp_path))
    assert ol.discard_failed_output(own, True)
    assert (tmp_path / "a").is_dir() and not (tmp_path / "a" / "b").exists()


def test_replaced_folder_identity_is_refused(tmp_path):
    own = claim(tmp_path)
    os.rmdir(tmp_path / "batch")
    (tmp_path / "other").mkdir()  # occupy the freed inode/index
    (tmp_path / "batch").mkdir()
    own.identity = (own.identity[0], own.identity[1] + 12345)  # simulate a different directory
    assert not ol.discard_failed_output(own, True)
    assert (tmp_path / "batch").is_dir()


def test_link_is_protected(tmp_path):
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "batch"
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    own = ol.OutputOwnership(str(link), created=True, identity=(0, 0), output_root=str(tmp_path))
    assert not ol.discard_failed_output(own, True)
    assert target.is_dir()


def test_rmdir_failure_keeps_folder_and_never_raises(tmp_path, monkeypatch):
    own = claim(tmp_path)

    def boom(path):
        raise PermissionError("denied")

    monkeypatch.setattr(ol.os, "rmdir", boom)
    assert not ol.discard_failed_output(own, True)
    assert (tmp_path / "batch").is_dir() and not own.removed


# --- run_deforum helpers (extracted from the real source: the module itself needs Forge) -----------------------------

def _run_deforum_helpers(tracker):
    tree = ast.parse((HELPERS / "run_deforum.py").read_text(encoding="utf-8"))
    wanted = {"_discard_output", "_failed_report_html"}
    source = "\n".join(ast.get_source_segment((HELPERS / "run_deforum.py").read_text(encoding="utf-8"), n)
                       for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted)
    ns = {"discard_failed_output": ol.discard_failed_output, "failure_report": gr.failure_report,
          "save_report_json": gr.save_report_json, "JobTiming": gr.JobTiming, "JobStatusTracker": lambda: tracker,
          "job_registry": SimpleNamespace(forget_output_dir=lambda path: None), "ORANGE": "", "RESET_COLOR": ""}
    exec(source, ns)
    return ns


class Tracker:
    def __init__(self):
        self.calls = []

    def update_output_info(self, job_id, outdir, timestring):
        self.calls.append((job_id, outdir, timestring))


def _job(tmp_path, with_settings=True):
    own = claim(tmp_path)
    if with_settings:
        write(tmp_path / "batch" / f"{TS}_settings.txt")
        own.record_file(f"{TS}_settings.txt")
    root = SimpleNamespace(output_ownership=own, timestring=TS, frames_cache=[])
    return own, root, SimpleNamespace(outdir=own.path)


def _schedule_error():
    err = type("ScheduleError", (ValueError,), {})("Invalid schedule")
    err.parameter, err.label, err.keyframe, err.evaluation_frame = "zoom", "Zoom", 12, 12
    err.expression, err.stage, err.original_error = "0: (bad", "evaluation", "SyntaxError: x"
    return err


def test_failed_html_without_folder_and_no_report_json(tmp_path):
    tracker = Tracker()
    ns = _run_deforum_helpers(tracker)
    own, root, args = _job(tmp_path)
    timing = gr.JobTiming()
    err = _schedule_error()
    html = ns["_failed_report_html"](timing, "ScheduleError: x", args=args, root=root, error=err, job_id="j-0", writer_confirmed=True)
    assert not (tmp_path / "batch").exists()
    assert "Failed" in html and "Zoom" in html and "0: (bad" in html and "zoom" in html
    assert tracker.calls == [("j-0", None, TS)]


def test_failed_html_retained_partial_keeps_report_json(tmp_path):
    ns = _run_deforum_helpers(Tracker())
    own, root, args = _job(tmp_path)
    write(tmp_path / "batch" / f"{TS}_000000000.png")
    ns["_failed_report_html"](gr.JobTiming(), "boom", args=args, root=root, job_id="j-0", writer_confirmed=True)
    data = json.loads((tmp_path / "batch" / f"{TS}_report.json").read_text(encoding="utf-8"))
    assert data["status"] == "Failed"
    assert (tmp_path / "batch" / f"{TS}_000000000.png").exists()


def test_failed_html_unconfirmed_writer_keeps_folder_and_report(tmp_path):
    ns = _run_deforum_helpers(Tracker())
    own, root, args = _job(tmp_path)
    ns["_failed_report_html"](gr.JobTiming(), "boom", args=args, root=root, writer_confirmed=False)
    assert (tmp_path / "batch" / f"{TS}_report.json").exists()


def test_failed_html_cleanup_error_does_not_mask(tmp_path, monkeypatch):
    ns = _run_deforum_helpers(Tracker())
    own, root, args = _job(tmp_path)
    monkeypatch.setattr(ol.os, "rmdir", lambda p: (_ for _ in ()).throw(OSError("busy")))
    html = ns["_failed_report_html"](gr.JobTiming(), "boom", args=args, root=root, writer_confirmed=True)
    assert "Failed" in html and (tmp_path / "batch" / f"{TS}_report.json").exists()


def test_failed_html_ram_frames_keep_folder(tmp_path):
    ns = _run_deforum_helpers(Tracker())
    own, root, args = _job(tmp_path)
    root.frames_cache = [{"path": "x"}]
    ns["_failed_report_html"](gr.JobTiming(), "boom", args=args, root=root, writer_confirmed=True)
    assert (tmp_path / "batch").is_dir()


def test_failed_html_without_root_for_early_argument_error(tmp_path):
    ns = _run_deforum_helpers(Tracker())
    html = ns["_failed_report_html"](gr.JobTiming(), "Invalid arguments")
    assert "Failed" in html


def test_api_message_is_useful_and_bounded():
    msg = gr.api_failure_message(_schedule_error())
    assert "Zoom" in msg and "12" in msg and "0: (bad" in msg and "zoom" in msg and len(msg) <= 400
    generic = gr.api_failure_message(RuntimeError("x" * 2000 + " C:\\Users\\me\\secret.png"))
    assert generic.startswith("Generation error: RuntimeError") and len(generic) <= 400
    assert "Traceback" not in generic
    assert gr.api_failure_message(None) == "Generation error."


def test_source_wiring_invariants():
    run = (HELPERS / "run_deforum.py").read_text(encoding="utf-8")
    assert "shutil.rmtree(args" not in run and "rmtree(root.output" not in run
    assert "api_failure_message(job_failure)" in run
    args_src = (HELPERS / "args.py").read_text(encoding="utf-8")
    assert "claim_output_dir(" in args_src and "os.makedirs(args.outdir" not in args_src
    assert "rmtree" not in (HELPERS / "output_lifecycle.py").read_text(encoding="utf-8").replace("recursive deletion", "")
