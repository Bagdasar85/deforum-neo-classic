"""Forge's restart-scoped preference for experimental Wan Video."""

from functools import lru_cache

WAN_OPTION_KEY = "deforum_enable_experimental_wan"
WAN_OPTION_DEFAULT = False
WAN_MODE = "Wan Video"
WAN_DISABLED_MESSAGE = (
    "Wan Video integration is disabled. Enable experimental Wan Video integration in Forge Settings and restart WebUI."
)


class WanDisabledError(ValueError):
    def __init__(self):
        super().__init__(WAN_DISABLED_MESSAGE)


@lru_cache(maxsize=1)
def wan_enabled():
    """Read the persisted option once per WebUI startup."""
    from modules.shared import opts

    return opts.data.get(WAN_OPTION_KEY, WAN_OPTION_DEFAULT) is True


def require_animation_mode(mode):
    if mode == WAN_MODE and not wan_enabled():
        raise WanDisabledError()
