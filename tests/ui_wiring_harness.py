"""Subprocess harness for generation_report_ui_test.py: builds the real Deforum UI (on_ui_tabs) against stubbed Forge
modules (MagicMock) and a few Forge-only Gradio keyword shims, then prints wiring facts as JSON on the last stdout line.
This is NOT a Forge runtime: it verifies Gradio component/event wiring only."""
import sys, os, json, functools, importlib.abc, importlib.machinery, re as _re, inspect as _inspect, traceback
import tempfile
import asyncio
from pathlib import Path
from unittest.mock import MagicMock
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts")]
STUB = ("rife", "film_interpolation", "deforum_extend", "modules", "lib_controlnet", "ldm_patched", "backend", "k_diffusion", "extensions_builtin")
EXTRA = os.environ.get("HARNESS_EXTRA_STUBS", "")
STUB = STUB + tuple(x for x in EXTRA.split(",") if x)
WAN_SETTING = os.environ.get("HARNESS_WAN")
WAN_ENABLED = WAN_SETTING == "on"
WAN_STARTUP = os.environ.get("HARNESS_WAN_STARTUP") == "1"
blocked_imports = []
workspace = tempfile.TemporaryDirectory()
startup_file = Path(workspace.name) / "deforum_settings.txt"
if WAN_STARTUP:
    startup_file.write_text('{"animation_mode":"Wan Video","max_frames":77}', encoding="utf-8")


class UnexpectedOptionalImport(BaseException):
    pass


class FakeInitialModel:
    pass


class _Finder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path, target=None):
        if not WAN_ENABLED and (name.split(".")[:2] == ["deforum_helpers", "wan"]
                                or name.startswith("scripts.deforum_helpers.wan.")
                                or name == "scripts.deforum_helpers.wan"
                                or name.split(".")[0] in {"diffusers", "accelerate", "gdown"}):
            blocked_imports.append(name)
            raise UnexpectedOptionalImport(name)
        if name.split(".")[0] in STUB:
            return importlib.machinery.ModuleSpec(name, self, is_package=True)

    def create_module(self, spec):
        m = MagicMock(); m.__name__ = spec.name; m.__path__ = []; m.__spec__ = spec
        if spec.name == "modules.shared":
            m.opts.data = {}; m.opts.outdir_img2img_samples = "out"
            m.sd_model = FakeInitialModel()
            m.cmd_opts.hide_ui_dir_config = os.environ.get("HARNESS_HIDE_DIRS") == "1"
            if WAN_SETTING is not None:
                m.opts.data["deforum_enable_experimental_wan"] = WAN_ENABLED
        elif spec.name == "modules.paths_internal":
            m.script_path = workspace.name
        elif spec.name == "modules.sd_models":
            m.FakeInitialModel = FakeInitialModel
        return m

    def exec_module(self, m):
        pass


sys.meta_path.insert(0, _Finder())

import gradio as gr
import modules.paths_internal


def _tolerant(cls):  # Forge ships a patched Gradio that accepts extra keywords (open=, source=, ...); mimic by dropping them
    orig = cls.__init__

    @functools.wraps(orig)  # keep the signature: Gradio builds its config from it
    def init(self, *a, **k):
        while True:
            try:
                return orig(self, *a, **k)
            except TypeError as e:
                m = _re.search(r"unexpected keyword argument '(\w+)'", str(e))
                if not m or m.group(1) not in k:
                    raise
                k.pop(m.group(1))
    cls.__init__ = init


for _n in dir(gr):
    _c = getattr(gr, _n)
    if _inspect.isclass(_c) and "__init__" in _c.__dict__ and _n[0].isupper() and not _n.startswith("Blocks"):
        try:
            _tolerant(_c)
        except Exception:
            pass

_click = gr.Button.click


def _button_click(self, *a, _js=None, **k):  # Forge's "_js" keyword is Gradio's "js"
    if _js is not None:
        k["js"] = _js
    return _click(self, *a, **k)


gr.Button.click = _button_click

_Dependency = gr.events.Dependency


class _ForgeDependency(_Dependency):  # Forge also accepts "_js" on .then()
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        then = self.then
        self.then = lambda *ta, _js=None, **tk: then(*ta, **({**tk, "js": _js} if _js else tk))


gr.events.Dependency = _ForgeDependency

import scripts.deforum_helpers.ui_right as ur


def fake_output_panel(id_part, folder):  # same container shape as Forge's create_output_panel (see ui_right.py comment)
    with gr.Column(elem_id=f"{id_part}_results_panel"):
        with gr.Group(elem_id=f"{id_part}_gallery_container"):
            gallery = gr.Gallery(elem_id=f"{id_part}_gallery")
        with gr.Row(elem_id=f"image_buttons_{id_part}", elem_classes="image-buttons"):  # Forge's utility ToolButtons, same ids/order
            for eid, glyph in ((f"{id_part}_open_folder", "F"), (f"save_{id_part}", "S"), (f"save_zip_{id_part}", "Z"),
                               (f"{id_part}_send_to_img2img", "I"), (f"{id_part}_send_to_inpaint", "P"), (f"{id_part}_send_to_extras", "E")):
                gr.Button(glyph, elem_id=eid, elem_classes=["tool"])
        html_log = gr.HTML(elem_id=f"html_log_{id_part}")
        gen_info = gr.Textbox(visible=False)
    return SimpleNamespace(gallery=gallery, generation_info=gen_info, html_log=html_log)


_orig_setup = ur.setup_deforum_left_side_ui
ur_components = {}


def _capture_setup():
    out = _orig_setup()
    ur_components.update(out)
    return out


ur.setup_deforum_left_side_ui = _capture_setup
ur.create_output_panel = fake_output_panel
ur.wrap_gradio_call = lambda f: f
ur.wrap_gradio_gpu_call = lambda f, extra_outputs=None: f

result = {}
try:
    interface = ur.on_ui_tabs()[0][0]
    cfg = interface.get_config_file()
    comps = {c["id"]: c for c in cfg["components"]}
    by_elem = {}
    for c in cfg["components"]:
        eid = c["props"].get("elem_id")
        if eid:
            by_elem.setdefault(eid, []).append(c["id"])
    async_component = interface.blocks[by_elem["deforum_overview_async_png"][0]]
    assert async_component.do_not_save_to_config is True
    assert async_component.value is True  # missing Forge option defaults to ON
    result["async_png_excluded_from_ui_defaults"] = True
    info_component = interface.blocks[by_elem["deforum_show_info_checkbox"][0]]
    result["show_info_default"] = info_component.value
    result["show_info_excluded_from_ui_defaults"] = info_component.do_not_save_to_config is True
    result["duplicate_elem_ids"] = sorted(e for e, ids in by_elem.items() if len(ids) > 1)
    result["overview_settings_path_components"] = len(by_elem.get("deforum_overview_settings_path", []))
    result["settings_file_labels"] = sorted(c["props"].get("elem_id") or "" for c in cfg["components"] if c["props"].get("label") == "Settings File")
    result["report_slot_count"] = len(by_elem.get("html_log_deforum", []))
    path_id = by_elem["deforum_settings_path"][0]
    fns = {d["id"]: d for d in cfg["dependencies"]}

    def deps_for(elem_id):
        cid = by_elem[elem_id][0]
        return [d for d in cfg["dependencies"] if any(t[0] == cid for t in d["targets"])]

    gen = deps_for("deforum_generate")
    result["wan_enabled"] = WAN_ENABLED
    result["startup_animation_mode"] = ur_components["animation_mode"].value
    result["startup_max_frames"] = ur_components["max_frames"].value
    result["startup_rejected"] = interface.blocks[gen[0]["inputs"][1]].value
    result["startup_error"] = interface.blocks[by_elem["deforum_error_dialog"][0]].value
    result["startup_file"] = startup_file.read_text(encoding="utf-8") if WAN_STARTUP else None
    result["generate_output_count"] = [len(d["outputs"]) for d in gen]
    result["generate_output_elem_ids"] = [[comps[o]["props"].get("elem_id") for o in d["outputs"]] for d in gen][:1]
    result["generate_js"] = [d.get("js") for d in gen]
    for key, elem in (("save", "deforum_save_settings_btn"), ("load_all", "deforum_load_settings_btn"),
                      ("load_video", "deforum_load_video_settings_btn"), ("paste", "deforum_paste_load_btn")):
        ds = deps_for(elem)
        result[key + "_first_input_is_settings_path"] = [d["inputs"][0] == path_id for d in ds]
        result[key + "_outputs_contain_settings_path"] = [path_id in d["outputs"] for d in ds]
        result[key + "_outputs_contain_overview_path"] = [any(comps[o]["props"].get("elem_id") == "deforum_overview_settings_path" for o in d["outputs"]) for d in ds]
        result[key + "_io_counts"] = [[len(d["inputs"]), len(d["outputs"])] for d in ds]
    # Handler return arity == declared outputs (run the real handlers with the components' current values).
    result["handler_arity_ok"] = {}
    for key, elem in (("load_all", "deforum_load_settings_btn"), ("paste", "deforum_paste_load_btn"), ("load_video", "deforum_load_video_settings_btn")):
        d = deps_for(elem)[0]
        args = [interface.blocks[i].value for i in d["inputs"]]
        out = interface.fns[d["id"]].fn(*args)
        result["handler_arity_ok"][key] = len(list(out)) == len(d["outputs"])
    copy = deps_for("deforum_copy_report_btn")
    result["copy_dependencies"] = len(copy)
    result["copy_js_reads_report"] = [bool(d.get("js")) and "neo-report-copytext" in d["js"] and "clipboard" in d["js"] for d in copy]
    result["copy_js"] = copy[0].get("js") if copy else None
    result["copy_has_server_fn"] = [d.get("backend_fn") for d in copy]
    row = by_elem["image_buttons_deforum"][0]
    def find(node, cid):
        if node["id"] == cid:
            return node
        for ch in node.get("children", []):
            r = find(ch, cid)
            if r:
                return r
    for key, eid in (("main_tabs", "deforum_main_tabs"), ("advanced_tabs", "deforum_advanced_tabs")):
        node = find(cfg["layout"], by_elem[eid][0])
        result[key] = [comps[c["id"]]["props"].get("label") for c in node.get("children", [])]
    # ---- OVERVIEW-CONSOLIDATION-001 facts -------------------------------------------------------------------------
    from scripts.deforum_helpers.args import WanArgs, get_component_names, get_settings_component_names
    from scripts.deforum_helpers.wan_options import WAN_OPTION_KEY, wan_enabled
    from scripts.deforum_helpers import ui_settings
    ui_settings.on_ui_settings()
    option_index = next(i for i, call in enumerate(ur.opts.add_option.call_args_list) if call.args[0] == WAN_OPTION_KEY)
    option = ui_settings.OptionInfo.call_args_list[option_index]
    result["wan_registration"] = [option.args[0], option.args[1], option.kwargs["section"]]
    result["wan_option"] = wan_enabled()
    ur.opts.data[WAN_OPTION_KEY] = not WAN_ENABLED
    result["wan_option_after_edit"] = wan_enabled()
    if WAN_SETTING is None:
        del ur.opts.data[WAN_OPTION_KEY]
    else:
        ur.opts.data[WAN_OPTION_KEY] = WAN_ENABLED
    result["generate_inputs_ordered"] = gen[0]["inputs"][2:] == [ur_components[n]._id for n in get_component_names()]
    result["wan_fields_visible"] = [n for n in WanArgs() if ur_components[n].visible]
    wan_targets = {ur_components[n]._id for n in WanArgs()}
    result["wan_events"] = [d["id"] for d in cfg["dependencies"]
                            if any(cid in wan_targets or str(comps.get(cid, {}).get("props", {}).get("elem_id", "")).startswith("wan_")
                                   for cid, _ in d["targets"])]
    from scripts.deforum_helpers import ui_overview as uo
    def label_count(label):
        return sum(1 for c in cfg["components"] if c["props"].get("label") == label and c["type"] != "tabitem")
    result["label_counts"] = {l: label_count(l) for l in ("Sampler", "Scheduler", "Steps", "Width", "Height", "Seed", "Batch name",
                                                           "Restore faces", "Tiling", "Animation mode", "Max frames", "FPS", "Cadence")}
    result["generate_input_count"] = [len(d["inputs"]) for d in gen]
    result["component_names_count"] = len(get_component_names())
    result["settings_names_count"] = len(get_settings_component_names())
    result["mirror_api_removed"] = not any(hasattr(uo, n) for n in (
        "OVERVIEW_FIELDS", "mirror_components", "overview_updates_from", "update_value_of", "wire_overview_sync",
        "sync_initial_values", "fps_to_number", "number_to_canonical_fps", "fps_to_number_update", "normalize_fps_input"))
    result["canonical_overview_fields"] = list(uo.CANONICAL_OVERVIEW_FIELDS)
    result["load_all_outputs"] = [len(d["outputs"]) for d in deps_for("deforum_load_settings_btn")]
    result["canonical_overview_in_generate"] = {}
    for name in uo.CANONICAL_OVERVIEW_FIELDS:
        comp = ur_components[name]
        result["canonical_overview_in_generate"][name] = comp._id in gen[0]["inputs"] and comp._id in comps
    def path_labels(cid):
        out = []
        def walk(node, trail):
            if node["id"] == cid:
                out.append(trail)
                return True
            for ch in node.get("children", []):
                p = comps.get(node["id"])
                if walk(ch, trail + ([p["props"].get("label") or p["props"].get("elem_id") or p["type"]] if p else [])):
                    return True
            return False
        walk(cfg["layout"], [])
        return out[0] if out else None
    result["eta_paths"] = {n: path_labels(ur_components[n]._id) for n in ("enable_ddim_eta_scheduling", "ddim_eta_schedule", "enable_ancestral_eta_scheduling", "ancestral_eta_schedule")}
    result["extras_paths"] = {n: path_labels(ur_components[n]._id) for n in ("restore_faces", "tiling", "motion_preview_mode", "override_settings_with_file", "custom_settings_file", "resume_from_timestring", "resume_timestring")}
    ov_node = find(cfg["layout"], by_elem["deforum_overview_tab"][0])
    result["overview_child_ids"] = [comps[c["id"]]["props"].get("elem_id") or comps[c["id"]]["props"].get("label") or comps[c["id"]]["type"] for c in ov_node.get("children", [])]
    extras_comp = comps[by_elem["deforum_overview_extras"][0]]
    result["extras_open"] = extras_comp["props"].get("open")
    result["extras_label"] = extras_comp["props"].get("label")
    seed_row = None
    def find_parent(node, cid):
        for ch in node.get("children", []):
            if ch["id"] == cid:
                return node
            r = find_parent(ch, cid)
            if r:
                return r
    seed_group = find_parent(cfg["layout"], by_elem["deforum_overview_seed"][0])
    batch_group = find_parent(cfg["layout"], by_elem["deforum_overview_batch_name"][0])
    result["seed_batch_same_row"] = find_parent(cfg["layout"], seed_group["id"])["id"] == find_parent(cfg["layout"], batch_group["id"])["id"]
    result["seed_group_children"] = [comps[c["id"]]["props"].get("elem_id") for c in seed_group["children"]]
    result["batch_group_children"] = [comps[c["id"]]["props"].get("elem_id") for c in batch_group["children"]]
    # Mirror sync: only the four mirrored fields have .input callbacks on the Overview side.
    result["input_event_targets"] = sorted({comps[t[0]]["props"].get("elem_id") or "" for d in cfg["dependencies"] for t in d["targets"] if t[1] == "input"})
    rnd = deps_for("deforum_overview_seed_random")
    result["random_outputs"] = [[comps[o]["props"].get("elem_id") for o in d["outputs"]] for d in rnd]
    result["random_inputs"] = [len(d["inputs"]) for d in rnd]
    result["random_value"] = [interface.fns[d["id"]].fn() for d in rnd]
    app = deps_for("deforum_overview_append_timestring")
    result["append_io"] = [[[comps[i]["props"].get("elem_id") for i in d["inputs"]], [comps[o]["props"].get("elem_id") for o in d["outputs"]]] for d in app]
    fn = interface.fns[app[0]["id"]].fn
    result["append_results"] = [fn("MyAnimation"), fn("MyAnimation_{timestring}"), fn(""), fn(None), fn("a_{timestring}_x")]
    result["random_btn_tooltips"] = [comps[by_elem[e][0]]["props"].get("webui_tooltip") for e in ("deforum_overview_seed_random", "deforum_overview_append_timestring")]
    # ETA visibility handlers keep following the base Sampler / their enable checkbox.
    def targets_of(name, event="change"):
        cid = ur_components[name]._id
        return [d for d in cfg["dependencies"] if any(t[0] == cid and t[1] == event for t in d["targets"])]
    ids_by_comp = {c._id: n for n, c in ur_components.items() if hasattr(c, "_id")}
    result["eta_handlers"] = {n: sorted(sorted(ids_by_comp.get(o, str(o)) for o in d["outputs"]) for d in targets_of(src)) for n, src in
                              (("sampler", "sampler"), ("ddim", "enable_ddim_eta_scheduling"), ("anc", "enable_ancestral_eta_scheduling"))}
    sampler_outs = [ids_by_comp.get(o) for d in targets_of("sampler") for o in d["outputs"]]
    result["sampler_change_outputs"] = sampler_outs
    # Failed load leaves every output untouched (gr.update() without a value) and reports the error dialog.
    bad = deps_for("deforum_load_settings_btn")[0]
    bad_args = [interface.blocks[i].value for i in bad["inputs"]]
    bad_args[0] = os.path.join(ROOT, "definitely", "missing", "settings.txt")
    bad_out = list(interface.fns[bad["id"]].fn(*bad_args))
    result["failed_load_untouched"] = all(isinstance(o, dict) and "value" not in o for o in bad_out[:-1])
    result["failed_load_error_shown"] = bool(bad_out[-1]) and isinstance(bad_out[-1], str)
    result["failed_load_len"] = len(bad_out) == len(bad["outputs"])
    # ---- OVERVIEW-CANONICAL-001 facts -----------------------------------------------------------------------------
    import tempfile
    from scripts.deforum_helpers import args as dargs
    from scripts.deforum_helpers import settings as dsettings
    ov_names = ("animation_mode", "max_frames", "fps", "diffusion_cadence")
    result["canonical_elem_ids"] = {n: by_elem.get("deforum_overview_" + n, []) == [ur_components[n]._id] for n in ov_names}
    result["canonical_paths"] = {n: path_labels(ur_components[n]._id) for n in ov_names + ("border",)}
    keyframes_labels = set()
    kf_node = next(c for c in find(cfg["layout"], by_elem["deforum_main_tabs"][0])["children"] if comps[c["id"]]["props"].get("label") == "Keyframes")
    def collect(node):
        for ch in node.get("children", []):
            keyframes_labels.add(comps[ch["id"]]["props"].get("label"))
            collect(ch)
    collect(kf_node)
    result["keyframes_has_base_params"] = sorted(l for l in ("Animation mode", "Max frames", "Cadence", "FPS") if l in keyframes_labels)
    output_labels = set()
    out_node = next(c for c in find(cfg["layout"], by_elem["deforum_main_tabs"][0])["children"] if comps[c["id"]]["props"].get("label") == "Output")
    def collect_out(node):
        for ch in node.get("children", []):
            output_labels.add(comps[ch["id"]]["props"].get("label"))
            collect_out(ch)
    collect_out(out_node)
    result["output_has_fps"] = "FPS" in output_labels
    border = comps[ur_components["border"]._id]
    result["border"] = {"type": border["type"], "choices": [c[0] if isinstance(c, list) else c for c in border["props"]["choices"]],
                        "value": border["props"]["value"], "label": border["props"]["label"]}
    fpsp = comps[ur_components["fps"]._id]
    result["fps_component"] = {"type": fpsp["type"], "precision": fpsp["props"].get("precision"), "min": fpsp["props"].get("minimum"),
                               "max": fpsp["props"].get("maximum"), "value": fpsp["props"].get("value"), "label": fpsp["props"].get("label")}
    result["am_component"] = {"type": comps[ur_components["animation_mode"]._id]["type"],
                              "choices": [c[0] for c in comps[ur_components["animation_mode"]._id]["props"]["choices"]],
                              "value": comps[ur_components["animation_mode"]._id]["props"]["value"]}
    result["mf_cad_values"] = [comps[ur_components[n]._id]["props"].get("value") for n in ("max_frames", "diffusion_cadence")]
    # No dependency may reference a missing component or list the same output twice; nothing targets the old mirrors.
    # (Forge's FormRow/FormColumn are MagicMocks in this harness: only real integer block ids are checked.)
    refs = lambda d: [i for i in d["inputs"] + d["outputs"] + [t[0] for t in d["targets"]] if isinstance(i, int)]
    known_ids = set(interface.blocks) | {interface._id}
    result["dangling_refs"] = [d["id"] for d in cfg["dependencies"] if any(i not in known_ids for i in refs(d))]
    result["duplicate_outputs"] = [d["id"] for d in cfg["dependencies"] if len(d["outputs"]) != len(set(d["outputs"]))]
    result["fps_in_outputs"] = {k: [d["outputs"].count(ur_components["fps"]._id) for d in deps_for(e)] for k, e in
                                (("load_all", "deforum_load_settings_btn"), ("load_video", "deforum_load_video_settings_btn"), ("paste", "deforum_paste_load_btn"))}
    result["load_video_io"] = [[len(d["inputs"]), len(d["outputs"])] for d in deps_for("deforum_load_video_settings_btn")]
    result["video_names_count"] = len(list(dargs.DeforumOutputArgs().keys()))
    result["fps_in_generate_inputs"] = gen[0]["inputs"].count(ur_components["fps"]._id)
    # FPS submit normalization (the only Overview FPS callback)
    fps_deps = [d for d in cfg["dependencies"] if any(t[0] == ur_components["fps"]._id for t in d["targets"])]
    result["fps_events"] = sorted((t[1], comps[o]["props"].get("label")) for d in fps_deps for t in d["targets"] for o in d["outputs"] if t[0] == ur_components["fps"]._id)
    sub = [d for d in fps_deps if any(t[1] == "submit" for t in d["targets"])]
    result["fps_submit_io"] = [[d["inputs"] == [ur_components["fps"]._id], d["outputs"] == [ur_components["fps"]._id]] for d in sub]
    result["fps_submit_values"] = [interface.fns[sub[0]["id"]].fn(v) for v in ("", None, 0, 999, 24.6, "abc", 30)]
    result["normalize_fps"] = [dargs.normalize_fps(v) for v in (None, "", "x", float("nan"), float("inf"), -5, 0, 1, 24.0, 239.6, 300)]
    result["normalize_fps_fallback"] = [dargs.normalize_fps(None, 24), dargs.normalize_fps("x", "bad"), dargs.normalize_fps(5, 24)]
    # Consumers of the canonical FPS: Frame Interpolation (pics) and Frames to Video; Wan receives all component values.
    fps_cid = ur_components["fps"]._id
    result["fps_consumers"] = sorted(getattr(interface.fns[d["id"]].fn, "__name__", "?") for d in cfg["dependencies"] if fps_cid in d["inputs"] and d["id"] not in [x["id"] for x in gen])
    result["fps_consumers_stable"] = all(getattr(interface.fns[d["id"]].fn, "__name__", "?") != "?" for d in cfg["dependencies"] if fps_cid in d["inputs"])
    wan = [d for d in cfg["dependencies"] if getattr(interface.fns[d["id"]].fn, "__name__", "") == "wan_generate_wrapper"]
    result["wan_inputs_canonical"] = [[ur_components[n]._id in d["inputs"] for n in ov_names] for d in wan]
    # Mode-dependent visibility: run every handler bound to Animation mode with each mode and record the visibility.
    am_id = ur_components["animation_mode"]._id
    am_deps = [d for d in cfg["dependencies"] if any(t[0] == am_id and t[1] == "change" for t in d["targets"])]
    result["am_dep_outputs_exist"] = all(o in interface.blocks for d in am_deps for o in d["outputs"] if isinstance(o, int))
    vis = {}
    names_by_id = {c._id: n for n, c in ur_components.items() if hasattr(c, "_id")}
    result["am_unnamed_outputs"] = sorted({str(o) for d in am_deps for o in d["outputs"] if o not in names_by_id})
    for mode, _ in ur_components["animation_mode"].choices:
        vis[mode] = {}
        for d in am_deps:
            vals = [mode if i == am_id else interface.blocks[i].value for i in d["inputs"]]
            out = interface.fns[d["id"]].fn(*vals)
            out = out if isinstance(out, (list, tuple)) else [out]
            for o, u in zip(d["outputs"], out):
                if isinstance(u, dict) and "visible" in u:
                    vis[mode].setdefault(names_by_id.get(o, str(o)), []).append(u["visible"])
    result["mode_visibility"] = {m: {n: v for n, v in d.items() if n in ("max_frames", "diffusion_cadence", "only_3d_motion_column", "only_2d_motion_column", "guided_images_accord")} for m, d in vis.items()}
    result["border_always_visible"] = all(n != "border" for d in vis.values() for n in d)
    result["am_load_outputs"] = {k: [d["outputs"].count(am_id) for d in deps_for(e)] for k, e in
                                 (("load_all", "deforum_load_settings_btn"), ("paste", "deforum_paste_load_btn"))}
    # Settings round trip + legacy FPS values through every loader (real handlers / real loader functions).
    tmp = workspace.name
    def settings_file(name, payload):
        # Baseline loader quirk (not part of this PATCH): files lacking these keys (and prompts) hit a pre-existing error.
        payload = dict({"noise_type": "perlin", "reroll_blank_frames": "ignore", "prompts": {"0": "a"}}, **payload)
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        return path
    def run_handler(elem, path, field):
        d = deps_for(elem)[0]
        args = [interface.blocks[i].value for i in d["inputs"]]
        args[0] = path
        out = list(interface.fns[d["id"]].fn(*args))
        idx = [i for i, o in enumerate(d["outputs"]) if o == ur_components[field]._id]
        return out[idx[0]] if idx else "<not an output>"
    fps_cases = {"float": 24.0, "high": 300, "zero": 0, "none": None, "text": "abc", "legacy30": 30, "str": "48"}
    result["fps_loaded"] = {}
    for label, val in fps_cases.items():
        path = settings_file(label + ".txt", {"fps": val, "animation_mode": "3D", "max_frames": 77, "diffusion_cadence": 4, "border": "wrap"})
        fps_row = {}
        for key, elem in (("load_all", "deforum_load_settings_btn"), ("paste", "deforum_paste_load_btn"), ("load_video", "deforum_load_video_settings_btn")):
            fps_row[key] = run_handler(elem, path, "fps")
        startup = dsettings.load_all_settings(path, *[interface.blocks[i].value for i in deps_for("deforum_load_settings_btn")[0]["inputs"][1:]], ui_launch=True)[0]
        fps_row["startup"] = startup["fps"]["value"]
        result["fps_loaded"][label] = fps_row
    result["fps_missing_key"] = {k: run_handler(e, settings_file("nofps.txt", {"max_frames": 5}), "fps") for k, e in
                                 (("load_all", "deforum_load_settings_btn"), ("load_video", "deforum_load_video_settings_btn"))}
    full = settings_file("full.txt", {"animation_mode": "3D", "max_frames": 77, "diffusion_cadence": 4, "fps": 25, "border": "wrap"})
    result["roundtrip_values"] = {n: run_handler("deforum_load_settings_btn", full, n) for n in ov_names + ("border",)}
    result["video_roundtrip_fps"] = run_handler("deforum_load_video_settings_btn", full, "fps")
    # Failed load keeps FPS untouched (no value), for Load All / Paste / Load Video.
    missing = os.path.join(tmp, "missing.txt")
    result["failed_fps"] = {k: run_handler(e, missing, "fps") for k, e in
                            (("load_all", "deforum_load_settings_btn"), ("paste", "deforum_paste_load_btn"), ("load_video", "deforum_load_video_settings_btn"))}
    # Save Settings serializes the canonical components under the unchanged JSON keys.
    save_d = deps_for("deforum_save_settings_btn")[0]
    result["save_inputs_contain"] = [ur_components[n]._id in save_d["inputs"] for n in ov_names + ("border",)]
    legacy = Path(tmp) / "legacy_wan.txt"
    legacy.write_text(json.dumps({"animation_mode": "3D", "wan_seed": 473, "wan_qwen_model": "legacy-model",
                                  "wan_fixed_strength": 0.42, "wan_auto_download": False}), encoding="utf-8")
    loaded = deps_for("deforum_load_settings_btn")[0]
    save_values = dict(zip(loaded["outputs"], interface.fns[loaded["id"]].fn(
        str(legacy), *[interface.blocks[i].value for i in loaded["inputs"][1:]])))
    saved = os.path.join(tmp, "saved.json")
    interface.fns[save_d["id"]].fn(saved, *[
        interface.blocks[i].preprocess(interface.blocks[i].postprocess(save_values[i]))
        if not WAN_ENABLED and i in wan_targets else save_values.get(i, interface.blocks[i].value)
        for i in save_d["inputs"][1:]])
    with open(saved, encoding="utf-8") as file:
        saved_data = json.load(file)
    result["wan_roundtrip"] = {n: saved_data[n] for n in ("wan_seed", "wan_qwen_model", "wan_fixed_strength", "wan_auto_download")}
    result["option_in_json"] = WAN_OPTION_KEY in saved_data or WAN_OPTION_KEY in get_component_names()
    wan_path = settings_file("wan.txt", {"animation_mode": "Wan Video", "fps": 21})
    result["wan_loads"] = {}
    for elem in ("deforum_load_settings_btn", "deforum_paste_load_btn", "deforum_load_video_settings_btn"):
        event = deps_for(elem)[0]
        values = interface.fns[event["id"]].fn(wan_path, *[interface.blocks[i].value for i in event["inputs"][1:]])
        result["wan_loads"][elem] = [all(value == gr.update() for value in values[:-1]), values[-1]]
    result["startup_unblock"] = [[interface.fns[d["id"]].fn(error) for error in ("", "invalid settings")]
                                 for d in cfg["dependencies"] if d["outputs"] == [gen[0]["inputs"][1]]]
    if not WAN_ENABLED:
        from modules.processing import StableDiffusionProcessingImg2Img
        from modules.sd_models import forge_model_reload
        from scripts import deforum_api

        output_root = Path(tmp) / "rejected_outputs"
        ur.opts.outdir_samples = str(output_root)
        tracker = deforum_api.JobStatusTracker()
        for label in ("direct", "file", "startup") if WAN_STARTUP else ("direct", "file"):
            batch_id, (job_id,) = deforum_api.make_ids(1)
            tracker.accept_job(batch_id, job_id, {}, None)
            values = {name: ur_components[name].value for name in get_component_names()}
            if label == "direct":
                values["animation_mode"] = "Wan Video"
            elif label == "file":
                values.update(override_settings_with_file=True, custom_settings_file=[SimpleNamespace(name=wan_path)])
            rejected = result["startup_rejected"] if label == "startup" else False
            report = interface.fns[gen[0]["id"]].fn(batch_id, rejected, *values.values())[-1]
            job = tracker.statuses[job_id]
            result[label + "_generation"] = [job.status.value, job.message, job.outdir, report]

        batch_id, job_ids = deforum_api.make_ids(2)
        for job_id in job_ids:
            tracker.accept_job(batch_id, job_id, {}, None)
        deforum_api.run_deforum_batch(batch_id, job_ids, [SimpleNamespace(name=wan_path)] * 2, {WAN_OPTION_KEY: True})
        result["api_generation"] = [[tracker.statuses[job_id].status.value, tracker.statuses[job_id].message,
                                     tracker.statuses[job_id].outdir] for job_id in job_ids]
        app = deforum_api.FastAPI()
        deforum_api.deforum_simple_api(interface, app)
        simple_run = next(route.endpoint for route in app.routes if route.path == "/deforum/run")
        response = asyncio.run(simple_run('{"animation_mode":"Wan Video"}'))
        result["simple_api_generation"] = [response.status_code, json.loads(response.body)["detail"]]
        result["rejected_generation_side_effects"] = [output_root.exists(), forge_model_reload.called,
                                                      StableDiffusionProcessingImg2Img.called]
    result["blocked_imports"] = blocked_imports
    row_node = find(cfg["layout"], row)
    result["toolbar_children"] = [comps[c["id"]]["props"].get("elem_id") for c in row_node.get("children", [])]
    result["toolbar_count"] = len(by_elem["image_buttons_deforum"])
    result["video_controls_row_present"] = "deforum_video_controls" in by_elem
    result["toolbar_buttons"] = {comps[c["id"]]["props"].get("elem_id"): {
        "value": comps[c["id"]]["props"].get("value"), "visible": comps[c["id"]]["props"].get("visible", True),
        "tooltip": comps[c["id"]]["props"].get("webui_tooltip")} for c in row_node.get("children", [])}
    result["icon_style_html"] = comps[by_elem["deforum_toolbar_icon_style"][0]]["props"].get("value")
    result["show_deps"] = [[comps[o]["props"].get("elem_id") for o in d["outputs"]] for d in deps_for("deforum_show_video_btn")]
    result["update_deps"] = [[comps[o]["props"].get("elem_id") for o in d["outputs"]] for d in deps_for("deforum_update_video_btn")]
    video_ids = ["deforum_video_area", "deforum_close_video_btn", "deforum_update_video_btn", "deforum_show_video_btn"]
    result["video_close_after_generate"] = [d.get("trigger_after") is not None and not d["inputs"] for d in cfg["dependencies"]
                                            if [comps.get(o, {}).get("props", {}).get("elem_id") for o in d["outputs"]] == video_ids
                                            and any(t[1] == "then" for t in d["targets"])]
    result["close_deps"] = [[comps[o]["props"].get("elem_id") for o in d["outputs"]] for d in deps_for("deforum_close_video_btn")]
    result["report_slot_is_html"] = comps[by_elem["html_log_deforum"][0]]["type"]
except Exception:
    result["error"] = traceback.format_exc()
print("HARNESS_RESULT " + json.dumps(result))
