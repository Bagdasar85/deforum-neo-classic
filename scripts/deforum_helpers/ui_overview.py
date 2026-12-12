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

"""Overview tab (NEO-CLASSIC-OVERVIEW-UI-001, consolidated with the former Run tab in OVERVIEW-CONSOLIDATION-001).

The Overview tab is the sole owner of the canonical base-parameter components (CANONICAL_OVERVIEW_FIELDS): sampler,
scheduler, steps, W, H, animation_mode, max_frames, fps, diffusion_cadence, seed, batch_name and the Batch / Resume /
Extras controls. They are consumed directly by Generate / Save Settings / Load Settings and the dependent handlers;
there are no mirrors, no synchronization callbacks and no loader fan-out.
"""

import gradio as gr

from .general_utils import get_app_version, get_deforum_version
from .args import FPS_MIN, FPS_MAX, normalize_fps
from .async_png_options import ASYNC_PNG_OPTION_KEY, get_async_png_option
from .conditioning_cache import OPTION_KEY as COND_CACHE_OPTION_KEY, get_conditioning_cache_option
from .ui_icons import FIELD_BUTTON_ICONS, COPY_FLASH_ICONS, button_icon_style
from .ui_output import build_destination_row

# Canonical components created (and owned) by the Overview tab; ui_left injects them under these names.
CANONICAL_OVERVIEW_FIELDS = ('sampler', 'scheduler', 'steps', 'W', 'H', 'seed', 'batch_name',
                             'animation_mode', 'max_frames', 'fps', 'diffusion_cadence',
                             'restore_faces', 'tiling', 'motion_preview_mode',
                             'override_settings_with_file', 'custom_settings_file',
                             'resume_from_timestring', 'resume_timestring')

TIMESTRING_SUFFIX = '_{timestring}'


SCHEDULE_NOTE = (
    "Values here are base values. Keyframes schedules (e.g. seed, steps, strength schedules on the Keyframes tab) "
    "can override them per frame."
)

ASYNC_PNG_NOTE = (
    "<b>Experimental.</b> Encodes and writes PNG frames in a background thread. Applies to the Legacy 2D and "
    "Legacy 3D render paths only. Other modes and the experimental render "
    "core / frames-in-RAM mode are not affected and keep writing synchronously. Takes effect on the next job, no "
    "restart needed. Default: on."
)


def get_startup_banner():
    return f"Deforum Neo Classic {get_app_version()} | Git SHA: {get_deforum_version()}"


def get_identity_html():
    """Global identity row title (product name + application version only; the Git SHA stays in the startup log)."""
    return (
        "<div class='neo-identity-text'>"
        "<span class='neo-identity-name'>Deforum Neo Classic</span>"
        f"<span class='neo-identity-version'>{get_app_version()}</span>"
        "</div>"
    )


def fps_field_value(value):
    """FPS input after the user presses Enter: clamped integer 1-240; empty or invalid input is reset to
    the default so the canonical component never holds a value that Generate or the video tools cannot use."""
    return normalize_fps(value)


def append_timestring(batch_name):
    """Appends the literal ``_{timestring}`` placeholder (resolved by the engine at generation time) to the Batch name.
    Idempotent: an exact existing suffix is not duplicated; the rest of the name is never touched."""
    name = '' if batch_name is None else str(batch_name)
    return name if name.endswith(TIMESTRING_SUFFIX) else name + TIMESTRING_SUFFIX


def random_seed():
    """Seed = -1 (the engine picks a random seed at generation time); no number is generated here."""
    return -1


def _canonical_def(defs, name, **overrides):
    return dict(defs[name], elem_id=f'deforum_overview_{name}', **overrides)


def build_overview_tab(d, da, dv):
    """Builds the first tab. Every base parameter shown here is the one canonical component of that parameter, created from
    its argument definition (label/range/choices/default come from args.py)."""
    from .ui_elements import create_gr_elem, create_row
    defs = {'W': d.W, 'H': d.H, 'animation_mode': da.animation_mode, 'max_frames': da.max_frames, 'fps': dv.fps,
            'diffusion_cadence': da.diffusion_cadence, 'sampler': d.sampler, 'scheduler': d.scheduler,
            'steps': d.steps, 'seed': d.seed, 'batch_name': d.batch_name}
    cell = dict(scale=1, min_width=0, elem_classes=['neo-cell'])
    # FPS is a compact integer input (1-240); same look as Max frames.
    fps_def = dict(defs['fps'], type='number', precision=0, minimum=FPS_MIN, maximum=FPS_MAX)
    fps_def.pop('step', None)
    fps_def['info'] = f"{FPS_MIN}-{FPS_MAX}"
    # Compact helper texts (Overview only) so a long description cannot change the row geometry.
    cadence_def = dict(defs['diffusion_cadence'], info="Frames between diffused frames")
    steps_def = dict(defs['steps'], info="Sampling steps per frame")
    batch_def = dict(defs['batch_name'], info="Supports {timestring}, {seed}, {w}, {h}, {prompts}")
    spec = {'sampler': defs['sampler'], 'scheduler': defs['scheduler'], 'W': defs['W'], 'H': defs['H'],
            'max_frames': defs['max_frames'], 'fps': fps_def, 'diffusion_cadence': cadence_def, 'steps': steps_def,
            'batch_name': batch_def}
    def field(name, extra=()):
        return create_gr_elem(_canonical_def(spec, name, **dict(cell, elem_classes=cell['elem_classes'] + list(extra))))
    ov = {}
    with gr.TabItem("Overview", elem_id='deforum_overview_tab', elem_classes=['neo-overview']):
        gr.HTML("<small>" + SCHEDULE_NOTE + "</small>", elem_classes=['neo-note'])
        with gr.Row(variant='compact', elem_classes=['neo-row']):
            ov['sampler'] = field('sampler')
            ov['scheduler'] = field('scheduler')
        with gr.Row(variant='compact', elem_classes=['neo-row']):
            ov['W'] = field('W')
            ov['H'] = field('H')
        with gr.Row(variant='compact', elem_classes=['neo-row', 'neo-row-full']):
            ov['animation_mode'] = create_gr_elem(_canonical_def(defs, 'animation_mode', scale=1, min_width=0, elem_classes=['neo-cell']))
        with gr.Row(variant='compact', elem_classes=['neo-row']):
            ov['max_frames'] = field('max_frames')
            ov['fps'] = field('fps')
        with gr.Row(variant='compact', elem_classes=['neo-row', 'neo-row-pair']):
            ov['diffusion_cadence'] = field('diffusion_cadence', ['neo-slider'])
            ov['steps'] = field('steps', ['neo-slider'])
        # Seed [Random] | Batch name [Timestring]: two groups, roughly 40/60 (see style.css .neo-seedbatch-*).
        with gr.Row(variant='compact', elem_classes=['neo-row', 'neo-row-seedbatch']):
            with gr.Row(variant='compact', elem_classes=['neo-seedbatch-group', 'neo-seedbatch-seed']):
                ov['seed'] = create_gr_elem(_canonical_def(defs, 'seed', info=None, scale=1, min_width=0, elem_classes=['neo-cell', 'neo-seed-field']))
                ov['seed_random_btn'] = gr.Button('Random seed', elem_id='deforum_overview_seed_random',
                                                  elem_classes=['neo-icon-field-btn'], scale=0, min_width=0,
                                                  tooltip="Random seed (-1)")
            with gr.Row(variant='compact', elem_classes=['neo-seedbatch-group', 'neo-seedbatch-batch']):
                ov['batch_name'] = field('batch_name')
                ov['append_timestring_btn'] = gr.Button('Append timestring', elem_id='deforum_overview_append_timestring',
                                                        elem_classes=['neo-icon-field-btn'], scale=0, min_width=0,
                                                        tooltip="Append timestring")
        # What the Output Root (Output tab) and the Batch name resolve to; see ui_output.py.
        ov.update(build_destination_row())
        gr.HTML(button_icon_style(FIELD_BUTTON_ICONS)
                + button_icon_style({}, flash_icons=COPY_FLASH_ICONS, flash_button='deforum_overview_copy_output_dir'),
                elem_id='deforum_overview_field_icon_style', elem_classes=['neo-style-holder'])
        # Former Run-tab extras (canonical components, unchanged arguments/behaviour); collapsed by default.
        with gr.Accordion("Batch, Resume & Extras", open=False, elem_id='deforum_overview_extras', elem_classes=['neo-panel']):
            with gr.Row(variant='compact'):
                ov['restore_faces'] = create_gr_elem(d.restore_faces)
                ov['tiling'] = create_gr_elem(d.tiling)
            ov['motion_preview_mode'] = create_row(d.motion_preview_mode)
            with gr.Tabs():
                with gr.Tab('Batch Mode/ run from setting files'):
                    with gr.Row():
                        ov['override_settings_with_file'] = gr.Checkbox(label="Enable batch mode", value=False, interactive=True,
                                                                        elem_id='override_settings',
                                                                        info="run from a list of setting .txt files. Upload them to the box on the right (visible when enabled)")
                        ov['custom_settings_file'] = gr.File(label="Setting files", interactive=True, file_count="multiple",
                                                             file_types=[".txt"], elem_id="custom_setting_file", visible=False)
                with gr.Tab('Resume Animation'):
                    ov['resume_from_timestring'], ov['resume_timestring'] = create_row(
                        da, 'resume_from_timestring', 'resume_timestring')
        with gr.Accordion("Performance (experimental)", open=True, elem_id='deforum_overview_performance',
                          elem_classes=['neo-panel']):
            ov['async_png'] = gr.Checkbox(label="Asynchronous PNG Writing", value=_get_async_png_option(), interactive=True,
                                          elem_id='deforum_overview_async_png',
                                          info="Forge option " + ASYNC_PNG_OPTION_KEY + " (not part of generation settings JSON).")
            # Forge UiLoadsave runs after on_ui_tabs and must not restore a second, stale value from ui-config.json.
            ov['async_png'].do_not_save_to_config = True
            gr.HTML("<small>" + ASYNC_PNG_NOTE + "</small>", elem_classes=['neo-note'])
            ov['conditioning_cache'] = gr.Checkbox(label="Conditioning Cache", value=_get_conditioning_cache_option(),
                                                    interactive=True, elem_id='deforum_overview_conditioning_cache',
                                                    info="Experimental. Reuses text conditioning within a job for supported Z-Image and SDXL Legacy 2D/3D generations. Unsupported configurations use the original path. Takes effect on the next job. Default: on.")
            ov['conditioning_cache'].do_not_save_to_config = True
    return ov


# ---- Async PNG option (the one existing, persistent Forge option; no independent state) -------------------------------

def _get_async_png_option():
    from modules.shared import opts
    return get_async_png_option(opts)


def set_async_png_option(value):
    """Writes the existing Forge option through the supported options API and persists it."""
    from modules import shared
    value = bool(value)
    try:
        changed = shared.opts.set(ASYNC_PNG_OPTION_KEY, value)
        if changed:
            shared.opts.save(shared.config_filename)
        elif get_async_png_option(shared.opts) != value:
            raise RuntimeError("opts.set() refused the change")
    except Exception as e:
        print(f"Deforum Overview: could not change '{ASYNC_PNG_OPTION_KEY}': {e}")
        gr.Warning(f"Could not change Asynchronous PNG Writing: {e}")
    return _get_async_png_option()


def _get_conditioning_cache_option():
    from modules.shared import opts
    return get_conditioning_cache_option(opts)


def set_conditioning_cache_option(value):
    """Persist the single Forge preference and return its effective value."""
    from modules import shared
    value = bool(value)
    try:
        changed = shared.opts.set(COND_CACHE_OPTION_KEY, value)
        if changed:
            shared.opts.save(shared.config_filename)
        elif get_conditioning_cache_option(shared.opts) != value:
            raise RuntimeError("opts.set() refused the change")
    except Exception as e:
        print(f"Deforum Overview: could not change '{COND_CACHE_OPTION_KEY}': {e}")
        gr.Warning(f"Could not change Conditioning Cache: {e}")
    return _get_conditioning_cache_option()


# ---- Wiring ----------------------------------------------------------------------------------------------------------

def wire_overview_controls(ov):
    """Overview-only controls: FPS normalization, Seed random, Append timestring and the Performance options. The base
    parameters themselves need no wiring: the Overview components are the canonical ones."""
    # FPS: on Enter snap to a clamped integer; empty or invalid input is reset to the default. (gr.Number has no blur
    # event; Generate and the video tools additionally normalize server-side via args.normalize_fps.)
    events = (
        ov['fps'].submit(fn=fps_field_value, inputs=ov['fps'], outputs=ov['fps'], show_progress='hidden'),
        ov['seed_random_btn'].click(fn=random_seed, inputs=[], outputs=ov['seed'], show_progress='hidden'),
        ov['append_timestring_btn'].click(fn=append_timestring, inputs=ov['batch_name'], outputs=ov['batch_name'],
                                          show_progress='hidden'),
    )

    ov['async_png'].input(fn=set_async_png_option, inputs=ov['async_png'], outputs=ov['async_png'], show_progress='hidden')
    ov['conditioning_cache'].input(fn=set_conditioning_cache_option, inputs=ov['conditioning_cache'],
                                   outputs=ov['conditioning_cache'], show_progress='hidden')
    return events


def refresh_performance_options(ov):
    """Performance options live in Forge options, not in settings: re-read them after the startup settings load."""
    ov['async_png'].value = _get_async_png_option()
    ov['conditioning_cache'].value = _get_conditioning_cache_option()
