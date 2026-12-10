"""Isolated option and activation regression tests; no Forge server needed."""
import importlib.util
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import pytest

HELPERS = Path(__file__).resolve().parent.parent / "scripts" / "deforum_helpers"


def load(name):
    spec = importlib.util.spec_from_file_location("_async_png_test_" + name, HELPERS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


options = load("async_png_options")


@pytest.fixture(scope="session", autouse=True)
def start_server():
    yield


@pytest.mark.parametrize("data, expected", [({}, True),
    ({options.ASYNC_PNG_OPTION_KEY: True}, True),
    ({options.ASYNC_PNG_OPTION_KEY: False}, False)])
def test_saved_preference(data, expected):
    assert options.get_async_png_option(SimpleNamespace(data=data)) is expected


def test_diagnostic_matches_writer_gate():
    writer = load("async_png_writer")
    for enabled, mode, experimental, ram in product(
        (True, False), ("2D", "3D", "Video Input", "Interpolation", "Wan Video"), (True, False), (True, False)
    ):
        reasons = options.async_png_disabled_reasons(enabled, mode, experimental, ram)
        assert (not reasons) == writer.should_use_async_png_writer(enabled, mode, experimental, ram)
