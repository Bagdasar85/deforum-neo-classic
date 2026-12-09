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

# Canonical component name -> mirrored in Overview. Order is the order of the Overview output lists.
OVERVIEW_FIELDS = ('W', 'H', 'animation_mode', 'max_frames', 'fps', 'diffusion_cadence',
                   'sampler', 'scheduler', 'steps', 'seed')

ASYNC_PNG_OPTION_KEY = 'deforum_async_png_writer_enabled'

SCHEDULE_NOTE = (
    "Values here are base values. Keyframes schedules (e.g. seed, steps, strength schedules on the Keyframes tab) "
    "can override them per frame."
)

ASYNC_PNG_NOTE = (
    "<b>Experimental.</b> Encodes and writes PNG frames in a background thread. Applies to the Legacy 2D and "
    "Legacy 3D render paths only; other modes (Video Input, Interpolation, Wan Video) and the experimental render "
    "core / frames-in-RAM mode are not affected and keep writing synchronously. Takes effect on the next job, no "
    "restart needed. Default: off."
)


def get_startup_banner():
    return f"Deforum Neo Classic {get_app_version()} | Git SHA: {get_deforum_version()}"


def get_header_html():
    return (
        "<div style='display:flex;gap:1.2em;align-items:baseline;flex-wrap:wrap;margin-bottom:0.3em'>"
        "<strong style='font-size:1.15em'>Deforum Neo Classic</strong>"
        f"<span>Version: <code>{get_app_version()}</code></span>"
        f"<span>Git SHA: <code>{get_deforum_version()}</code></span>"
        "</div>"
    )


def build_overview_tab(d, da, dv, settings_path_value):
    """Builds the first tab. Mirrors are created from the same argument definitions as the canonical components
    (which are created later by the other tab builders), so label/range/choices/default always match."""
    from modules.ui_components import FormRow
    from .ui_elements import create_gr_elem
    defs = {'W': d.W, 'H': d.H, 'animation_mode': da.animation_mode, 'max_frames': da.max_frames, 'fps': dv.fps,
            'diffusion_cadence': da.diffusion_cadence, 'sampler': d.sampler, 'scheduler': d.scheduler,
            'steps': d.steps, 'seed': d.seed}
    mirror = lambda name: create_gr_elem(defs[name])
    ov = {}
    with gr.TabItem("Overview", elem_id='deforum_overview_tab'):
        ov['header'] = gr.HTML(get_header_html(), elem_id='deforum_overview_header')
        gr.HTML("<small>" + SCHEDULE_NOTE + "</small>")
        with FormRow():
            ov['W'] = mirror('W')
            ov['H'] = mirror('H')
        with FormRow():
            ov['animation_mode'] = mirror('animation_mode')
        with FormRow():
            ov['max_frames'] = mirror('max_frames')
            ov['fps'] = mirror('fps')
            ov['diffusion_cadence'] = mirror('diffusion_cadence')
        with FormRow():
            ov['sampler'] = mirror('sampler')
            ov['scheduler'] = mirror('scheduler')
            ov['steps'] = mirror('steps')
        with FormRow():
            ov['seed'] = mirror('seed')
            ov['seed_random_btn'] = gr.Button('Random seed (-1)', elem_id='deforum_overview_seed_random', scale=0, min_width=160)
        with gr.Row(variant='compact', equal_height=False):
            ov['settings_path'] = gr.Textbox(settings_path_value, elem_id='deforum_overview_settings_path', label="Settings File", scale=1)
            ov['paste_load_btn'] = gr.Button('Paste & Load', elem_id='deforum_overview_paste_load_btn', scale=0, min_width=120)
        with gr.Accordion("Performance (experimental)", open=True):
            ov['async_png'] = gr.Checkbox(label="Asynchronous PNG Writing", value=_get_async_png_option(), interactive=True,
                                          elem_id='deforum_overview_async_png',
                                          info="Forge option " + ASYNC_PNG_OPTION_KEY + " (not part of generation settings JSON).")
            gr.HTML("<small>" + ASYNC_PNG_NOTE + "</small>")
    return ov


def mirror_components(ov):
    return [ov[name] for name in OVERVIEW_FIELDS]


# ---- Async PNG option (the one existing, persistent Forge option; no independent state) -------------------------------

def _get_async_png_option():
    try:
        from modules.shared import opts
        return bool(opts.data.get(ASYNC_PNG_OPTION_KEY, False))
    except Exception:
        return False


def set_async_png_option(value):
    """Writes the existing Forge option through the supported options API and persists it."""
    from modules import shared
    value = bool(value)
    try:
        changed = shared.opts.set(ASYNC_PNG_OPTION_KEY, value)
        if changed:
            shared.opts.save(shared.config_filename)
        elif shared.opts.data.get(ASYNC_PNG_OPTION_KEY, False) != value:
            raise RuntimeError("opts.set() refused the change")
    except Exception as e:
        print(f"Deforum Overview: could not change '{ASYNC_PNG_OPTION_KEY}': {e}")
        gr.Warning(f"Could not change Asynchronous PNG Writing: {e}")
    return _get_async_png_option()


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
    return [update_value_of(by_name[n]) if n in by_name else gr.update() for n in OVERVIEW_FIELDS]


# ---- Wiring ----------------------------------------------------------------------------------------------------------

def wire_overview_sync(ov, canonical, settings_path):
    """Overview <-> canonical bidirectional sync via user-input events only, plus Seed random and path sync."""
    for name in OVERVIEW_FIELDS:
        # Overview -> canonical (programmatic update of the canonical component still fires its .change callbacks,
        # so the existing animation_mode / sampler / fps visibility handlers keep working).
        ov[name].input(fn=lambda v: v, inputs=ov[name], outputs=canonical[name], show_progress='hidden')
        # canonical -> Overview
        canonical[name].input(fn=lambda v: v, inputs=canonical[name], outputs=ov[name], show_progress='hidden')

    ov['seed_random_btn'].click(fn=lambda: (-1, -1), inputs=[], outputs=[ov['seed'], canonical['seed']], show_progress='hidden')

    ov['settings_path'].input(fn=lambda v: v, inputs=ov['settings_path'], outputs=settings_path, show_progress='hidden')
    settings_path.input(fn=lambda v: v, inputs=settings_path, outputs=ov['settings_path'], show_progress='hidden')

    ov['async_png'].input(fn=set_async_png_option, inputs=ov['async_png'], outputs=ov['async_png'], show_progress='hidden')


def sync_initial_values(ov, canonical):
    """After the initial settings load wrote canonical ``.value`` directly, refresh the mirrors' initial values."""
    for name in OVERVIEW_FIELDS:
        ov[name].value = canonical[name].value
