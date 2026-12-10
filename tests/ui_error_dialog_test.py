"""Focused tests for Deforum's settings-path error presentation."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "ui_error_dialog", Path(__file__).resolve().parents[1] / "scripts/deforum_helpers/ui_error_dialog.py"
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


@pytest.fixture(scope="session", autouse=True)
def start_server():
    yield


def test_json_clipboard_is_not_a_path_or_echoed():
    text = '{"secret": "' + "x" * 10000 + '"}'
    problem = mod.settings_path_error(text, "Paste & Load")
    assert "Copy JSON Path" in problem[1]
    page = mod.error_dialog_html(*problem)
    assert "secret" not in page and len(page) < 2000


def test_valid_quoted_path(tmp_path):
    path = tmp_path / "settings.txt"
    path.write_text("{}")
    assert mod.settings_path_error(str(path), "Load") is None
    assert mod.settings_path_error(f'"{path}"', "Load") is None


@pytest.mark.parametrize("value", [None, "", "\x00", "line1\nline2"])
def test_invalid_paths(value):
    assert mod.settings_path_error(value, "Load") is not None


def test_missing_file_and_escaping(tmp_path):
    problem = mod.settings_path_error(str(tmp_path / "<missing>.txt"), "Load")
    page = mod.error_dialog_html(*problem)
    assert "Settings file not found" in page
    assert "&lt;missing&gt;" not in page
    assert "<missing>" not in page


def test_dialog_details_are_bounded_and_reopenable():
    first = mod.error_dialog_html("Error", "Problem", "<script>" + "x" * 20000)
    second = mod.error_dialog_html("Error", "Problem", "<script>" + "x" * 20000)
    assert "<script>" not in first and "&lt;script&gt;" in first
    assert len(first) < 5000 and first != second
    assert "data-neo-error-close" in first and "data-neo-error-copy" in first


def test_arbitrary_clipboard_text_is_not_echoed():
    value = "private clipboard contents not a path"
    assert value not in mod.error_dialog_html(*mod.settings_path_error(value, "Paste & Load"))


def test_empty_details_are_hidden():
    assert "<details>" not in mod.error_dialog_html("Error", "Problem", "")
