"""Single Forge option for the asynchronous PNG writer (not a generation JSON setting)."""

ASYNC_PNG_OPTION_KEY = "deforum_async_png_writer_enabled"
ASYNC_PNG_DEFAULT = True


def get_async_png_option(opts):
    """Use the persisted Forge value, or the same default as option registration."""
    return bool(opts.data.get(ASYNC_PNG_OPTION_KEY, ASYNC_PNG_DEFAULT))


def async_png_disabled_reasons(enabled, animation_mode, experimental_core, store_frames_in_ram):
    reasons = []
    if not enabled:
        reasons.append("Forge option disabled")
    if animation_mode not in ("2D", "3D"):
        reasons.append(f"unsupported animation mode: {animation_mode}")
    if experimental_core:
        reasons.append("Keyframe Distribution must be Off")
    if store_frames_in_ram:
        reasons.append("Store Frames in RAM enabled")
    return reasons
