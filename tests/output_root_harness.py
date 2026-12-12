"""Subprocess harness for output_root_test.py. Builds the real Deforum UI through ui_wiring_harness.py (stubbed Forge) and
drives the real loaders, preview callbacks, process_args() and run_deforum on temporary directories. Not a Forge runtime."""
import json
import os
import runpy
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

g = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui_wiring_harness.py"))
result = {}
try:
    interface, cfg, comps, by_elem, ur, c = (g[k] for k in ("interface", "cfg", "comps", "by_elem", "ur", "ur_components"))
    deps_for, find, path_labels = g["deps_for"], g["find"], g["path_labels"]
    from scripts.deforum_helpers import args as dargs, settings as dsettings, ui_output
    from scripts.deforum_helpers.args import get_component_names
    from modules import util

    if os.environ.get("HARNESS_HIDE_DIRS") == "1":  # --hide-ui-dir-config: no path reaches the browser
        preview = [d for d in cfg["dependencies"] if c["overview"]["output_dir"]._id in d["outputs"]]
        shown = [e for e in ("deforum_output_root", "deforum_output_root_row", "deforum_output_root_browse",
                             "deforum_output_root_clear", "deforum_output_dir_block", "deforum_overview_output_dir",
                             "deforum_overview_copy_output_dir", "deforum_overview_open_output_dir")
                 if any(comps[i]["props"].get("visible", True) for i in by_elem.get(e, []))]
        result["hidden"] = {"shown": shown, "preview_events": len(preview), "placeholder": c["shifter_output_root"].placeholder,
                            "still_a_setting": c["shifter_output_root"]._id in deps_for("deforum_generate")[0]["inputs"]}
        print("OUTPUT_ROOT_RESULT " + json.dumps(result))
        sys.exit(0)

    dargs.get_fixed_seed = lambda seed: 123 if seed == -1 else seed
    tmp = Path(g["workspace"].name) / "output root ü"  # spaces and Unicode on purpose
    tmp.mkdir()
    default_root, custom, other = tmp / "forge default", tmp / "custom Ünicode root", tmp / "other"
    ur.opts.outdir_samples = str(default_root)
    ur.opts.outdir_img2img_samples = str(tmp / "img2img")

    def tree():
        return sorted(str(p.relative_to(tmp)) for p in tmp.rglob("*"))

    def write(name, payload):
        payload = dict({"noise_type": "perlin", "reroll_blank_frames": "ignore", "prompts": {"0": "a"},
                        "animation_mode": "2D"}, **payload)
        path = tmp / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return str(path)

    # ---- component ------------------------------------------------------------------------------------------------
    root_c = c["shifter_output_root"]
    out_dir = c["overview"]["output_dir"]
    result["component"] = {"elem": by_elem["deforum_output_root"] == [root_c._id], "value": root_c.value,
                           "placeholder_is_default": root_c.placeholder, "not_in_ui_config": root_c.do_not_save_to_config,
                           "path": path_labels(root_c._id), "preview_readonly": out_dir.interactive is False,
                           "preview_path": path_labels(out_dir._id)}
    result["component"]["placeholder_is_default"] = bool(root_c.placeholder) and root_c.value == ""
    gen = deps_for("deforum_generate")[0]
    save = deps_for("deforum_save_settings_btn")[0]
    loads = {k: deps_for(e)[0] for k, e in (("load_all", "deforum_load_settings_btn"), ("paste", "deforum_paste_load_btn"),
                                            ("load_video", "deforum_load_video_settings_btn"))}
    result["wiring"] = {"generate": gen["inputs"].count(root_c._id), "save": root_c._id in save["inputs"],
                        "generate_outputs": len(gen["outputs"]),
                        "loads": {k: d["outputs"].count(root_c._id) for k, d in loads.items()},
                        "preview_is_input_of": [d["id"] for d in cfg["dependencies"] if out_dir._id in d["inputs"]]}

    # ---- settings -------------------------------------------------------------------------------------------------
    def load(kind, path, current="PREVIOUS"):
        d = loads[kind]
        values = [interface.blocks[i].value for i in d["inputs"]]
        values[0] = path
        if root_c._id in d["inputs"]:
            values[d["inputs"].index(root_c._id)] = current
        out = list(interface.fns[d["id"]].fn(*values))
        if root_c._id not in d["outputs"]:
            return "<not an output>"
        value = out[d["outputs"].index(root_c._id)]
        return value if not isinstance(value, dict) else value.get("value", "<untouched>")

    with_root = write("with.txt", {"shifter_output_root": str(custom)})
    no_key = write("nokey.txt", {})
    empty = write("empty.txt", {"shifter_output_root": ""})
    null = write("null.txt", {"shifter_output_root": None})
    result["loads"] = {kind: {"with": load(kind, with_root) == str(custom), "nokey": load(kind, no_key),
                              "empty": load(kind, empty), "null": load(kind, null),
                              "failed": load(kind, str(tmp / "missing.txt"))} for kind in ("load_all", "paste")}
    result["loads"]["video"] = load("load_video", with_root)

    def startup(path):
        values = [interface.blocks[i].value for i in loads["load_all"]["inputs"][1:]]
        values[loads["load_all"]["inputs"].index(root_c._id) - 1] = "PREVIOUS"
        return dsettings.load_all_settings(path, *values, ui_launch=True)[0]["shifter_output_root"]["value"]
    result["startup"] = [startup(with_root) == str(custom), startup(no_key)]

    def save_as(name, value):
        values = [interface.blocks[i].value for i in save["inputs"]]
        target = str(tmp / name)
        values[0] = target
        for i, cid in enumerate(save["inputs"]):
            if cid == root_c._id:
                values[i] = value
        interface.fns[save["id"]].fn(*values)
        return json.loads(Path(target).read_text(encoding="utf-8"))
    saved = save_as("saved.json", f'  "{custom}"  ')
    result["save"] = [saved["shifter_output_root"] == str(custom), save_as("saved_default.json", "")["shifter_output_root"]]
    result["save_roundtrip"] = load("load_all", str(tmp / "saved.json")) == str(custom)

    # ---- preview --------------------------------------------------------------------------------------------------
    preview = next(d for d in cfg["dependencies"] if d["outputs"][:1] == [out_dir._id])
    names = list(ui_output.PREVIEW_INPUTS)
    assert preview["inputs"] == [c[n]._id for n in names]

    def look(**changes):
        values = {n: c[n].value for n in names}
        values.update({"shifter_output_root": "", "batch_name": "Landscape_Test", "override_settings_with_file": False,
                       "resume_from_timestring": False, "animation_prompts": '{"0": "a cat"}', "seed": -1, "W": 640}, **changes)
        path_update, note, placeholder = interface.fns[preview["id"]].fn(*[values[n] for n in names])
        return [path_update["value"], note, placeholder.get("placeholder"), "value" in placeholder]

    before = tree()
    result["preview"] = {
        "default": look(), "custom": look(shifter_output_root=f'"{custom}"'),
        "dynamic": look(shifter_output_root=str(custom), batch_name="Deforum_{timestring}"),
        "known": look(batch_name="s_{w}_{seed}", seed=7),
        "random_seed": look(batch_name="s_{seed}"),
        "resume": look(batch_name="D_{timestring}", resume_from_timestring=True, resume_timestring="20200101000000"),
        "other_setting": look(batch_name="c_{cfg_scale_schedule}_{nonsense}"),
        "relative": look(shifter_output_root="relative\\root"),
        "batch_mode": look(override_settings_with_file=True),
    }
    result["preview_creates_nothing"] = tree() == before

    # ---- open -----------------------------------------------------------------------------------------------------
    opened = []
    util.open_folder = opened.append
    warnings = []
    ui_output.gr.Warning = warnings.append

    def click_open(client="127.0.0.1", host="127.0.0.1:7860", **changes):
        values = {n: c[n].value for n in names}
        values.update({"shifter_output_root": str(tmp), "batch_name": "there", "override_settings_with_file": False,
                       "resume_from_timestring": False}, **changes)
        ui_output.open_destination(SimpleNamespace(client=SimpleNamespace(host=client), headers={"host": host}),
                                   *[values[n] for n in names])
    click_open()                                   # missing folder: explained, nothing created
    missing_created = (tmp / "there").exists()
    (tmp / "there").mkdir()
    click_open(client="192.168.1.5")               # remote browser
    click_open(host="evil.example")                # DNS rebinding / proxy
    click_open(batch_name="x_{timestring}")        # not final
    click_open()
    result["open"] = {"opened": [os.path.relpath(p, tmp) for p in opened], "warnings": len(warnings),
                      "created_missing": missing_created}
    (tmp / "there").rmdir()

    # ---- generation routing (real process_args) -------------------------------------------------------------------
    def ui_values(**changes):
        values = {n: c[n].value for n in get_component_names()}
        values.update({"animation_mode": "2D", "batch_name": "Run_{timestring}", "shifter_output_root": "",
                       "override_settings_with_file": False, "custom_settings_file": None,
                       "outpath_samples": ur.opts.outdir_samples}, **changes)
        return values

    def run(values, index=0):
        out = dargs.process_args(dict(values), index)
        return out[0], out[1], out[2]

    def rel(path):
        return os.path.relpath(path, tmp).replace("\\", "/")

    routed = {}
    _, root, args = run(ui_values())
    routed["default"] = [rel(args.outdir).replace(root.timestring, "TS"), args.shifter_output_root]
    _, root, args = run(ui_values(shifter_output_root=f'"{custom}"'))
    routed["custom"] = [rel(args.outdir).replace(root.timestring, "TS"), args.shifter_output_root == str(custom),
                        root.output_ownership.created]
    snapshot = tmp / "snapshot.txt"
    dsettings.sh.sd_model = SimpleNamespace(sd_checkpoint_info=SimpleNamespace(name="m", hash="h"))
    dsettings.save_settings_from_animation_run(args, *[SimpleNamespace() for _ in range(6)], SimpleNamespace(), root,
                                               str(snapshot))
    data = json.loads(snapshot.read_text(encoding="utf-8"))
    routed["snapshot"] = [data["shifter_output_root"] == str(custom), data["batch_name"]]
    _, root, args = run(ui_values())  # cleared again
    routed["after_reset"] = rel(args.outdir).startswith("forge default/")
    _, root, args = run(ui_values(shifter_output_root=str(custom), batch_name="Landscape_Test"))
    shown = look(shifter_output_root=str(custom))[0]
    routed["preview_matches_actual"] = shown == args.outdir

    blocker = tmp / "a_file"
    blocker.write_text("x")
    before = tree()
    routed["invalid"] = {}
    for label, value in (("relative", "relative\\root"), ("file", str(blocker)), ("type", "123")):
        try:
            run(ui_values(shifter_output_root=value))
            routed["invalid"][label] = "accepted"
        except Exception as exc:
            routed["invalid"][label] = type(exc).__name__
    routed["invalid_creates_nothing"] = tree() == before

    # ---- batch / override-with-file -------------------------------------------------------------------------------
    files = [write("a.json", {"shifter_output_root": str(custom), "batch_name": "A"}),
             write("b.json", {"batch_name": "B"}),
             write("c.json", {"shifter_output_root": str(other), "batch_name": "C"})]
    broken = tmp / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    ui_root = tmp / "ui root"
    values = ui_values(override_settings_with_file=True, shifter_output_root=str(ui_root), batch_name="UI",
                       custom_settings_file=[SimpleNamespace(name=f) for f in files + [str(broken), str(tmp / "gone.json")]])
    routed["batch"] = []
    for index in range(5):
        ok, root, args = run(values, index)
        routed["batch"].append([ok, rel(args.outdir)])
        if ok is False:
            routed["ui_root_after_broken"] = ui_root.exists()
    routed["webui_unchanged"] = values["shifter_output_root"] == str(ui_root) and root_c.value == ""

    from scripts import deforum_api
    routed["headless_default"] = deforum_api.get_default_value("shifter_output_root")
    result["routed"] = routed

    # ---- run_deforum: invalid custom root is reported, never redirected -------------------------------------------
    batch_id, (job_id,) = deforum_api.make_ids(1)
    tracker = deforum_api.JobStatusTracker()
    tracker.accept_job(batch_id, job_id, {}, None)
    values = {n: c[n].value for n in get_component_names()}
    values.update(animation_mode="2D", shifter_output_root="relative\\bad", batch_name="never")
    before = tree()
    out = interface.fns[gen["id"]].fn(batch_id, False, *values.values())
    job = tracker.statuses[job_id]
    result["run_invalid"] = {"report": "must be an absolute path" in out[-1], "status": job.status.value,
                             "message": job.message, "created": tree() != before}
except Exception:
    result["error"] = traceback.format_exc()
print("OUTPUT_ROOT_RESULT " + json.dumps(result))
