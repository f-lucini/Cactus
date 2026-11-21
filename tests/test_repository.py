"""The repository itself: what an edit from another system can silently break."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
# Run straight from the checkout (container-bin's are copied and made executable by the session).
SCRIPTS = ["install.sh", "tests/infra/scripts/*.sh", "tests/functional/get-aws-emulator.sh"]


@pytest.mark.skipif(shutil.which("git") is None or not (ROOT / ".git").exists(), reason="not a git checkout")
def test_scripts_stay_executable():
    """An editor on Windows (through \\\\wsl.localhost) writes files back without their executable bit."""
    listed = subprocess.run(["git", "ls-files", "-s", "--", *SCRIPTS], cwd=ROOT, capture_output=True, text=True,
                            check=True).stdout.splitlines()
    assert listed, "no script found"
    modes = {line.split("\t", 1)[1]: line.split()[0] for line in listed}
    assert {path for path, mode in modes.items() if mode != "100755"} == set()
