"""Job-scoped text-encoder result cache for the Classic (legacy) render core.

Boundary: the *raw encoder call* ``sd_model.get_learned_conditioning(texts)`` of an allow-listed diffusion engine
(Z-Image, SDXL). Forge's prompt parser, prompt scheduling (``[a:b:c]``), Steps handling and its own persistent cond
cache stay untouched and still run for every frame; only the repeated, latent/steps-independent text encoder forward
is replaced by a stored result. Forge's cache key additionally contains ``steps`` and the init-latent hash, which change
on (almost) every Deforum frame although the text embeddings do not depend on them.

Scope and ownership:
  * one ``JobConditioningCache`` per Deforum job (created and closed in ``run_deforum``), never shared;
  * attached as an *instance attribute* of the current engine object (no class or module patching); ``close()`` removes
    it, so the original bound method is active again. Nothing is persisted, nothing survives the job.
Enabled by default (Forge option ``deforum_conditioning_cache_enabled``, controlled in Overview, not part of the generation JSON).
"""
from collections import OrderedDict

import torch

OPTION_KEY = "deforum_conditioning_cache_enabled"
OPTION_DEFAULT = True

MAX_ENTRIES = 16               # one entry = one list of prompt texts for one engine call (a few MB at most)
MAX_BYTES = 256 * 1024 * 1024  # hard ceiling for stored tensors; oldest entries are evicted first (LRU)


def get_conditioning_cache_option(opts):
    return bool(opts.data.get(OPTION_KEY, OPTION_DEFAULT))


def job_precondition(enabled, animation_mode, experimental_core, mask_video, looper, controlnet):
    """Job eligibility: None when a cache may be created, else (report status, reason)."""
    if not enabled:
        return "OFF", None
    if animation_mode not in ("2D", "3D"):
        return "Unsupported", "animation mode"
    if experimental_core:
        return "Unsupported", "render core"
    for blocked, reason in ((mask_video, "Mask Video"), (looper, "Looper"), (controlnet, "ControlNet")):
        if blocked:
            return "Bypassed", reason
    return None


def cache_state(precondition, cache):
    """Outcome of one job. Actual participation (a hit or a miss) wins over anything seen for another model."""
    if precondition is not None:
        status, reason = precondition
    elif cache is not None and (cache.hits or cache.misses):
        status, reason = "ON", None
    elif cache is not None and cache.bypassed:
        status, reason = "Bypassed", ", ".join(sorted(cache.bypass_reasons)) or None
    elif cache is not None and cache.unsupported_model:
        status, reason = "Unsupported", "model family"
    else:
        status, reason = "Not used", "no conditioning requests"
    return {"status": status, "reason": reason} if reason else {"status": status}


def _engine_kind(model):
    """Positive allow-list by exact runtime class (no filename heuristics, no subclasses)."""
    try:
        from backend.diffusion_engine.zimage import ZImage
        from backend.diffusion_engine.sdxl import StableDiffusionXL
    except Exception:
        return None
    if type(model) is ZImage:
        return "zimage"
    if type(model) is StableDiffusionXL:
        return "sdxl"
    return None


def _clone(value):
    """Deep copy of an encoder result (tensor | list | tuple | dict); None if the structure is not understood."""
    if isinstance(value, torch.Tensor):
        return value.clone()
    if isinstance(value, (list, tuple)):
        items = [_clone(v) for v in value]
        return None if any(i is None for i in items) else type(value)(items)
    if isinstance(value, dict):
        items = {k: _clone(v) for k, v in value.items()}
        return None if any(i is None for i in items.values()) else items
    return None


def _nbytes(value):
    if isinstance(value, torch.Tensor):
        return value.numel() * value.element_size()
    if isinstance(value, (list, tuple)):
        return sum(_nbytes(v) for v in value)
    if isinstance(value, dict):
        return sum(_nbytes(v) for v in value.values())
    return 0


class JobConditioningCache:
    def __init__(self, max_entries=MAX_ENTRIES, max_bytes=MAX_BYTES):
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self._entries = OrderedDict()   # key -> (value, extra_generation_params_delta, nbytes)
        self._bytes = 0
        self._model = None
        self._wrapper = None
        self.hits = 0
        self.misses = 0
        self.bypassed = 0
        self.bypass_reasons = set()     # why requests took the original path (diagnostics only)
        self.unsupported_model = False  # a diffusion call was reached with an engine outside the allow-list
        self.closed = False

    # ------------------------------------------------------------------ attach / detach
    def ensure_attached(self):
        """Attach to the engine that is current *now* (called before every process_images); detach from a stale one."""
        if self.closed:
            return
        from modules import shared
        model = getattr(shared, "sd_model", None)
        if model is self._model:
            return
        self._detach()
        self._entries.clear()
        self._bytes = 0
        if model is None:
            return
        if _engine_kind(model) is None:
            self.unsupported_model = True
            return
        kind = _engine_kind(model)
        original = model.get_learned_conditioning  # bound method of the class

        def wrapper(prompt):
            return self._call(model, kind, original, prompt)

        model.get_learned_conditioning = wrapper
        self._model, self._wrapper = model, wrapper

    def _detach(self):
        model, wrapper = self._model, self._wrapper
        self._model = self._wrapper = None
        if model is not None and model.__dict__.get("get_learned_conditioning") is wrapper:
            del model.__dict__["get_learned_conditioning"]

    def close(self):
        """Restore the original method and drop every reference. Safe to call repeatedly."""
        self._detach()
        self._entries.clear()
        self._bytes = 0
        self.closed = True

    def summary(self):
        return f"hits={self.hits} misses={self.misses} bypassed={self.bypassed}"

    # ------------------------------------------------------------------ key
    def _key(self, model, kind, prompt):
        """Cache key, or None when this request cannot be proven safe (=> original path)."""
        from modules.shared import opts
        from modules import sd_models
        if isinstance(prompt, str) or not all(isinstance(t, str) for t in prompt):
            return None
        clip = model.forge_objects.clip
        patcher = clip.patcher
        if patcher.patches or getattr(patcher, "object_patches", None) or model.current_lora_hash != str([]):
            self.bypass_reasons.add("LoRA / patched text encoder")
            return None
        texts = tuple(str(t) for t in prompt)
        base = (kind, id(model), str(sd_models.model_data.forge_loading_parameters), texts)
        if kind == "zimage":
            # Qwen34BEngine consumes the texts only (template + tokenizer + encoder); no size/CFG/clip-skip inputs.
            return base
        # SDXL: embeddings depend on texts + clip skip + emphasis/backtrack options; size/crop only enter the vector.
        engines = (model.text_processing_engine_l, model.text_processing_engine_g)
        lowered = [t.lower() for t in texts]
        for engine in engines:                            # textual inversion: bypass when a loaded embedding is referenced
            emb = getattr(engine, "embeddings", None)
            if emb is None:
                return None
            if any(name.lower() in t for name in emb.word_embeddings for t in lowered):
                self.bypass_reasons.add("textual inversion")
                return None
        return base + (
            getattr(prompt, "width", None), getattr(prompt, "height", None),
            bool(getattr(prompt, "is_negative_prompt", False)),
            opts.sdxl_crop_left, opts.sdxl_crop_top, opts.sdxl_zero_neg,
            opts.emphasis, opts.comma_padding_backtrack, opts.CLIP_stop_at_last_layers,
            engines[0].clip_skip, engines[1].clip_skip,
        )

    # ------------------------------------------------------------------ the wrapped call
    def _call(self, model, kind, original, prompt):
        from backend.args import dynamic_args
        try:
            key = self._key(model, kind, prompt)
        except Exception:
            key = None
        if key is None:
            self.bypassed += 1
            if not self.bypass_reasons:
                self.bypass_reasons.add("request safety check")
            return original(prompt)

        entry = self._entries.get(key)
        if entry is not None:
            self._entries.move_to_end(key)
            self.hits += 1
            dynamic_args.last_extra_generation_params.update(entry[1])
            with torch.inference_mode():
                return _clone(entry[0])

        self.misses += 1
        before = dict(dynamic_args.last_extra_generation_params)
        out = original(prompt)
        after = dynamic_args.last_extra_generation_params
        delta = {k: v for k, v in after.items() if before.get(k) != v}
        try:
            with torch.inference_mode():
                stored = _clone(out)
            if stored is not None:
                size = _nbytes(stored)
                if size <= self.max_bytes:
                    self._entries[key] = (stored, delta, size)
                    self._bytes += size
                    while len(self._entries) > self.max_entries or self._bytes > self.max_bytes:
                        _, (_, _, old_size) = self._entries.popitem(last=False)
                        self._bytes -= old_size
        except Exception:
            pass                                          # never let caching break generation
        return out
