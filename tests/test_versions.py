"""One version for Cactus and what ships with it: a release's version bump changes them all, or this fails."""

import json
import re
import tomllib
from pathlib import Path

from cactus import __version__

ROOT = Path(__file__).resolve().parent.parent
# The npm packages built from the checkout: the Web UI and the VS Code extension (the Extensions view shows its
# version, so it says which Cactus it came from). Their lockfiles repeat it.
PACKAGES = ("ui/web", "ui/vscode-extension")


def test_cactus_has_one_version():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["version"] == __version__
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)


def test_the_web_ui_and_the_extension_carry_cactus_s_version():
    for folder in PACKAGES:
        package = json.loads((ROOT / folder / "package.json").read_text(encoding="utf-8"))
        lock = json.loads((ROOT / folder / "package-lock.json").read_text(encoding="utf-8"))
        assert package["version"] == __version__, f"{folder}/package.json"
        assert lock["version"] == lock["packages"][""]["version"] == __version__, f"{folder}/package-lock.json"
