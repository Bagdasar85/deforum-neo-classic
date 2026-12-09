"""Local Lucide icon helper for the Deforum Neo Classic UI.

Icons are embedded as inner SVG markup (24x24 viewBox, stroke based) copied unmodified from
lucide-static 1.89.0 (https://github.com/lucide-icons/lucide, ISC License; "move" is derived from Feather, MIT).
See THIRD_PARTY_NOTICES.md. No CDN, no network access and no runtime JavaScript are involved.

Two ways to use an icon:
  * svg(name, size=16, stroke_width=2)      -> inline <svg> string using currentColor.
  * tab_icon_style(tab_icons)               -> <style> block that adds a mask-based icon (colored by currentColor,
                                               so it follows hover/selected text color) before a Gradio tab label.
Tab buttons are addressed through the stable ``<tab elem_id>-button`` id that Gradio 4.x gives every tab button
that has an elem_id; never through generated Svelte class names.
"""
from urllib.parse import quote

LUCIDE_VERSION = "1.89.0"
LUCIDE_LICENSE = "ISC"

_ICONS = {
    "zap": (
        '<path d="M15.914 4a1.5 1.5 0 0 0-2.474-1.561l-9 9A1.5 1.5 0 0 0 5.5 14h4.002a.5.5 0 0 1 .471.666L8.086 20a1.5 1.5 0 0 0 2.475 1.56l9-9A1.5 1.5 0 0 0 18.5 10h-3.997a.5.5 0 0 1-.472-.667z"/>'
    ),
    "sliders-horizontal": (
        '<path d="M10 5H3"/><path d="M12 19H3"/><path d="M14 3v4"/><path d="M16 17v4"/><path d="M21 12h-9"/><path d="M21 19h-5"/><path d="M21 5h-7"/><path d="M8 10v4"/><path d="M8 12H3"/>'
    ),
    "dices": (
        '<rect width="12" height="12" x="2" y="10" rx="2" ry="2"/><path d="m17.92 14 3.5-3.5a2.24 2.24 0 0 0 0-3l-5-4.92a2.24 2.24 0 0 0-3 0L10 6"/><path d="M6 18h.01"/><path d="M10 14h.01"/><path d="M15 6h.01"/><path d="M18 9h.01"/>'
    ),
    "move": (
        '<path d="M12 2v20"/><path d="m15 19-3 3-3-3"/><path d="m19 9 3 3-3 3"/><path d="M2 12h20"/><path d="m5 9-3 3 3 3"/><path d="m9 5 3-3 3 3"/>'
    ),
    "waves": (
        '<path d="M2 12q2.5 2 5 0t5 0 5 0 5 0"/><path d="M2 19q2.5 2 5 0t5 0 5 0 5 0"/><path d="M2 5q2.5 2 5 0t5 0 5 0 5 0"/>'
    ),
    "layers": (
        '<path d="M12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83z"/><path d="M2 12a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 12"/><path d="M2 17a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 17"/>'
    ),
    "focus": (
        '<circle cx="12" cy="12" r="3"/><path d="M3 7V5a2 2 0 0 1 2-2h2"/><path d="M17 3h2a2 2 0 0 1 2 2v2"/><path d="M21 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 21H5a2 2 0 0 1-2-2v-2"/>'
    ),
    "box": (
        '<path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>'
    ),
    "maximize-2": (
        '<path d="M15 3h6v6"/><path d="m21 3-7 7"/><path d="m3 21 7-7"/><path d="M9 21H3v-6"/>'
    ),
    "film": (
        '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M7 3v18"/><path d="M3 7.5h4"/><path d="M3 12h18"/><path d="M3 16.5h4"/><path d="M17 3v18"/><path d="M17 7.5h4"/><path d="M17 16.5h4"/>'
    ),
}

_VIEWBOX = "0 0 24 24"


def icon_names():
    return sorted(_ICONS)


def svg(name, size=16, stroke_width=2, css_class="neo-icon"):
    """Return an inline SVG for a Lucide icon (stroke=currentColor)."""
    inner = _ICONS[name]
    return (f'<svg class="{css_class}" xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
            f'viewBox="{_VIEWBOX}" fill="none" stroke="currentColor" stroke-width="{stroke_width}" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{inner}</svg>')


def data_uri(name, stroke_width=2):
    """Return a url(...) data URI of the icon, usable as a CSS mask-image (stroke color is irrelevant for masks)."""
    inner = _ICONS[name].replace('"', "'")
    markup = (f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='{_VIEWBOX}' fill='none' stroke='black' "
              f"stroke-width='{stroke_width}' stroke-linecap='round' stroke-linejoin='round'>{inner}</svg>")
    return f'url("data:image/svg+xml,{quote(markup, safe="/:=,-.")}")'


def tab_icon_css(tab_icons, size="1em", stroke_width=2, gap="var(--neo-space-2, 8px)"):
    """CSS for tab buttons. ``tab_icons`` maps a tab's elem_id to a Lucide icon name."""
    rules = [
        ".neo-tab-icon-host { display: inline-flex; align-items: center; gap: %s; }" % gap,
    ]
    for elem_id, name in tab_icons.items():
        sel = f"#{elem_id}-button"
        rules.append(f"{sel} {{ display: inline-flex; align-items: center; gap: {gap}; }}")
        rules.append(
            f"{sel}::before {{ content: ''; flex: 0 0 auto; width: {size}; height: {size}; background-color: currentColor; "
            f"-webkit-mask: {data_uri(name, stroke_width)} center / contain no-repeat; "
            f"mask: {data_uri(name, stroke_width)} center / contain no-repeat; }}")
    return "\n".join(rules[1:])


def tab_icon_style(tab_icons, **kwargs):
    """<style> element (for gr.HTML) that applies tab_icon_css."""
    return f"<style>\n{tab_icon_css(tab_icons, **kwargs)}\n</style>"


# Navigation icons for the nested Keyframes / Output tabs (keys are tab elem_ids).
TAB_ICONS = {
    "deforum_kf_strength_tab": "zap",
    "deforum_kf_cfg_tab": "sliders-horizontal",
    "deforum_kf_seed_tab": "dices",
    "deforum_kf_motion_tab": "move",
    "deforum_kf_noise_tab": "waves",
    "deforum_kf_coherence_tab": "layers",
    "anti_blur_accord": "focus",
    "depth_warp_fov_tab": "box",
    "deforum_out_upscale_tab": "maximize-2",
    "deforum_out_frames_tab": "film",
}
