# DEF-FORGE-LEGACY-RENDER-01
# Forge Neo compatibility for the A1111-only `modules.lowvram` and `modules.sd_hijack` API that the legacy Deforum
# render code (render.py, rendering/util/memory_utils.py) calls ONLY when webui was started with --lowvram/--medvram.
# Neither module exists in Forge Neo: it has no A1111 low-VRAM hooks or text-encoder "hijack"; models are loaded and
# offloaded on demand by backend.memory_management (VRAM mode is chosen with Forge's own --lowvram etc. flags).
#
# Mapping (nothing here is used with default launch flags, because every call site is guarded by those flags):
#   lowvram.send_everything_to_cpu()  -> backend.memory_management.unload_all_models() + soft_empty_cache()
#                                        (frees VRAM for the depth model; Forge reloads the checkpoint on demand)
#   lowvram.setup_for_low_vram(...)   -> nothing to do: Forge re-applies its own VRAM mode when the model loads again
#   sd_hijack.model_hijack.(un)hijack -> nothing to do: Forge has no A1111 hijack layer
# Each call prints a one-line notice so this is never silent.
import types

_noticed = set()


def _notice(key, text):
    if key not in _noticed:
        _noticed.add(key)
        print(f"[Deforum/Forge Neo compat] {text}")


def _send_everything_to_cpu():
    from backend import memory_management as mm
    _notice("send", "lowvram.send_everything_to_cpu() -> unloading models via backend.memory_management (Forge reloads on demand)")
    mm.unload_all_models()
    mm.soft_empty_cache()


def _setup_for_low_vram(sd_model, use_medvram):
    _notice("setup", "lowvram.setup_for_low_vram() skipped: Forge Neo manages VRAM placement itself")


def _hijack(sd_model):
    _notice("hijack", "sd_hijack.model_hijack.hijack() skipped: no A1111 hijack layer in Forge Neo")


def _undo_hijack(sd_model):
    _notice("undo", "sd_hijack.model_hijack.undo_hijack() skipped: no A1111 hijack layer in Forge Neo")


lowvram = types.SimpleNamespace(send_everything_to_cpu=_send_everything_to_cpu, setup_for_low_vram=_setup_for_low_vram)
sd_hijack = types.SimpleNamespace(model_hijack=types.SimpleNamespace(hijack=_hijack, undo_hijack=_undo_hijack))