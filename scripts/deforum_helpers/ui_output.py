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

"""Output Root (Output tab) and the resolved Output Directory (Overview).

The Output Root textbox is the component of the ``shifter_output_root`` setting: the only value of the WebUI context,
consumed by Generate, Save Settings and the loaders like every other setting. The Overview shows what it resolves to
and is never an input of anything. The actual folder of a running / finished job comes from the job status
(javascript/deforum.js), not from these fields.
"""

import html
import json
import os

import gradio as gr
from modules.shared import cmd_opts, opts

from . import folder_picker
from .args import DeforumArgs, DeforumAnimArgs, DeforumOutputArgs, ParseqArgs, RootArgs, normalize_fps
from .output_destination import OUTPUT_ROOT_KEY, OutputRootError, default_output_root, plan_destination

# Settings that can appear in a Batch name and whose component value is exactly what the generation substitutes.
# Every other placeholder of a generation is shown unresolved in the preview.
PREVIEW_VALUE_FIELDS = ('W', 'H', 'seed', 'sampler', 'scheduler', 'steps', 'max_frames', 'fps', 'animation_mode',
                        'diffusion_cadence')
PREVIEW_INPUTS = (OUTPUT_ROOT_KEY, 'batch_name', 'override_settings_with_file', 'resume_from_timestring',
                  'resume_timestring', 'animation_prompts') + PREVIEW_VALUE_FIELDS

BATCH_MODE_NOTE = "Batch mode is on: each settings file sets its own Output Root and Batch name."


def directories_hidden():
    return bool(getattr(cmd_opts, 'hide_ui_dir_config', False))


def server_allows_local_actions():
    """Dialogs and file manager windows open on the server: never on a server that is exposed to other machines."""
    return not directories_hidden() and not bool(getattr(cmd_opts, 'webui_is_non_local', False) is True)


def absolute_default_root():
    try:
        return os.path.realpath(os.path.join(os.getcwd(), default_output_root(opts)))
    except Exception:  # Forge options are not readable: an empty placeholder, never a made-up path
        return ""


def _generation_names():
    names = set()
    for defs in (DeforumArgs, DeforumAnimArgs, DeforumOutputArgs, ParseqArgs):
        names.update(defs().keys())
    names.update(RootArgs().keys())
    return {n.lower() for n in names} | {'date', 'time'}


def _known_values(values):
    known = {}
    for name in PREVIEW_VALUE_FIELDS:
        value = values.get(name)
        if value is None or value == '' or (name == 'seed' and value == -1):
            continue  # a random or missing value is established by the generation
        known[name.lower()] = normalize_fps(value) if name == 'fps' else value
    if values.get('resume_from_timestring') and values.get('resume_timestring'):
        known['timestring'] = values['resume_timestring']
    try:
        prompts = json.loads(values.get('animation_prompts') or '')
        if isinstance(prompts, dict):
            known['prompts'] = prompts
    except (TypeError, ValueError):
        pass
    return known


def preview_destination(values):
    """-> (path shown, note, kind). kind: planned | provisional | batch | error. Creates nothing."""
    if values.get('override_settings_with_file'):
        return "", BATCH_MODE_NOTE, "batch"
    try:
        plan = plan_destination(values.get(OUTPUT_ROOT_KEY), values.get('batch_name'), _known_values(values),
                                _generation_names(), default_output_root(opts))
    except OutputRootError as exc:
        return "", f"Output Root cannot be used: {exc}", "error"
    except Exception as exc:
        return "", f"The destination cannot be previewed: {exc}", "error"
    path = plan["path"]
    if plan["pending"]:
        unresolved = ", ".join("{" + name + "}" for name in plan["pending"])
        return path, f"Planned, not final: {unresolved} is resolved when the generation starts.", "provisional"
    note = "Planned destination of the next generation."
    if not path.startswith(('\\\\', '//')) and not os.path.isdir(path):
        note += " The folder does not exist yet; the generation creates it."
    if os.name == 'nt' and len(path) > 259:
        note += " The path is very long and may be shortened."
    return path, note, "planned"


def _preview_updates(*args):
    path, note, _ = preview_destination(dict(zip(PREVIEW_INPUTS, args)))
    return gr.update(value=path), f"<small>{html.escape(note)}</small>", gr.update(placeholder=absolute_default_root())


def open_destination(request: gr.Request, *args):
    """Open the planned folder. The server resolves it from the settings; it never takes a path to open."""
    client = getattr(getattr(request, 'client', None), 'host', None)
    if not server_allows_local_actions() or not folder_picker.is_local_request(client, getattr(request, 'headers', None)):
        gr.Warning("Opening folders is only available in a browser on the computer that runs Forge.")
        return
    path, note, kind = preview_destination(dict(zip(PREVIEW_INPUTS, args)))
    if kind != "planned":
        gr.Warning(note)
    elif not os.path.isdir(path):
        gr.Warning("This folder does not exist yet; the generation creates it.")
    else:
        try:
            from modules import util
            util.open_folder(path)
        except Exception as exc:
            print(f"Deforum: could not open the folder {path}: {exc}")
            gr.Warning("The folder could not be opened; see the server console.")


def _icon_button(label, elem_id, tooltip, **kwargs):
    return gr.Button(label, elem_id=elem_id, elem_classes=['neo-icon-field-btn'], scale=0, min_width=0,
                     tooltip=tooltip, **kwargs)


def build_output_root_row(definition):
    """Output tab. Returns (textbox, browse button, clear button)."""
    shown = not directories_hidden()
    with gr.Row(variant='compact', elem_id='deforum_output_root_row', elem_classes=['neo-row', 'neo-row-path'],
                visible=shown):
        root = gr.Textbox(value=definition["value"], label=definition["label"], info=definition["info"],
                          placeholder=absolute_default_root() if shown else None, elem_id='deforum_output_root',
                          elem_classes=['neo-cell', 'neo-path-field'], lines=1, max_lines=1, scale=1, min_width=0,
                          interactive=True, visible=shown)
        # Forge's ui-config.json must not restore a second, stale value over the loaded settings.
        root.do_not_save_to_config = True
        can_browse = server_allows_local_actions() and folder_picker.picker_supported()
        browse = _icon_button("Browse for folder", 'deforum_output_root_browse',
                              "Select folder" if can_browse else
                              "Folder selection needs Windows and a browser on the computer that runs Forge; type or paste the path",
                              interactive=can_browse, visible=shown)
        clear = _icon_button("Clear Output Root", 'deforum_output_root_clear',
                             "Clear: use the standard Forge output folder", visible=shown)
    return root, browse, clear


def build_destination_row():
    """Overview. Returns a dict with the read-only destination and its actions."""
    shown = not directories_hidden()
    ov = {}
    with gr.Column(elem_id='deforum_output_dir_block', elem_classes=['neo-output-dir'], visible=shown, min_width=0):
        with gr.Row(variant='compact', elem_classes=['neo-row', 'neo-row-path']):
            ov['output_dir'] = gr.Textbox(label="Output Directory", value="", interactive=False, lines=1, max_lines=1,
                                          elem_id='deforum_overview_output_dir', scale=1, min_width=0,
                                          elem_classes=['neo-cell', 'neo-path-field'], visible=shown)
            ov['output_dir'].do_not_save_to_config = True
            ov['output_dir_copy'] = _icon_button("Copy Output Directory", 'deforum_overview_copy_output_dir',
                                                 "Copy Output Directory", visible=shown)
            ov['output_dir_open'] = _icon_button(
                "Open Output Directory", 'deforum_overview_open_output_dir',
                "Open Output Directory" if server_allows_local_actions() else
                "Opening folders is only available on the computer that runs Forge",
                interactive=server_allows_local_actions(), visible=shown)
        ov['output_dir_note'] = gr.HTML("", elem_id='deforum_overview_output_dir_note', elem_classes=['neo-note'])
        # Filled by javascript/deforum.js with the folder the engine established for the running / latest job.
        gr.HTML("<div class='neo-job-dir' hidden><small>Current / last job folder (actual):</small> "
                "<code></code></div>", elem_id='deforum_overview_job_dir', elem_classes=['neo-note'])
    return ov


def wire_output_destination(interface, components, generate_event, load_events, overview_events):
    """Refresh the preview when a value it depends on is committed (never per keystroke), and after loads."""
    if directories_hidden():
        return
    ov = components['overview']
    root = components[OUTPUT_ROOT_KEY]
    inputs = [components[name] for name in PREVIEW_INPUTS]
    outputs = [ov['output_dir'], ov['output_dir_note'], root]
    refresh = dict(fn=_preview_updates, inputs=inputs, outputs=outputs, queue=False, show_progress='hidden',
                   api_name=False)

    interface.load(**refresh)
    for event in (*load_events, generate_event):
        event.then(**refresh)
    # Each component offers its own "value committed" events (sliders: release, number fields: submit, text: blur).
    committed = {OUTPUT_ROOT_KEY: ('blur', 'submit'), 'batch_name': ('blur', 'submit'), 'seed': ('blur', 'submit'),
                 'max_frames': ('blur', 'submit', 'release'), 'resume_timestring': ('blur',),
                 'animation_prompts': ('blur',), 'sampler': ('select',), 'scheduler': ('select',),
                 'animation_mode': ('select',), 'override_settings_with_file': ('select',),
                 'resume_from_timestring': ('select',), 'W': ('release',), 'H': ('release',), 'steps': ('release',),
                 'diffusion_cadence': ('release',)}
    for name, triggers in committed.items():
        for trigger in triggers:
            if hasattr(components[name], trigger):
                getattr(components[name], trigger)(**refresh)
    for event in overview_events:  # FPS normalization, Seed random, Append timestring: preview what they wrote
        event.then(**refresh)

    components['output_root_clear_btn'].click(fn=lambda: "", inputs=[], outputs=[root], queue=False,
                                              show_progress='hidden', api_name=False).then(**refresh)
    components['output_root_browse_btn'].click(fn=None, inputs=[], outputs=[], _js="() => { deforumOutput.browse(); return []; }",
                                               show_progress='hidden')
    ov['output_dir_copy'].click(fn=None, inputs=[], outputs=[], _js="() => { deforumOutput.copy(); return []; }",
                                show_progress='hidden')
    # Queued (unlike the preview): Gradio delivers gr.Warning to the browser only for queued events.
    ov['output_dir_open'].click(fn=open_destination, inputs=inputs, outputs=[], show_progress='hidden', api_name=False)


def register_picker(app):
    folder_picker.register_route(app, server_allows_local_actions, absolute_default_root)
