"""NEO-CLASSIC-OUTPUT-PATH-UI-001: Output Root field, resolved Output Directory, routing, folder actions.

Run with ``python -m pytest --noconftest tests/output_root_test.py``. Three kinds of checks, none is a Forge runtime:
pure / real temporary-directory tests, the real UI and process_args() against stubbed Forge modules (subprocess harness),
and the real javascript/deforum.js in node against a fake DOM."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
HELPERS = REPO / "scripts" / "deforum_helpers"


def _load(name):
    spec = importlib.util.spec_from_file_location("_uut_root_" + name, HELPERS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


od = _load("output_destination")
fp = _load("folder_picker")
lc = _load("job_lifecycle")


@pytest.fixture(scope="session", autouse=True)
def start_server():
    yield


def _tree(path):
    return sorted(str(p) for p in path.rglob("*"))


# ---- pure rules ------------------------------------------------------------------------------------------------------

def test_default_root_precedence():
    assert od.default_output_root(SimpleNamespace(outdir_samples="all", outdir_img2img_samples="i2i")) == "all"
    assert od.default_output_root(SimpleNamespace(outdir_samples="", outdir_img2img_samples="i2i")) == "i2i"


def test_relative_default_root_is_relative_to_webui_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    expected = os.path.realpath(tmp_path / "output" / "img2img" / "B")
    assert od.destination_path(os.path.join("output", "img2img"), "B") == expected
    plan = od.plan_destination("", "B", {}, set(), os.path.join("output", "img2img"))
    assert plan == {"path": expected, "custom": False, "pending": []}
    assert _tree(tmp_path) == []


def test_custom_root_normalization(tmp_path):
    assert od.normalize_output_root(None) is None and od.normalize_output_root("  ") is None
    assert od.normalize_output_root('""') is None
    spaced = tmp_path / "with space Ünï"
    assert od.normalize_output_root(f'  "{spaced}{os.sep}" ') == str(spaced)
    assert not spaced.exists()
    if os.name == "nt":
        assert od.normalize_output_root("\\\\server\\share\\dir") == "\\\\server\\share\\dir"
    for bad in ("relative", ".\\x", "C:relative" if os.name == "nt" else "~x", 5, ["x"]):
        with pytest.raises(od.OutputRootError):
            od.normalize_output_root(bad)


def test_batch_name_static_dynamic_and_engine_formatting():
    values = {"w": 640, "timestring": "T", "prompts": {"0": "a cat, sitting"}, "seed": 0}
    assert od.format_batch_name("Deforum_{timestring}", values) == "Deforum_T"
    assert od.format_batch_name("a b/{W}:{prompts}", values) == "a_b_640_a_cat__sitting"
    assert od.format_batch_name("{seed}x{unknown}{{bad", values) == "_xunknownbad"
    assert od.format_batch_name("Deforum_{timestring}", {}, {"timestring"}) == "Deforum_{timestring}"
    assert od.format_batch_name("{DATE}-{w}_", values, {"date"}) == "{DATE}-640"


# ---- real file system ------------------------------------------------------------------------------------------------

def _resolver():
    import ast
    tree = ast.parse((HELPERS / "settings.py").read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "resolve_shifter_output_root")
    ns = {"os": os, "normalize_output_root": od.normalize_output_root, "OutputRootError": od.OutputRootError,
          "OUTPUT_ROOT_KEY": od.OUTPUT_ROOT_KEY}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "<settings>", "exec"), ns)
    return ns["resolve_shifter_output_root"]


def test_missing_custom_root_is_created_only_at_generation_time(tmp_path):
    target = tmp_path / "new" / "root"
    od.plan_destination(str(target), "B", {}, set(), "unused")
    assert _tree(tmp_path) == []
    resolve = _resolver()
    assert resolve(str(target)) == str(target) and target.is_dir() and list(target.iterdir()) == []
    assert resolve("") is None


def test_unusable_custom_root_fails_without_fallback(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    resolve = _resolver()
    with pytest.raises(od.OutputRootError, match="invalid or not writable"):
        resolve(str(blocker))
    import tempfile
    monkeypatch.setattr(tempfile, "TemporaryFile", lambda **k: (_ for _ in ()).throw(PermissionError("denied")))
    with pytest.raises(od.OutputRootError, match="denied"):
        resolve(str(tmp_path))


# ---- real UI, loaders, preview and process_args() (stubbed Forge) ----------------------------------------------------

def _harness(**env):
    proc = subprocess.run([sys.executable, str(REPO / "tests" / "output_root_harness.py")], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=300,
                          env={**os.environ, "PYTHONIOENCODING": "utf-8", **env})
    lines = [x for x in proc.stdout.splitlines() if x.startswith("OUTPUT_ROOT_RESULT ")]
    assert lines, proc.stdout[-3000:] + proc.stderr[-3000:]
    data = json.loads(lines[-1].split(" ", 1)[1])
    assert "error" not in data, data.get("error")
    return data


@pytest.fixture(scope="module")
def facts():
    return _harness()


def test_hide_ui_dir_config_hides_every_directory_control():
    assert _harness(HARNESS_HIDE_DIRS="1")["hidden"] == {"shown": [], "preview_events": 0, "placeholder": None,
                                                          "still_a_setting": True}


def test_field_is_one_normal_setting_component(facts):
    comp, wiring = facts["component"], facts["wiring"]
    assert comp["elem"] and comp["value"] == "" and comp["placeholder_is_default"] and comp["not_in_ui_config"]
    assert "Output" in comp["path"] and "Overview" in comp["preview_path"] and comp["preview_readonly"]
    assert wiring["generate"] == 1 and wiring["save"] and wiring["generate_outputs"] == 4
    assert wiring["loads"] == {"load_all": 1, "paste": 1, "load_video": 0}
    assert wiring["preview_is_input_of"] == []  # read-only: never a source of anything


def test_save_load_paste_and_startup(facts):
    for kind in ("load_all", "paste"):
        row = facts["loads"][kind]
        assert row == {"with": True, "nokey": "", "empty": "", "null": "", "failed": "<untouched>"}
    assert facts["loads"]["video"] == "<not an output>"
    assert facts["startup"] == [True, ""]
    assert facts["save"] == [True, ""] and facts["save_roundtrip"]


def test_overview_preview_is_truthful_and_side_effect_free(facts):
    p = facts["preview"]
    assert p["default"][0].endswith(os.path.join("forge default", "Landscape_Test"))
    assert p["default"][2] and p["default"][2].endswith("forge default") and p["default"][3] is False
    assert p["custom"][0].endswith(os.path.join("custom Ünicode root", "Landscape_Test"))
    assert "does not exist yet" in p["custom"][1]
    assert p["dynamic"][0].endswith("Deforum_{timestring}") and "not final" in p["dynamic"][1]
    assert p["known"][0].endswith("s_640_7") and "not final" not in p["known"][1]
    assert p["random_seed"][0].endswith("s_{seed}") and "{seed}" in p["random_seed"][1]
    assert p["resume"][0].endswith("D_20200101000000") and "not final" not in p["resume"][1]
    assert p["other_setting"][0].endswith("c_{cfg_scale_schedule}_nonsense")
    assert p["relative"][0] == "" and "cannot be used" in p["relative"][1]
    assert p["batch_mode"][0] == "" and "Batch mode" in p["batch_mode"][1]
    assert facts["preview_creates_nothing"]


def test_open_output_directory_is_local_only_and_never_creates(facts):
    assert facts["open"] == {"opened": ["there"], "warnings": 4, "created_missing": False}


def test_generation_routing(facts):
    r = facts["routed"]
    assert r["default"] == ["forge default/Run_TS", ""]
    assert r["custom"] == ["custom Ünicode root/Run_TS", True, True]
    assert r["snapshot"] == [True, "Run_{timestring}"]  # effective root, raw batch name
    assert r["after_reset"] and r["preview_matches_actual"]
    assert r["invalid"] == {"relative": "OutputRootError", "file": "OutputRootError", "type": "OutputRootError"}
    assert r["invalid_creates_nothing"]


def test_batch_files_are_isolated(facts):
    r = facts["routed"]
    assert r["batch"] == [[True, "custom Ünicode root/A"], [True, "forge default/B"], [True, "other/C"],
                          [False, "forge default/UI"],   # unreadable file: never the WebUI's custom root
                          [None, "ui root/UI"]]          # missing file: the announced in-notebook settings
    assert r["ui_root_after_broken"] is False and r["webui_unchanged"] and r["headless_default"] == ""


def test_run_reports_an_invalid_root_instead_of_redirecting(facts):
    assert facts["run_invalid"]["report"] and not facts["run_invalid"]["created"]
    assert facts["run_invalid"]["status"] == "FAILED" and "Generation error" in facts["run_invalid"]["message"]


# ---- folder picker ---------------------------------------------------------------------------------------------------

def test_only_a_local_browser_may_open_dialogs_or_folders():
    ok = {"host": "127.0.0.1:7860"}
    assert fp.is_local_request("127.0.0.1", ok) and fp.is_local_request("::1", {"Host": "[::1]:7860"})
    assert fp.is_local_request("127.0.0.1", {"host": "localhost", "origin": "http://localhost:7860"})
    for client, headers in (("192.168.0.2", ok), (None, ok), ("127.0.0.1", {}), ("127.0.0.1", {"host": "pc.lan"}),
                            ("127.0.0.1", {**ok, "origin": "http://evil.example"}),
                            ("127.0.0.1", {**ok, "x-forwarded-for": "8.8.8.8"})):
        assert not fp.is_local_request(client, headers), (client, headers)


def test_picker_selection_cancel_busy_and_refusal(tmp_path):
    seen = []

    def dialog(start):
        seen.append(start)
        return str(tmp_path)

    deeper = tmp_path / "not" / "there"
    assert fp.pick_folder(f'"{deeper}"', "", True, dialog) == {"path": str(tmp_path)}
    assert seen == [str(tmp_path)] and not deeper.exists()  # starts at the nearest existing folder
    assert fp.pick_folder("", str(tmp_path), True, lambda start: None) == {"path": None}  # cancel
    assert "only available" in fp.pick_folder("", "", False, dialog)["error"] and len(seen) == 1
    assert "not a folder" in fp.pick_folder("", "", True, lambda s: str(tmp_path / "nope"))["error"]
    assert "could not be shown" in fp.pick_folder("", "", True, lambda s: (_ for _ in ()).throw(OSError()))["error"]

    release, entered, answers = threading.Event(), threading.Event(), []

    def slow(start):
        entered.set()
        release.wait(5)
        return None

    worker = threading.Thread(target=lambda: answers.append(fp.pick_folder("", "", True, slow)))
    worker.start()
    assert entered.wait(5)
    assert "already open" in fp.pick_folder("", "", True, dialog)["error"]
    release.set()
    worker.join(5)
    assert answers == [{"path": None}] and len(seen) == 1


def test_picker_route_refuses_non_local_clients(monkeypatch):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    calls = []
    monkeypatch.setattr(fp, "run_dialog", lambda start: calls.append(start))
    app = fastapi.FastAPI()
    fp.register_route(app, lambda: True, lambda: "")
    answer = TestClient(app).post(fp.ROUTE, json={"initial": ""}).json()  # client host is "testclient"
    assert "only available" in answer["error"] and calls == []


def test_job_status_reports_the_actual_folder_unless_hidden(tmp_path):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    for hidden in (False, True):
        reg = lc.JobRegistry()
        app = fastapi.FastAPI()
        lc.register_routes(app, SimpleNamespace(interrupted=False), registry=reg, folder_hidden=lambda: hidden)
        job = reg.start("task(a)")
        client = TestClient(app)
        assert client.get(lc.ROUTE, params={"id": "task(a)"}).json()["output_dir"] is None
        reg.set_output_dir(job, str(tmp_path))
        reg.finish(job)
        answer = client.get(lc.ROUTE, params={"id": "task(a)"}).json()
        assert answer["output_dir"] == (None if hidden else str(tmp_path))
        assert client.get(lc.ROUTE, params={"id": "task(b)"}).json()["output_dir"] is None


# ---- real javascript/deforum.js (fake DOM) ---------------------------------------------------------------------------

JS = r"""
const fs = require('fs'), vm = require('vm');
const out = {copied: [], alerts: [], events: [], posts: []};
const field = {value: 'C:/old', dispatchEvent: (e) => out.events.push(e.type)};
const preview = {value: 'D:/very long/Deforum_{timestring}'};
const code = {textContent: ''}, slot = {hidden: true, querySelector: () => code};
const elements = {deforum_overview_job_dir: {querySelector: () => slot}};
const button = (id) => elements[id] || (elements[id] = {style: {}, dataset: {}, classList: {toggle() {}}, attrs: {},
    setAttribute(k, v) { this.attrs[k] = v; }, removeAttribute(k) { delete this.attrs[k]; }});
let xhr = null;
const context = {
    gradioApp: () => ({getElementById: button,
        querySelector: (s) => s.startsWith('#deforum_output_root ') ? field : preview}),
    navigator: {clipboard: {writeText: async (t) => out.copied.push(t)}},
    XMLHttpRequest: class { open(m, u) { this.url = u; } setRequestHeader() {} send(b) { this.body = JSON.parse(b || 'null'); xhr = this; }
        answer(data) { this.status = 200; this.responseText = JSON.stringify(data); this.onloadend(); } },
    Event: class { constructor(type) { this.type = type; } }, FocusEvent: class { constructor(type) { this.type = type; } },
    alert: (m) => out.alerts.push(m), onUiUpdate: () => {}, setTimeout: () => 0, clearTimeout: () => {},
    performance: {now: () => 0}, rememberGallerySelection: () => {}, randomId: () => 'task(' + (++context.n) + ')',
    requestProgress: () => {}, create_submit_args: (a) => Array.from(a), n: 0,
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), context);
(async () => {
    context.deforumOutput.browse();
    const first = xhr; context.deforumOutput.browse(); out.one_dialog = xhr === first;
    out.posts.push([xhr.url, xhr.body]);
    xhr.answer({path: null}); out.after_cancel = [field.value, out.events.length];
    context.deforumOutput.browse(); xhr.answer({path: 'E:/new'}); out.after_pick = [field.value, out.events];
    context.deforumOutput.browse(); xhr.answer({error: 'nope'}); out.after_error = field.value;
    await context.deforumOutput.copy();
    // job folder line: follows the job that owns the displayed result, never a late answer of an earlier one
    const shown = () => [slot.hidden, code.textContent];
    context.submit_deforum(); const a = xhr; out.start = shown();
    a.answer({id: 'task(1)', seq: 1, phase: 'generating', folder: true, output_dir: 'D:/a'}); out.running = shown();
    context.deforumAction.callbackSettled(); const settle = xhr;
    settle.answer({id: 'task(1)', seq: 2, phase: 'done', folder: true, output_dir: 'D:/a'}); out.done = shown();
    context.submit_deforum(); const b = xhr; out.next_keeps_previous = shown();
    a.answer({id: 'task(1)', seq: 9, phase: 'generating', folder: true, output_dir: 'D:/stale'}); out.late = shown();
    b.answer({id: 'task(2)', seq: 3, phase: 'generating', folder: true, output_dir: 'D:/b'}); out.next = shown();
    process.stdout.write(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not available")
def test_browse_copy_and_job_folder_frontend(tmp_path):
    script = tmp_path / "harness.js"
    script.write_text(JS, encoding="utf-8")
    proc = subprocess.run(["node", str(script), str(REPO / "javascript" / "deforum.js")], capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    f = json.loads(proc.stdout)
    assert f["one_dialog"] and f["posts"] == [["./deforum_ui/pick-folder", {"initial": "C:/old"}]]
    assert f["after_cancel"] == ["C:/old", 0]
    assert f["after_pick"] == ["E:/new", ["input", "blur"]] and f["after_error"] == "E:/new" and f["alerts"] == ["nope"]
    assert f["copied"] == ["D:/very long/Deforum_{timestring}"]
    assert f["start"] == [True, ""] and f["running"] == f["done"] == f["next_keeps_previous"] == f["late"] == [False, "D:/a"]
    assert f["next"] == [False, "D:/b"]
