"""Focused tests for the job-scoped conditioning cache; Forge is replaced by small stubs, no server needed."""
import importlib.util
import sys
import types
from pathlib import Path

import pytest
import torch

HELPERS = Path(__file__).resolve().parent.parent / "scripts" / "deforum_helpers"


class FakePatcher:
    def __init__(self):
        self.patches = {}
        self.object_patches = {}


class FakeEngine:
    """Stands in for ZImage; the encoder counts real calls and returns text-dependent tensors."""
    def __init__(self):
        self.calls = 0
        self.current_lora_hash = str([])
        self.forge_objects = types.SimpleNamespace(clip=types.SimpleNamespace(patcher=FakePatcher()))

    def get_learned_conditioning(self, prompt):
        self.calls += 1
        self.dynamic.last_extra_generation_params["Emphasis"] = "None"
        return [torch.full((1, 4), float(len(t) + sum(map(ord, t)) % 7)) for t in prompt]


class FakeSdxl(FakeEngine):
    def __init__(self):
        super().__init__()
        eng = lambda: types.SimpleNamespace(embeddings=types.SimpleNamespace(word_embeddings={"badstyle": 1}), clip_skip=1)
        self.text_processing_engine_l, self.text_processing_engine_g = eng(), eng()

    def get_learned_conditioning(self, prompt):
        self.calls += 1
        w, h = getattr(prompt, "width", 0), getattr(prompt, "height", 0)
        return {"crossattn": torch.full((1, 2), float(len(prompt[0]) + w)), "vector": torch.full((1, 2), float(h))}


class Cond(list):
    def __init__(self, items, **kw):
        super().__init__(items)
        self.__dict__.update(kw)


@pytest.fixture
def env(monkeypatch):
    dynamic = types.SimpleNamespace(last_extra_generation_params={})
    FakeEngine.dynamic = dynamic
    opts = types.SimpleNamespace(sdxl_crop_left=0, sdxl_crop_top=0, sdxl_zero_neg=False, emphasis="Original",
                                 comma_padding_backtrack=20, CLIP_stop_at_last_layers=1, data={})
    shared = types.ModuleType("modules.shared"); shared.opts = opts; shared.sd_model = None
    sd_models = types.ModuleType("modules.sd_models"); sd_models.model_data = types.SimpleNamespace(forge_loading_parameters={"ckpt": "a"})
    modules = types.ModuleType("modules"); modules.shared = shared; modules.sd_models = sd_models
    backend = types.ModuleType("backend"); args = types.ModuleType("backend.args"); args.dynamic_args = dynamic
    de = types.ModuleType("backend.diffusion_engine")
    zi = types.ModuleType("backend.diffusion_engine.zimage"); zi.ZImage = FakeEngine
    sx = types.ModuleType("backend.diffusion_engine.sdxl"); sx.StableDiffusionXL = FakeSdxl
    for name, mod in {"modules": modules, "modules.shared": shared, "modules.sd_models": sd_models, "backend": backend,
                      "backend.args": args, "backend.diffusion_engine": de, "backend.diffusion_engine.zimage": zi,
                      "backend.diffusion_engine.sdxl": sx}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    spec = importlib.util.spec_from_file_location("_cc_test", HELPERS / "conditioning_cache.py")
    cc = importlib.util.module_from_spec(spec); spec.loader.exec_module(cc)
    return types.SimpleNamespace(cc=cc, shared=shared, opts=opts, dynamic=dynamic, sd_models=sd_models)


def attach(env, model, **kw):
    env.shared.sd_model = model
    cache = env.cc.JobConditioningCache(**kw)
    cache.ensure_attached()
    return cache


def test_repeat_hits_and_values_equal(env):
    m = FakeEngine(); cache = attach(env, m)
    a = m.get_learned_conditioning(["hello"]); b = m.get_learned_conditioning(["hello"])
    assert m.calls == 1 and (cache.hits, cache.misses) == (1, 1)
    assert torch.equal(a[0], b[0]) and a[0] is not b[0]
    with torch.inference_mode():
        b[0].zero_()                                           # mutating a returned value cannot corrupt the cache
    assert torch.equal(m.get_learned_conditioning(["hello"])[0], a[0])


def test_prompt_change_and_return_to_earlier(env):
    m = FakeEngine(); attach(env, m)
    m.get_learned_conditioning(["A"]); m.get_learned_conditioning(["B"]); assert m.calls == 2
    m.get_learned_conditioning(["A"]); assert m.calls == 2


def test_positive_negative_and_metadata_do_not_alias(env):
    m = FakeSdxl(); attach(env, m)
    base = m.get_learned_conditioning(Cond(["x"], width=640, height=352, is_negative_prompt=False))
    for kw in (dict(width=640, height=352, is_negative_prompt=True), dict(width=704, height=352, is_negative_prompt=False),
               dict(width=640, height=384, is_negative_prompt=False)):
        n = m.calls; m.get_learned_conditioning(Cond(["x"], **kw)); assert m.calls == n + 1
    env.opts.sdxl_crop_top = 5; n = m.calls
    m.get_learned_conditioning(Cond(["x"], width=640, height=352, is_negative_prompt=False)); assert m.calls == n + 1
    env.opts.sdxl_crop_top = 0; n = m.calls
    again = m.get_learned_conditioning(Cond(["x"], width=640, height=352, is_negative_prompt=False)); assert m.calls == n
    assert torch.equal(again["crossattn"], base["crossattn"])


def test_clip_skip_model_params_lora_and_embeddings_bypass_or_miss(env):
    m = FakeSdxl(); cache = attach(env, m)
    p = lambda t: Cond([t], width=1, height=1)
    m.get_learned_conditioning(p("x")); n = m.calls
    env.opts.CLIP_stop_at_last_layers = 2; m.get_learned_conditioning(p("x")); assert m.calls == n + 1
    env.sd_models.model_data.forge_loading_parameters = {"ckpt": "b"}; m.get_learned_conditioning(p("x")); assert m.calls == n + 2
    m.forge_objects.clip.patcher.patches["k"] = 1                       # LoRA => original path every time
    m.get_learned_conditioning(p("x")); m.get_learned_conditioning(p("x")); assert m.calls == n + 4 and cache.bypassed == 2
    m.forge_objects.clip.patcher.patches.clear(); b = cache.bypassed
    m.get_learned_conditioning(p("a badstyle b")); m.get_learned_conditioning(p("a badstyle b"))
    assert cache.bypassed == b + 2                                      # referenced textual inversion => original path


def test_steps_do_not_matter_encoder_level_and_extra_params_replayed(env):
    m = FakeEngine(); attach(env, m)
    m.get_learned_conditioning(["a"]); env.dynamic.last_extra_generation_params.clear()
    m.get_learned_conditioning(["a"])                                     # hit: infotext param still replayed
    assert env.dynamic.last_extra_generation_params == {"Emphasis": "None"} and m.calls == 1


def test_unsupported_architecture_not_wrapped(env):
    class Other(FakeEngine): pass
    m = Other(); env.shared.sd_model = m
    cache = env.cc.JobConditioningCache(); cache.ensure_attached()
    assert "get_learned_conditioning" not in m.__dict__
    m.get_learned_conditioning(["a"]); m.get_learned_conditioning(["a"]); assert m.calls == 2 and cache.hits == 0


def test_capacity_bounded_entries_and_bytes(env):
    m = FakeEngine(); cache = attach(env, m, max_entries=3)
    for i in range(10): m.get_learned_conditioning([f"p{i}"])
    assert len(cache._entries) == 3
    m2 = FakeEngine(); cache2 = attach(env, m2, max_bytes=40)            # one result = 16 bytes
    for i in range(10): m2.get_learned_conditioning([f"q{i}"])
    assert cache2._bytes <= 40 and len(cache2._entries) <= 2


def test_close_restores_and_clears_state(env):
    m = FakeEngine(); cache = attach(env, m)
    m.get_learned_conditioning(["a"]); assert "get_learned_conditioning" in m.__dict__
    cache.close()
    assert "get_learned_conditioning" not in m.__dict__ and not cache._entries and cache._model is None
    m.get_learned_conditioning(["a"]); assert m.calls == 2              # original path, no stale hit
    cache.ensure_attached(); assert "get_learned_conditioning" not in m.__dict__   # closed cache never re-attaches
    cache.close()


def test_exception_in_job_restores_via_finally_pattern(env):
    m = FakeEngine()
    with pytest.raises(RuntimeError):
        cache = attach(env, m)
        try:
            m.get_learned_conditioning(["a"]); raise RuntimeError("cancel")
        finally:
            cache.close()
    assert "get_learned_conditioning" not in m.__dict__


def test_model_change_detaches_old_and_new_job_has_empty_cache(env):
    m1, m2 = FakeEngine(), FakeEngine(); cache = attach(env, m1)
    m1.get_learned_conditioning(["a"])
    env.shared.sd_model = m2; cache.ensure_attached()
    assert "get_learned_conditioning" not in m1.__dict__ and "get_learned_conditioning" in m2.__dict__
    m2.get_learned_conditioning(["a"]); assert m2.calls == 1            # no stale entry from m1
    cache.close()
    cache2 = attach(env, m2); m2.get_learned_conditioning(["a"]); assert m2.calls == 2   # second job: nothing carried over


def test_option_default_on_and_explicit_off(env):
    assert env.cc.get_conditioning_cache_option(env.opts) is True
    env.opts.data[env.cc.OPTION_KEY] = False
    assert env.cc.get_conditioning_cache_option(env.opts) is False
    env.opts.data[env.cc.OPTION_KEY] = True
    assert env.cc.get_conditioning_cache_option(env.opts) is True
