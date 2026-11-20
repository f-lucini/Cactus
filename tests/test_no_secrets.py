"""
No credential is ever committed: the platform test runs handle a Scaleway API
key and an SSH key (tests/infra/scripts/scaleway-mac.sh keeps them in the
home directory and refuses a path inside a git repository), and AWS keys are
everywhere in this tool's subject matter. This scans every file git tracks or
would add (untracked, not ignored) for what a real one looks like, so a key
that slipped into the tree fails the unit tests before it is pushed.

Placeholders stay possible: a private key block whose body is a few
characters, and ids that say what they are (EXAMPLE, TEST, a run of zeros).
"""

import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

PATTERNS = {
    # Scaleway: access keys are SCW + 17 characters; the secret is a UUID, recognisable only
    # where it is named (a CLI config line, an auth header, a variable).
    "Scaleway access key": re.compile(r"\bSCW[A-Z0-9]{17}\b"),
    "Scaleway secret key": re.compile(
        r"(?i)(secret_key\s*[:=]\s*|X-Auth-Token:\s*|SCW_SECRET_KEY\s*=\s*)['\"]?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"),
    "AWS access key": re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"),
    # A private key with a real body: a placeholder's body is a few characters, a real one hundreds.
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:\\n|\s)+[A-Za-z0-9+/=\s\\n]{100,}"),
}
# What the fixtures' fake ids carry (AKIAIOSFODNN7EXAMPLE, ASIAAGENT00000000001...); a real  # pragma: allowlist secret
# generated key never spells a word or six zeros in a row.
PLACEHOLDER = re.compile(r"EXAMPLE|TEST|0{6}", re.IGNORECASE)


def secrets_in(text: str) -> list[str]:
    return [what for what, pattern in PATTERNS.items()
            if any(not PLACEHOLDER.search(m.group(0)) for m in pattern.finditer(text))]


def candidate_files() -> list[Path]:
    try:
        listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                                cwd=REPO, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return [REPO / name for name in listed.decode().split("\0") if name]


def test_no_credential_in_the_repository():
    found = []
    for path in candidate_files():
        # This file's own samples below look real on purpose.
        if path == Path(__file__).resolve() or not path.is_file() or path.stat().st_size > 2_000_000:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binaries, such as images
        found += [f"{path.relative_to(REPO)}: {what}" for what in secrets_in(text)]
    assert not found, "credentials in the repository (remove them, and rotate them):\n" + "\n".join(found)


@pytest.mark.parametrize("text", [
    "access_key: SCWABCDEFGHJKMNPQRST",
    "secret_key: 3f1c2a9e-1b2c-4d5e-8f90-a1b2c3d4e5f6",  # real-looking on purpose: the pattern must catch it  # pragma: allowlist secret  gitleaks:allow
    "printf 'X-Auth-Token: 3f1c2a9e-1b2c-4d5e-8f90-a1b2c3d4e5f6'",  # real-looking on purpose  # pragma: allowlist secret  gitleaks:allow
    "aws_access_key_id = AKIAZ7Q2XRT5KW3MBQ1L",  # real-looking on purpose  # pragma: allowlist secret  gitleaks:allow
    "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW" * 3 + "\n",  # real-looking on purpose  # pragma: allowlist secret  gitleaks:allow
])
def test_the_patterns_catch_real_looking_keys(text):
    assert secrets_in(text), text


@pytest.mark.parametrize("text", [
    "-----BEGIN OPENSSH PRIVATE KEY-----\nnot-a-key\n-----END OPENSSH PRIVATE KEY-----\n",  # a test fixture, not a credential  # pragma: allowlist secret
    "AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE",  # a test fixture, not a credential  # pragma: allowlist secret
    "ASIAAGENT00000000001",  # a test fixture, not a credential  # pragma: allowlist secret
    "secret_key: <the secret>",
    'printf \'X-Auth-Token: %s\\n\' "$(setting SCW_SECRET_KEY secret_key)"',
])
def test_placeholders_are_allowed(text):
    assert not secrets_in(text), text
