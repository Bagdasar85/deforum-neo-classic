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

The Overview tab owns the canonical components of the base parameters (CANONICAL_OVERVIEW_FIELDS): sampler, scheduler,
steps, W, H, seed, batch_name and the Batch / Resume / Extras controls. They are consumed directly by Generate / Save
Settings / Load Settings and need no synchronization.

Animation mode, Max frames, Cadence and FPS remain *mirrors* (OVERVIEW_FIELDS) of the canonical components of the
Keyframes and Output tabs. Mirrors are never part of get_component_names() and are kept in sync only through user-input
(``.input``) callbacks plus explicit fan-out from the loaders.
"""

import gradio as gr

from .general_utils import get_app_version, get_deforum_version
from .async_png_options import ASYNC_PNG_OPTION_KEY, get_async_png_option
from .conditioning_cache import OPTION_KEY as COND_CACHE_OPTION_KEY, get_conditioning_cache_option
from .ui_icons import FIELD_BUTTON_ICONS, button_icon_style

# Canonical components created (and owned) by the Overview tab; ui_left injects them under these names.
CANONICAL_OVERVIEW_FIELDS = ('sampler', 'scheduler', 'steps', 'W', 'H', 'seed', 'batch_name',
                             'restore_faces', 'tiling', 'motion_preview_mode',
                             'override_settings_with_file', 'custom_settings_file',
                             'resume_from_timestring', 'resume_timestring')

# Canonical component name (Keyframes / Output) -> mirrored in Overview. Order is the order of the Overview output lists.
OVERVIEW_FIELDS = ('animation_mode', 'max_frames', 'fps', 'diffusion_cadence')

TIMESTRING_SUFFIX = '_{timestring}'


SCHEDULE_NOTE = (
    "Values here are base values. Keyframes schedules (e.g. seed, steps, strength schedules on the Keyframes tab) "
    "can override them per frame."
)

ASYNC_PNG_NOTE = (
    "<b>Experimental.</b> Encodes and writes PNG frames in a background thread. Applies to the Legacy 2D and "
    "Legacy 3D render paths only; other modes (Video Input, Interpolation, Wan Video) and the experimental render "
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


FPS_MIN, FPS_MAX = 1, 240


def fps_to_number(value):
    """Canonical FPS slider value -> Overview integer input value (None when not convertible)."""
    try:
        return min(FPS_MAX, max(FPS_MIN, int(round(float(value)))))
    except (TypeError, ValueError, OverflowError):
        return None


def number_to_canonical_fps(value):
    """Overview FPS input -> canonical slider update. Empty/invalid input leaves the canonical value untouched."""
    v = fps_to_number(value)
    return gr.update() if v is None else v


def fps_to_number_update(value):
    v = fps_to_number(value)
    return gr.update() if v is None else v


def normalize_fps_input(value, canonical_value):
    """On submit (Enter): show the clamped integer; fall back to the canonical value if the field was left empty/invalid."""
    v = fps_to_number(value)
    return fps_to_number(canonical_value) if v is None else v


def append_timestring(batch_name):
    """Appends the literal ``_{timestring}`` placeholder (resolved by the engine at generation time) to the Batch name.
    Idempotent: an exact existing suffix is not duplicated; the rest of the name is never touched."""
    name = '' if batch_name is None else str(batch_name)
    return name if name.endswith(TIMESTRING_SUFFIX) else name + TIMESTRING_SUFFIX


def random_seed():
    """Seed = -1 (the engine picks a random seed at generation time); no number is generated here."""
    return -1


def _mirror_def(defs, name, **overrides):
    return dict(defs[name], elem_id=f'deforum_overview_{name}', **overrides)


def build_overview_tab(d, da, dv):
    """Builds the first tab. Base parameters are the canonical components; animation_mode / max_frames / fps /
    diffusion_cadence are mirrors created from the same argument definitions as their canonical components (created
    later by the Keyframes / Output builders), so label/range/choices/default always match."""
    from .ui_elements import create_gr_elem, create_row
    defs = {'W': d.W, 'H': d.H, 'animation_mode': da.animation_mode, 'max_frames': da.max_frames, 'fps': dv.fps,
            'diffusion_cadence': da.diffusion_cadence, 'sampler': d.sampler, 'scheduler': d.scheduler,
            'steps': d.steps, 'seed': d.seed, 'batch_name': d.batch_name}
    cell = dict(scale=1, min_width=0, elem_classes=['neo-cell'])
    # FPS is an integer input here (the canonical Output-tab slider is unchanged); same look as Max frames.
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
        return create_gr_elem(_mirror_def(spec, name, **dict(cell, elem_classes=cell['elem_classes'] + list(extra))))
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
            ov['animation_mode'] = create_gr_elem(_mirror_def(defs, 'animation_mode', scale=1, min_width=0, elem_classes=['neo-cell']))
        with gr.Row(variant='compact', elem_classes=['neo-row']):
            ov['max_frames'] = field('max_frames')
            ov['fps'] = field('fps')
        with gr.Row(variant='compact', elem_classes=['neo-row', 'neo-row-pair']):
            ov['diffusion_cadence'] = field('diffusion_cadence', ['neo-slider'])
            ov['steps'] = field('steps', ['neo-slider'])
        # Seed [Random] | Batch name [Timestring]: two groups, roughly 40/60 (see style.css .neo-seedbatch-*).
        with gr.Row(variant='compact', elem_classes=['neo-row', 'neo-row-seedbatch']):
            with gr.Row(variant='compact', elem_classes=['neo-seedbatch-group', 'neo-seedbatch-seed']):
                ov['seed'] = create_gr_elem(_mirror_def(defs, 'seed', info=None, scale=1, min_width=0, elem_classes=['neo-cell', 'neo-seed-field']))
                ov['seed_random_btn'] = gr.Button('Random seed', elem_id='deforum_overview_seed_random',
                                                  elem_classes=['neo-icon-field-btn'], scale=0, min_width=0,
                                                  tooltip="Random seed (-1)")
            with gr.Row(variant='compact', elem_classes=['neo-seedbatch-group', 'neo-seedbatch-batch']):
                ov['batch_name'] = field('batch_name')
                ov['append_timestring_btn'] = gr.Button('Append timestring', elem_id='deforum_overview_append_timestring',
                                                        elem_classes=['neo-icon-field-btn'], scale=0, min_width=0,
                                                        tooltip="Append timestring")
        gr.HTML(button_icon_style(FIELD_BUTTON_ICONS), elem_id='deforum_overview_field_icon_style', elem_classes=['neo-style-holder'])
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


def mirror_components(ov):
    return [ov[name] for name in OVERVIEW_FIELDS]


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


# ---- Fan-out helpers -------------------------------------------------------------------------------------------------

def update_value_of(item):
    """Turns a canonical-output item (plain value or gr.update dict) into an update for the Overview mirror."""
    if isinstance(item, dict) and item.get('__type__') == 'update':
        return gr.update(value=item['value']) if 'value' in item else gr.update()
    return gr.update(value=item)


def overview_updates_from(result, names):
    """``result`` is a loader's output list aligned with ``names``; returns updates for OVERVIEW_FIELDS."""
    result = list(result)
    if len(result) != len(names):
        return [gr.update() for _ in OVERVIEW_FIELDS]
    by_name = dict(zip(names, result))
    updates = [update_value_of(by_name[n]) if n in by_name else gr.update() for n in OVERVIEW_FIELDS]
    i = OVERVIEW_FIELDS.index('fps')
    if 'value' in updates[i]:
        v = fps_to_number(updates[i]['value'])
        updates[i] = gr.update() if v is None else gr.update(value=v)
    return updates


# ---- Wiring ----------------------------------------------------------------------------------------------------------

def wire_overview_sync(ov, canonical):
    """Mirror <-> canonical bidirectional sync (animation_mode, max_frames, fps, diffusion_cadence) via user-input events
    only, plus Seed random, Append timestring and the Performance options. The base parameters need no sync: the
    Overview components are the canonical ones."""
    for name in OVERVIEW_FIELDS:
        if name == 'fps':
            continue  # numeric Overview input <-> canonical slider: dedicated conversions below
        # Overview -> canonical (programmatic update of the canonical component still fires its .change callbacks,
        # so the existing animation_mode / sampler / fps visibility handlers keep working).
        ov[name].input(fn=lambda v: v, inputs=ov[name], outputs=canonical[name], show_progress='hidden')
        # canonical -> Overview
        canonical[name].input(fn=lambda v: v, inputs=canonical[name], outputs=ov[name], show_progress='hidden')

    # FPS: integer input (typed) -> canonical slider; the slider (user input) -> clamped integer. Empty/invalid input is
    # ignored; on Enter the field snaps to the valid clamped integer.
    ov['fps'].input(fn=number_to_canonical_fps, inputs=ov['fps'], outputs=canonical['fps'], show_progress='hidden')
    ov['fps'].submit(fn=normalize_fps_input, inputs=[ov['fps'], canonical['fps']], outputs=ov['fps'], show_progress='hidden')
    canonical['fps'].input(fn=fps_to_number_update, inputs=canonical['fps'], outputs=ov['fps'], show_progress='hidden')

    ov['seed_random_btn'].click(fn=random_seed, inputs=[], outputs=ov['seed'], show_progress='hidden')
    ov['append_timestring_btn'].click(fn=append_timestring, inputs=ov['batch_name'], outputs=ov['batch_name'], show_progress='hidden')

    ov['async_png'].input(fn=set_async_png_option, inputs=ov['async_png'], outputs=ov['async_png'], show_progress='hidden')
    ov['conditioning_cache'].input(fn=set_conditioning_cache_option, inputs=ov['conditioning_cache'],
                                   outputs=ov['conditioning_cache'], show_progress='hidden')


def sync_initial_values(ov, canonical):
    """After the initial settings load wrote canonical ``.value`` directly, refresh the mirrors' initial values.
    (The Overview-owned canonical components were written directly and need nothing.)"""
    for name in OVERVIEW_FIELDS:
        ov[name].value = fps_to_number(canonical[name].value) if name == 'fps' else canonical[name].value
    ov['async_png'].value = _get_async_png_option()
    ov['conditioning_cache'].value = _get_conditioning_cache_option()
