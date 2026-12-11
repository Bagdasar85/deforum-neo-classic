"""Initial and post-load visibility: pure callback tests, no Forge runtime required."""

import ast
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPERS = ROOT / "scripts" / "deforum_helpers"


@pytest.fixture(scope="session", autouse=True)
def start_server():
    return None


class Component:
    def __init__(self):
        self.value = ""
        self.visible = True
        self.events = []

    def change(self, fn=None, **kwargs):
        self.events.append((fn, kwargs))


class EventSink:
    def __init__(self):
        self.calls = []

    def load(self, **kwargs):
        self.calls.append(kwargs)

    def success(self, **kwargs):
        self.calls.append(kwargs)


@pytest.fixture
def ui():
    # Execute the real functions without importing Forge/model/video dependencies.
    tree = ast.parse((HELPERS / "gradio_funcs.py").read_text(encoding="utf-8"))
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    ns = {
        "gr": SimpleNamespace(update=lambda **kw: {"__type__": "update", **kw}),
        "gradio_f_interp_get_fps_and_fcount": lambda *args: None,
    }
    exec(compile(ast.Module(body=functions, type_ignores=[]), "<visibility>", "exec"), ns)
    components = defaultdict(Component)
    for name, value in {
        "animation_mode": "3D", "sampler": "Euler", "diffusion_cadence": 4,
        "depth_algorithm": "Midas", "hybrid_composite": "None", "hybrid_motion": "None",
        "hybrid_comp_mask_type": "None", "optical_flow_cadence": "None",
        "optical_flow_redo_generation": "None", "frame_interpolation_engine": "None",
        "seed_behavior": "iter", "noise_type": "perlin", "color_coherence": "None",
    }.items():
        components[name].value = value
    rules = ns["handle_change_functions"](components)
    return ns, components, rules


@pytest.mark.parametrize("mode,two,three", [
    ("2D", True, False), ("3D", False, True), ("Video Input", False, False),
    ("Interpolation", False, False), ("Wan Video", False, False),
])
def test_initial_mode_visibility_preserves_values(ui, mode, two, three):
    ns, c, rules = ui
    c["animation_mode"].value = mode
    before = {key: comp.value for key, comp in c.items()}
    ns["apply_initial_visibility"](rules)
    assert c["only_2d_motion_column"].visible is two
    assert c["only_3d_motion_column"].visible is three
    assert c["both_anim_mode_motion_params_column"].visible is (two or three)
    assert c["depth_warp_row_1"].visible is three
    assert c["depth_warp_extended_row"].visible is three
    assert c["depth_warp_fov_row"].visible is three
    assert c["depth_warp_msg_html"].visible is not three
    assert c["max_frames"].visible is (mode != "Video Input")
    assert c["diffusion_cadence"].visible is (mode not in ("Video Input", "Interpolation"))
    assert c["hybrid_settings_accord"].visible is (two or three)
    assert {key: comp.value for key, comp in c.items()} == before


def test_eta_schedule_requires_sampler_and_checkbox(ui):
    ns, c, rules = ui
    c["enable_ddim_eta_scheduling"].value = True
    c["enable_ancestral_eta_scheduling"].value = True
    for sampler, ddim, ancestral in [("Euler", False, False), ("Euler a", False, True), ("DDIM", True, False)]:
        c["sampler"].value = sampler
        ns["apply_initial_visibility"](rules)
        assert c["enable_ddim_eta_scheduling"].visible is ddim
        assert c["ddim_eta_schedule"].visible is ddim
        assert c["enable_ancestral_eta_scheduling"].visible is ancestral
        assert c["ancestral_eta_schedule"].visible is ancestral
    c["enable_ddim_eta_scheduling"].value = False
    ns["apply_initial_visibility"](rules)
    assert c["ddim_eta_schedule"].visible is False
    assert c["enable_ancestral_eta_scheduling"].value is True


def test_compound_rules_and_normal_change_callbacks_agree(ui):
    ns, c, rules = ui
    for mode, cadence, expected in [("3D", 4, True), ("3D", 1, False), ("Interpolation", 4, False)]:
        c["animation_mode"].value = mode
        c["diffusion_cadence"].value = cadence
        ns["apply_initial_visibility"](rules)
        assert c["optical_flow_cadence_row"].visible is expected
        for source in (c["animation_mode"], c["diffusion_cadence"]):
            fn, event = next((fn, kw) for fn, kw in source.events
                             if kw["outputs"] is c["optical_flow_cadence_row"])
            assert fn(*(comp.value for comp in event["inputs"]))["visible"] is expected
    c["animation_mode"].value = "Video Input"
    c["enable_perspective_flip"].value = True
    c["hybrid_composite"].value = "None"
    c["hybrid_comp_mask_type"].value = "Depth"
    c["hybrid_motion"].value = "None"
    c["hybrid_flow_consistency"].value = True
    ns["apply_initial_visibility"](rules)
    assert c["per_f_th_row"].visible is False
    assert c["hybrid_sch_accord"].visible is False
    assert c["hybrid_comp_mask_row"].visible is False
    assert c["hybrid_consistency_blur"].visible is False


def test_page_and_successful_load_refresh_use_current_values(ui):
    ns, c, rules = ui
    interface = EventSink()
    events = [EventSink() for _ in range(3)]
    error_dialog = Component()
    ns["wire_visibility_refresh"](interface, rules, events, error_dialog)
    assert len(interface.calls) == 1
    page = interface.calls[0]
    assert len(page["inputs"]) == len({id(x) for x in page["inputs"]})
    assert len(page["outputs"]) == len({id(x) for x in page["outputs"]})
    assert page["queue"] is False
    # Simulate Forge restoring 2D from ui-config after server-side startup used 3D.
    values = [comp.value for comp in page["inputs"]]
    values[page["inputs"].index(c["animation_mode"])] = "2D"
    page_updates = page["fn"](*values)
    by_output = dict(zip(page["outputs"], page_updates))
    assert by_output[c["only_2d_motion_column"]]["visible"] is True
    assert by_output[c["only_3d_motion_column"]]["visible"] is False
    assert all(set(update) <= {"__type__", "visible"} for update in page_updates)
    assert c["animation_mode"].value == "3D"
    for event in events:
        assert len(event.calls) == 1
        refresh = event.calls[0]
        assert refresh["inputs"] == [error_dialog] + page["inputs"]
        assert refresh["outputs"] == page["outputs"]
        # Same-mode load must refresh too, while a failed load leaves visibility untouched.
        assert refresh["fn"]("", *values) == page_updates
        assert refresh["fn"]("<dialog>error</dialog>", *values) == [
            {"__type__": "update"} for _ in page["outputs"]]


def test_invalid_legacy_selector_does_not_block_camera_visibility(ui):
    ns, c, rules = ui
    c["sampler"].value = None
    c["animation_mode"].value = "2D"
    ns["apply_initial_visibility"](rules)
    assert c["only_2d_motion_column"].visible is True
    assert c["only_3d_motion_column"].visible is False


def test_wiring_uses_loaded_values_and_all_three_settings_events():
    right = (HELPERS / "ui_right.py").read_text(encoding="utf-8")
    left = (HELPERS / "ui_left.py").read_text(encoding="utf-8")
    assert "initial_visibility_rules = handle_change_functions(locals())" in left
    assert "(load_all_event, paste_load_event, load_video_event), error_dialog)" in right
    assert right.index("settings_component_name_to_obj[key].value = value['value']") < right.index(
        "apply_initial_visibility(components['initial_visibility_rules'])")
    for name in ("gradio_funcs.py", "ui_left.py", "ui_right.py", "ui_elements.py"):
        compile((HELPERS / name).read_text(encoding="utf-8"), name, "exec")
