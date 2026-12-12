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


def async_png_precondition(enabled, animation_mode, experimental_core, store_frames_in_ram):
    """(report status, reason) when the configuration rules the writer out, else None. Same conditions as above."""
    if not enabled:
        return "OFF", None
    if animation_mode not in ("2D", "3D"):
        return "Unsupported", "animation mode"
    if experimental_core:
        return "Unsupported", "render core"
    if store_frames_in_ram:
        return "Bypassed", "RAM storage"
    return None


def async_png_state(precondition, writer=None, failed=False):
    """Outcome of one job: ON / OFF / Unsupported / Bypassed / Not used / Error, from the writer's own evidence.

    ``failed``: the writer could not be started, drained or shut down. Write failures are read from its statistics.
    """
    stats = writer.stats() if writer is not None else None
    if precondition is not None:
        status, reason = precondition
    elif failed or (stats and stats["writes_failed"]):
        status, reason = "Error", "writer error"
    elif stats and stats["writes_completed"]:
        status, reason = "ON", None
    else:
        status, reason = "Not used", "no frame writes"
    state = {"status": status}
    if reason:
        state["reason"] = reason
    if stats:
        state["writes_completed"] = stats["writes_completed"]
        state["writes_failed"] = stats["writes_failed"]
    return state
