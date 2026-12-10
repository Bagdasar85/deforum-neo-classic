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

"""Overview tab (NEO-CLASSIC-OVERVIEW-UI-001).

The Overview tab is a UI layer over the existing Deforum components. Every quick field here is a *mirror* of a
canonical component created by the existing tab builders; the canonical components stay the only ones consumed by
Generate / Save Settings / Load Settings. Mirrors are therefore never part of get_component_names() and are kept in
sync only through user-input (``.input``) callbacks plus explicit fan-out from the loaders.
"""

import gradio as gr

from .general_utils import get_app_version, get_deforum_version
from .async_png_options import ASYNC_PNG_OPTION_KEY, get_async_png_option
from .conditioning_cache import OPTION_KEY as COND_CACHE_OPTION_KEY, get_conditioning_cache_option

# Canonical component name -> mirrored in Overview. Order is the order of the Overview output lists.
OVERVIEW_FIELDS = ('W', 'H', 'animation_mode', 'max_frames', 'fps', 'diffusion_cadence',
                   'sampler', 'scheduler', 'steps', 'seed')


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


def _mirror_def(defs, name, **overrides):
    return dict(defs[name], elem_id=f'deforum_overview_{name}', **overrides)


def build_overview_tab(d, da, dv):
    """Builds the first tab. Mirrors are created from the same argument definitions as the canonical components
    (which are created later by the other tab builders), so label/range/choices/default always match."""
    from .ui_elements import create_gr_elem
    defs = {'W': d.W, 'H': d.H, 'animation_mode': da.animation_mode, 'max_frames': da.max_frames, 'fps': dv.fps,
            'diffusion_cadence': da.diffusion_cadence, 'sampler': d.sampler, 'scheduler': d.scheduler,
            'steps': d.steps, 'seed': d.seed}
    cell = dict(scale=1, min_width=0, elem_classes=['neo-cell'])
    # FPS is an integer input here (the canonical Output-tab slider is unchanged); same look as Max frames.
    fps_def = dict(defs['fps'], type='number', precision=0, minimum=FPS_MIN, maximum=FPS_MAX)
    fps_def.pop('step', None)
    fps_def['info'] = f"{FPS_MIN}-{FPS_MAX}"
    # Compact helper texts (Overview only) so a long description cannot change the row geometry.
    cadence_def = dict(defs['diffusion_cadence'], info="Frames between diffused frames")
    steps_def = dict(defs['steps'], info="Sampling steps per frame")
    spec = {'sampler': defs['sampler'], 'scheduler': defs['scheduler'], 'W': defs['W'], 'H': defs['H'],
            'max_frames': defs['max_frames'], 'fps': fps_def, 'diffusion_cadence': cadence_def, 'steps': steps_def}
    def mirror(name, extra=()):
        return create_gr_elem(_mirror_def(spec, name, **dict(cell, elem_classes=cell['elem_classes'] + list(extra))))
    ov = {}
    with gr.TabItem("Overview", elem_id='deforum_overview_tab', elem_classes=['neo-overview']):
        gr.HTML("<small>" + SCHEDULE_NOTE + "</small>", elem_classes=['neo-note'])
        with gr.Row(variant='compact', elem_classes=['neo-row']):
            ov['sampler'] = mirror('sampler')
            ov['scheduler'] = mirror('scheduler')
        with gr.Row(variant='compact', elem_classes=['neo-row']):
            ov['W'] = mirror('W')
            ov['H'] = mirror('H')
        with gr.Row(variant='compact', elem_classes=['neo-row', 'neo-row-full']):
            ov['animation_mode'] = create_gr_elem(_mirror_def(defs, 'animation_mode', scale=1, min_width=0, elem_classes=['neo-cell']))
        with gr.Row(variant='compact', elem_classes=['neo-row']):
            ov['max_frames'] = mirror('max_frames')
            ov['fps'] = mirror('fps')
        with gr.Row(variant='compact', elem_classes=['neo-row', 'neo-row-pair']):
            ov['diffusion_cadence'] = mirror('diffusion_cadence', ['neo-slider'])
            ov['steps'] = mirror('steps', ['neo-slider'])
        with gr.Row(variant='compact', elem_classes=['neo-row', 'neo-row-seed']):
            ov['seed'] = create_gr_elem(_mirror_def(defs, 'seed', info=None, scale=1, min_width=0, elem_classes=['neo-cell', 'neo-seed-field']))
            ov['seed_random_btn'] = gr.Button('Random (-1)', elem_id='deforum_overview_seed_random',
                                              elem_classes=['neo-btn', 'neo-btn-compact'], scale=0, min_width=0)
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
    """Overview <-> canonical bidirectional sync via user-input events only, plus Seed random and the Async PNG option."""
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

    ov['seed_random_btn'].click(fn=lambda: (-1, -1), inputs=[], outputs=[ov['seed'], canonical['seed']], show_progress='hidden')

    ov['async_png'].input(fn=set_async_png_option, inputs=ov['async_png'], outputs=ov['async_png'], show_progress='hidden')
    ov['conditioning_cache'].input(fn=set_conditioning_cache_option, inputs=ov['conditioning_cache'],
                                   outputs=ov['conditioning_cache'], show_progress='hidden')


def sync_initial_values(ov, canonical):
    """After the initial settings load wrote canonical ``.value`` directly, refresh the mirrors' initial values."""
    for name in OVERVIEW_FIELDS:
        ov[name].value = fps_to_number(canonical[name].value) if name == 'fps' else canonical[name].value
    ov['async_png'].value = _get_async_png_option()
    ov['conditioning_cache'].value = _get_conditioning_cache_option()
