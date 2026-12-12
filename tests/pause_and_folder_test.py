"""Job-scoped Pause/Resume at the renderers' safe boundaries, and the generation folder action (no Forge runtime, no GPU).

The renderer tests run the real stable, experimental and Interpolation loops with every model / image helper stubbed out;
only job_lifecycle and the loop itself are real.
Run: python -m pytest --noconftest tests/pause_and_folder_test.py
"""

import importlib
import json
import shutil
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from generation_report_test import Harness

REPO = Path(__file__).resolve().parent.parent
HELPERS = REPO / "scripts" / "deforum_helpers"


@pytest.fixture(scope="session", autouse=True)
def start_server():
    yield


def _load(name):
    import importlib.util
    spec = importlib.util.spec_from_file_location("_uut_pause_" + name, HELPERS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lc = _load("job_lifecycle")


def wait_for(check, timeout=5.0):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.005)


def running(reg, job_id="task(a)", pausable=True):
    job = reg.start(job_id)
    reg.allow_pause(job, pausable)
    return job


def phase(reg, job_id="task(a)"):
    return reg.status(job_id)["phase"]


class Renderer(threading.Thread):
    """A renderer that reaches one safe boundary and records what pause_point told it."""

    def __init__(self, reg, interrupted=lambda: False):
        super().__init__(daemon=True)
        self.reg, self.interrupted, self.result = reg, interrupted, None
        self.start()

    def run(self):
        self.result = self.reg.pause_point(self.interrupted)

    def done(self):
        self.join(5)
        assert not self.is_alive()
        return self.result


# --------------------------------------------------------------------------- registry

def test_pause_is_acknowledged_only_at_the_checkpoint_and_cycles():
    reg = lc.JobRegistry()
    running(reg)
    assert reg.pause_point(lambda: False) is False  # no pause requested: returns at once
    for _ in range(3):
        assert reg.request_pause("task(a)") and reg.request_pause("task(a)")
        assert phase(reg) == lc.PAUSING  # the current render unit is still running
        renderer = Renderer(reg)
        wait_for(lambda: phase(reg) == lc.PAUSED)
        seq = reg.status("task(a)")["seq"]
        time.sleep(0.6)
        assert renderer.is_alive() and reg.status("task(a)")["seq"] == seq  # waiting, not churning
        assert reg.request_pause("task(a)") and phase(reg) == lc.PAUSED
        assert reg.request_resume("task(a)") and reg.request_resume("task(a)")
        assert renderer.done() is False and phase(reg) == lc.GENERATING


def test_resume_then_pause_before_the_renderer_wakes_is_acknowledged_again():
    reg = lc.JobRegistry()
    running(reg)
    reg.request_pause("task(a)")
    renderer = Renderer(reg)
    wait_for(lambda: phase(reg) == lc.PAUSED)
    for _ in range(50):
        reg.request_resume("task(a)")
        if not reg.request_pause("task(a)") or not renderer.is_alive():
            break
    if renderer.is_alive():
        wait_for(lambda: phase(reg) == lc.PAUSED)
        reg.request_resume("task(a)")
    renderer.done()


def test_resume_while_pausing_cancels_the_request():
    reg = lc.JobRegistry()
    running(reg)
    reg.request_pause("task(a)")
    assert reg.request_resume("task(a)") and reg.pause_point(lambda: False) is False and phase(reg) == lc.GENERATING


@pytest.mark.parametrize("paused", [False, True])
def test_interrupt_while_pausing_or_paused(paused):
    reg, stops = lc.JobRegistry(), []
    job = running(reg)
    reg.request_pause("task(a)")
    renderer = None
    if paused:
        renderer = Renderer(reg)
        wait_for(lambda: phase(reg) == lc.PAUSED)
    assert reg.request_interrupt("task(a)", lambda: stops.append(1)) and stops == [1] and phase(reg) == lc.STOPPING
    if paused:
        assert renderer.done() is True
    else:
        assert reg.pause_point(lambda: True) is False  # never paused: the normal interrupt path handles it
    assert not reg.request_pause("task(a)") and not reg.request_resume("task(a)") and phase(reg) == lc.STOPPING
    reg.set_phase(job, lc.GENERATING)  # next batch item: stopped, not paused
    assert phase(reg) == lc.STOPPING and reg.pause_point(lambda: True) is False


def test_interrupt_from_outside_the_registry_ends_a_pause():
    reg, forge = lc.JobRegistry(), SimpleNamespace(interrupted=False)
    running(reg)
    reg.request_pause("task(a)")
    renderer = Renderer(reg, lambda: forge.interrupted)
    wait_for(lambda: phase(reg) == lc.PAUSED)
    forge.interrupted = True
    assert renderer.done() is True and phase(reg) == lc.STOPPING


def test_stale_unsupported_and_next_job_isolation():
    reg = lc.JobRegistry()
    job = reg.start("task(a)")
    assert reg.status("task(a)")["can_pause"] is None and not reg.request_pause("task(a)")  # renderer not started
    reg.allow_pause(job, False)  # a renderer without a checkpoint (Wan)
    assert reg.status("task(a)")["can_pause"] is False and not reg.request_pause("task(a)") and phase(reg) == lc.GENERATING
    reg.allow_pause(job, True)
    assert not reg.request_pause("task(other)") and not reg.request_resume("task(other)")
    assert reg.request_pause("task(a)")
    reg.set_phase(job, lc.SAVING)  # the run ended before another boundary
    assert not reg.request_pause("task(a)") and not reg.request_resume("task(a)")
    reg.finish(job)
    assert not reg.request_pause("task(a)")
    running(reg, "task(b)")
    assert phase(reg, "task(b)") == lc.GENERATING and reg.pause_point(lambda: False) is False


def test_pending_pause_carries_to_the_next_batch_item():
    reg = lc.JobRegistry()
    job = running(reg)
    reg.request_pause("task(a)")
    reg.set_phase(job, lc.SAVING)
    reg.set_phase(job, lc.GENERATING)
    assert phase(reg) == lc.PAUSING
    reg.allow_pause(job, False)
    assert phase(reg) == lc.GENERATING


# --------------------------------------------------------------------------- real render loops

class Keys:
    """Every schedule of DeformAnimKeys reads as 0 for every frame; ``seed_schedule_series`` as the frame index."""

    class _Series:
        def __init__(self, fn):
            self.fn = fn

        def __getitem__(self, i):
            return self.fn(i)

    def __init__(self, *a, **k):
        pass

    def __getattr__(self, name):
        return self._Series((lambda i: i) if name == "seed_schedule_series" else (lambda i: 0))


def fake_package(monkeypatch, state):
    """Prepare imports of deforum_helpers modules with every Forge / model dependency replaced by a MagicMock."""
    for name in [n for n in sys.modules if n == "fakerender" or n.startswith("fakerender.")]:
        monkeypatch.delitem(sys.modules, name)

    def put(name, module):  # in place: ``import`` does not see a replaced sys.modules dict
        monkeypatch.setitem(sys.modules, name, module)

    def stub(name, **attrs):
        module = MagicMock(name=name)
        module.__path__ = []
        module.__spec__ = None
        for key, value in attrs.items():
            setattr(module, key, value)
        put(name, module)
        parent, _, child = name.rpartition(".")
        if isinstance(sys.modules.get(parent), MagicMock):
            setattr(sys.modules[parent], child, module)
        return module

    stub("modules", devices=MagicMock(), lowvram=MagicMock(), sd_hijack=MagicMock())
    shared = stub("modules.shared", state=state, opts=SimpleNamespace(data={"CLIP_stop_at_last_layers": 1}), cmd_opts=SimpleNamespace(lowvram=False, medvram=False))
    sys.modules["modules"].shared = shared
    for name in ("pandas", "cv2", "numexpr", "PIL", "deforum_api", "numpy"):
        stub(name)
    stub("PIL.Image")
    stub("PIL.ImageOps")

    package = types.ModuleType("fakerender")
    package.__path__ = [str(HELPERS)]
    put("fakerender", package)
    for name in ("generate", "noise", "animation", "animation_key_frames", "video_audio_utilities", "depth", "colors",
                 "parseq_adapter", "seed", "image_sharpening", "load_images", "hybrid_video", "save_images",
                 "composable_masks", "settings", "deforum_controlnet", "subtitle_handler", "resume", "masks", "prompt",
                 "forge_memory_compat", "RAFT"):
        stub("fakerender." + name)
    sys.modules["fakerender.animation_key_frames"].DeformAnimKeys = Keys
    sys.modules["fakerender.animation_key_frames"].LooperAnimKeys = Keys
    sys.modules["fakerender.parseq_adapter"].ParseqAdapter.return_value = MagicMock(
        use_parseq=False, manages_prompts=lambda: False, manages_seed=lambda: False)
    sys.modules["fakerender.video_audio_utilities"].render_preview.return_value = 0
    sys.modules["fakerender.deforum_controlnet"].is_controlnet_enabled.return_value = False
    return put


class Loop:
    """Runs one renderer on a thread; every diffusion call waits for ``step()`` so a test can act during it."""

    def __init__(self, monkeypatch, kind, tmp_path, frames=6):
        self.state = SimpleNamespace(interrupted=False, skipped=False, assign_current_image=lambda image: None)
        self.put = fake_package(monkeypatch, self.state)
        self.calls, self.seeds, self.error, self.final_phase = [], [], None, None
        self.gate = threading.Semaphore(0)
        self.frames = frames
        if kind != "experimental":  # render.py imports the experimental core at module level
            for name in ("rendering", "rendering.util", "rendering.util.log_utils", "rendering.experimental_core"):
                module = MagicMock()
                module.__path__ = []
                self.put("fakerender." + name, module)
        render = getattr(self, "_" + kind)(tmp_path)
        self.reg = importlib.import_module("fakerender.job_lifecycle").jobs
        self.thread = threading.Thread(target=self._run, args=(render,), daemon=True)

    def diffuse(self, frame, seed):
        self.calls.append(frame)
        self.seeds.append(seed)
        assert self.gate.acquire(timeout=10)

    def _run(self, render):
        try:
            job = running(self.reg)
            try:
                render()
                self.final_phase = phase(self.reg)
            finally:
                self.reg.finish(job)
        except BaseException as exc:
            self.error = exc

    def _args(self, tmp_path):
        args = MagicMock(outdir=str(tmp_path), W=8, H=8, seed=100, seed_behavior="iter", use_init=False, use_mask=False,
                         overlay_mask=False, strength=0.5, motion_preview_mode=False, init_image=None, init_image_box=None)
        anim_args = MagicMock(max_frames=self.frames, animation_mode="2D", keyframe_distribution="Off", diffusion_cadence="1",
                              hybrid_composite="None", hybrid_motion="None", use_mask_video=False, color_coherence="None",
                              optical_flow_cadence="None", optical_flow_redo_generation="None", diffusion_redo="0",
                              save_depth_maps=False, use_depth_warping=False, color_force_grayscale=False,
                              legacy_colormatch=False, use_noise_mask=False, resume_from_timestring=False)
        for name in ("steps", "sampler", "scheduler", "clipskip", "noise_multiplier", "ddim_eta", "ancestral_eta", "checkpoint",
                     "subseed"):
            setattr(anim_args, f"enable_{name}_scheduling", False)
        return args, anim_args

    def _others(self):
        video_args = MagicMock(add_soundtrack="None", store_frames_in_ram=False, fps=8)
        loop_args = MagicMock(use_looper=False)
        return video_args, MagicMock(), loop_args, MagicMock(), MagicMock(freeu_enabled=False), MagicMock(kohya_hrfix_enabled=False)

    def _stable(self, tmp_path):
        render = importlib.import_module("fakerender.render")
        args, anim_args = self._args(tmp_path)
        video_args, parseq, loop_args, cn, freeu, kohya = self._others()
        render.next_seed = lambda a, root: a.seed + 1
        render.anim_frame_warp = lambda image, *a, **k: (image, None)

        def generate(a, keys, anim, looper, controlnet, free, hr, root, adapter, frame_idx, **kw):
            self.diffuse(frame_idx, a.seed)
            return MagicMock()

        render.generate = generate
        return lambda: render.render_animation(args, anim_args, video_args, parseq, loop_args, cn, freeu, kohya, MagicMock())

    def _interpolation(self, tmp_path):
        modes = importlib.import_module("fakerender.render_modes")
        args, anim_args = self._args(tmp_path)
        video_args, parseq, loop_args, cn, freeu, kohya = self._others()
        modes.interpolate_prompts = lambda prompts, n: MagicMock()
        modes.get_parsed_value = lambda *a: "prompt"
        modes.next_seed = lambda a, root: a.seed + 1

        def generate(a, keys, anim, looper, controlnet, free, hr, root, adapter, frame_idx, *rest):
            self.diffuse(frame_idx, a.seed)
            return MagicMock()

        modes.generate = generate
        return lambda: modes.render_interpolation(args, anim_args, video_args, parseq, loop_args, cn, freeu, kohya, MagicMock())

    def _experimental(self, tmp_path):
        for name in ("img_2_img_tubes", "data", "data.frame", "data.render_data", "data.taqaddumat", "util",
                     "util.filename_utils", "util.image_utils", "util.log_utils", "util.memory_utils", "util.subtitle_utils",
                     "util.web_ui_utils"):
            module = MagicMock()
            module.__path__ = []
            self.put("fakerender.rendering." + name, module)
        package = types.ModuleType("fakerender.rendering")
        package.__path__ = [str(HELPERS / "rendering")]
        self.put("fakerender.rendering", package)
        core = importlib.import_module("fakerender.rendering.experimental_core")
        core.process_frame = lambda data, frame: self.diffuse(frame.i, frame.i)
        core.is_resume_with_image = lambda data, frame: (False, None)
        return lambda: core.run_render_animation(MagicMock(), [SimpleNamespace(i=i) for i in range(self.frames)])

    def step(self):
        self.gate.release()

    def finish(self):
        self.thread.join(10)
        assert not self.thread.is_alive() and self.error is None, self.error


@pytest.mark.parametrize("kind", ["stable", "interpolation", "experimental"])
def test_renderer_stops_scheduling_while_paused_and_continues_the_same_run(monkeypatch, tmp_path, kind):
    loop = Loop(monkeypatch, kind, tmp_path)
    loop.thread.start()
    for cycle in (1, 2):
        wait_for(lambda: len(loop.calls) == cycle)
        assert loop.reg.request_pause("task(a)") and phase(loop.reg) == lc.PAUSING
        loop.step()  # the diffusion in flight finishes normally
        wait_for(lambda: phase(loop.reg) == lc.PAUSED)
        time.sleep(0.4)
        assert len(loop.calls) == cycle
        assert loop.reg.request_resume("task(a)")
    for _ in range(6):
        loop.step()
    loop.finish()
    assert loop.calls == list(range(6)) and not loop.state.skipped
    if kind != "experimental":
        assert loop.seeds == [100 + i for i in range(6)]  # seed progression is not reset by a pause


@pytest.mark.parametrize("kind", ["stable", "interpolation", "experimental"])
def test_renderer_interrupted_while_paused_starts_nothing_else(monkeypatch, tmp_path, kind):
    loop = Loop(monkeypatch, kind, tmp_path)
    loop.thread.start()
    wait_for(lambda: len(loop.calls) == 1)
    loop.reg.request_pause("task(a)")
    loop.step()
    wait_for(lambda: phase(loop.reg) == lc.PAUSED)
    assert loop.reg.request_interrupt("task(a)", lambda: setattr(loop.state, "interrupted", True))
    loop.finish()
    assert loop.calls == [0] and loop.final_phase == lc.STOPPING


# --------------------------------------------------------------------------- generation folder

def client_for(reg, opened, hidden=False):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    app = fastapi.FastAPI()
    state = SimpleNamespace(interrupted=False, interrupt=lambda: None)
    lc.register_routes(app, state, open_folder=opened.append, folder_hidden=lambda: hidden, registry=reg)
    return TestClient(app)


def open_folder(client, **body):
    return client.post(lc.ROUTE + "/open-folder", json=body).json()


def test_folder_is_bound_to_the_job_and_never_taken_from_the_client(tmp_path):
    reg, opened = lc.JobRegistry(), []
    client = client_for(reg, opened)
    a_dir, b_dir = tmp_path / "a", tmp_path / "b"
    a_dir.mkdir(), b_dir.mkdir()
    a = reg.start("task(a)")
    assert reg.status("task(a)")["folder"] is False and not open_folder(client, id="task(a)")["opened"]
    reg.set_output_dir(a, str(a_dir))
    assert open_folder(client, id="task(a)") == {"opened": True}  # during the run
    reg.finish(a)
    b = reg.start("task(b)")
    reg.set_output_dir(b, str(b_dir))
    reg.finish(b)
    assert open_folder(client, id="task(a)", path=str(tmp_path)) == {"opened": True}  # a path in the body is ignored
    assert opened == [str(a_dir), str(a_dir)]
    assert reg.status("task(a)")["folder"] is True and "path" not in json.dumps(reg.status("task(a)"))
    for body in ({"id": "task(nobody)"}, {"id": "api-batch-1"}, {"path": str(a_dir)}, {"id": str(a_dir)}):
        assert not open_folder(client, **body)["opened"]
    assert len(opened) == 2


def test_folder_missing_restricted_or_removed(tmp_path):
    reg, opened = lc.JobRegistry(), []
    job = reg.start("task(a)")
    missing = tmp_path / "gone"
    reg.set_output_dir(job, str(missing))
    answer = open_folder(client_for(reg, opened), id="task(a)")
    assert not answer["opened"] and "no longer exists" in answer["error"] and not missing.exists()
    missing.mkdir()
    answer = open_folder(client_for(reg, opened, hidden=True), id="task(a)")
    assert not answer["opened"] and "disabled" in answer["error"] and opened == []
    reg.forget_output_dir(str(missing))  # the job discarded its empty folder
    assert reg.status("task(a)")["folder"] is False and reg.output_dir("task(a)") is None


def test_run_establishes_the_resolved_folder_and_allows_pause(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch)
    reg, seen = h.mod.job_registry, []
    original = reg.allow_pause

    def allow(job, supported):
        seen.append((supported, reg.output_dir(job.id)))
        original(job, supported)

    monkeypatch.setattr(reg, "allow_pause", allow)
    h.run()
    assert seen == [(True, str(h.outdir))] and reg.output_dir("job") == str(h.outdir)  # kept after the job ended


# --------------------------------------------------------------------------- frontend controller (real deforum.js)

def test_pause_and_folder_frontend():
    if not shutil.which("node"):
        pytest.skip("node is not available")
    proc = subprocess.run(["node", str(REPO / "tests" / "deforum_action_harness.js")], capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    f = json.loads(proc.stdout)

    def action(pause):
        return {"button": "interrupt", "count": 1, "label": "Interrupt", "enabled": True, "generate": False, "pause": pause, "full": False}

    running_view = action(["Pause", True])
    assert f["preparing"] == action(["Pause", False]) and f["posts_preparing"] == 0
    assert f["running"] == f["resumed"] == running_view
    assert f["pause_clicked"] == f["pause_stale_poll"] == f["pausing"] == action(["Pausing…", False])  # immediate
    assert f["pause_posts"] == 1
    assert f["paused"] == f["resume_failed"] == action(["Resume", True])
    assert f["resume_clicked"] == action(["Resuming…", False])
    assert f["interrupt_over_pause"]["label"] == "Interrupting…" and f["posts_overtaken"] == ["pause", "interrupt"]
    assert f["after_old_pause_answer"] == f["stopping_from_pause"] == f["interrupt_while_paused"] == f["interrupt_over_pause"]
    assert f["next_paused"] == action(["Resume", True])
    assert f["after_interrupted_pause"] == {"button": None, "generate": True, "pause": None}
    assert f["fresh_job"] == action(["Pause", False])  # nothing inherited
    assert f["unsupported"] == {**action(None), "full": True} and f["posts_unsupported"] == 0
    assert f["settled_first"] == f["unsupported"] and f["settled_then_done"]["generate"] is True

    assert f["folder_none"] == [False, 0] and f["folder_new_job"] is False and f["folder_running"] is True
    assert f["folder_request"] == {"id": f["ids"]["a"]}
    assert f["folder_previous"] == [True, True] and f["folder_alerts"] == ["gone"]
    assert f["folder_after_empty_job"] == [False, True]

    # live timers: [Gradio elapsed text, Forge bar text, ...]; marks = [native hidden, ETA sweep held, stand-in present]
    live, plain = f["live"], [False, False, False]

    def shows(entry, elapsed, eta):
        return entry[0] == f"processing | {elapsed}.0/100.0s" and entry[1] == eta

    assert shows(live["running"], 38, "25% ETA: 114s") and live["running"][2] == plain      # native until really paused
    assert shows(live["pausing"], 40, "25% ETA: 120s")                                      # Pause click changes nothing
    assert shows(live["paused"], 40, "25% ETA: 120s") and live["paused"][2] == [True, True, True]
    assert shows(live["paused_later"], 40, "25% ETA: 120s")                                 # frozen 120 s later
    assert live["paused_later"][2:] == ["25% ETA: 120s", "translateX(-60%)", plain]         # title, sweep, other event
    assert shows(live["resumed"], 50, "50% ETA: 50s")                                       # 170 s wall, 120 s paused
    assert shows(live["second_pause"], 50, "50% ETA: 50s")
    assert shows(live["interrupted"], 54, "50% ETA: 54s")                                   # running again, no jump
    assert live["done_unsettled"] == "processing | 56.0/100.0s" and live["released"] == plain
    assert shows(live["next_job"], 10, "50% ETA: 10s") and live["next_job"][2] == plain     # late reply of the old job
    assert live["ended_while_paused"] == "processing | 30.0/100.0s" and live["removed_by_gradio"] == plain
