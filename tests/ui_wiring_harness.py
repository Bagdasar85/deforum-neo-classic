"""Subprocess harness for generation_report_ui_test.py: builds the real Deforum UI (on_ui_tabs) against stubbed Forge
modules (MagicMock) and a few Forge-only Gradio keyword shims, then prints wiring facts as JSON on the last stdout line.
This is NOT a Forge runtime: it verifies Gradio component/event wiring only."""
import sys, os, json, functools, importlib.abc, importlib.machinery, re as _re, inspect as _inspect, traceback
from unittest.mock import MagicMock
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts")]
STUB = ("rife", "film_interpolation", "deforum_extend", "modules", "lib_controlnet", "ldm_patched", "backend", "k_diffusion", "extensions_builtin")
EXTRA = os.environ.get("HARNESS_EXTRA_STUBS", "")
STUB = STUB + tuple(x for x in EXTRA.split(",") if x)


class _Finder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in STUB:
            return importlib.machinery.ModuleSpec(name, self, is_package=True)

    def create_module(self, spec):
        m = MagicMock(); m.__name__ = spec.name; m.__path__ = []; m.__spec__ = spec
        if spec.name == "modules.shared":
            m.opts.data = {}; m.opts.outdir_img2img_samples = "out"
        return m

    def exec_module(self, m):
        pass


sys.meta_path.insert(0, _Finder())

import gradio as gr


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
    result["close_deps"] = [[comps[o]["props"].get("elem_id") for o in d["outputs"]] for d in deps_for("deforum_close_video_btn")]
    result["report_slot_is_html"] = comps[by_elem["html_log_deforum"][0]]["type"]
except Exception:
    result["error"] = traceback.format_exc()
print("HARNESS_RESULT " + json.dumps(result))
