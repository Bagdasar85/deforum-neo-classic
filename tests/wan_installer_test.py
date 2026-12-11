"""Run the standard extension installer with a stub instead of pip."""

from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture(scope="session", autouse=True)
def start_server():
    pass


@pytest.mark.parametrize("forge_has_transformers", [True, False])
def test_standard_installer_uses_classic_requirements_only(monkeypatch, forge_has_transformers):
    repo = Path(__file__).resolve().parents[1]
    checked = []
    installed = []

    def is_installed(name):
        checked.append(name)
        return name == "transformers" and forge_has_transformers

    monkeypatch.setitem(sys.modules, "launch", SimpleNamespace(
        is_installed=is_installed, run_pip=lambda command, description: installed.append(command),
    ))
    runpy.run_path(str(repo / "install.py"))
    assert checked == ["numexpr", "matplotlib", "pandas", "av", "pims", "imageio_ffmpeg", "rich", "transformers"]
    assert installed == [f"install {name}" for name in checked[:-1]] + (
        [] if forge_has_transformers else ["install transformers>=4.36.0,<4.46.0"]
    )
