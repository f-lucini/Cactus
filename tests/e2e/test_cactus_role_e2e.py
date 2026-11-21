"""
End-to-end: a session on the optional cactus role (`role_name`).

Needs what test_devcontainer_e2e.py needs, plus CACTUS_E2E_ROLE: the name of a
role deployed from templates/cactus-agent-role.yaml in the account of
CACTUS_E2E_PROFILE, which trusts that profile's principal. Skipped otherwise.

AWS usage: sts:AssumeRole on that role with the `readonly` session policy
(AWS's ReadOnlyAccess on a role), reads from inside the container, one denied
sts:AssumeRole hop, and the revocation's inline policy on the role
(CactusRevokedSessions), which the session's next start tidies away once its
entries have expired.

    CACTUS_E2E=1 CACTUS_E2E_ROLE=CactusAgentRole pytest tests/e2e/test_cactus_role_e2e.py -v -s
"""

import json
import os

import pytest

from cactus.credentials import AWS_MOUNT
from cactus.session import load_metadata

from .conftest import PROFILE, new_workspace, running_session, wait_for

pytestmark = [pytest.mark.e2e, pytest.mark.aws]
ROLE = os.environ.get("CACTUS_E2E_ROLE", "")


@pytest.fixture(scope="module")
def session(aws_env, tmp_path_factory):
    if not ROLE:
        pytest.skip("set CACTUS_E2E_ROLE to a cactus role deployed in the e2e profile's account")
    workspace = new_workspace(tmp_path_factory, "e2e-role")
    default = "" if PROFILE == "default" else f"default_profile: {PROFILE}\n"
    config = (f"profiles: [{PROFILE}]\n{default}role_name: {ROLE}\n"
              "debug_renewal_seconds: 1790\nanalysis:\n  auto_minutes: 0\n")
    with running_session(aws_env, workspace, config) as state:
        yield state


def test_the_container_works_as_the_role(session):
    """Not the user's own identity: a role session named after the session, with the user as source identity."""
    identity = json.loads(session["container"].sh("aws sts get-caller-identity --output json").stdout)
    assert f":assumed-role/{ROLE}/session-" in identity["Arn"], identity
    assert identity["Arn"] != session["host_identity"]["Arn"]
    meta = load_metadata(session["layout"].session_dir(session["session_id"]))
    assert meta.roles[PROFILE].endswith(f":role/{ROLE}") and meta.role_session_name in identity["Arn"]
    assert meta.session_policies[PROFILE]["role"] is True
    assert meta.session_policies[PROFILE]["managed"] == ["arn:aws:iam::aws:policy/ReadOnlyAccess"]


def test_reads_are_allowed_and_a_hop_is_denied(session):
    container = session["container"]
    assert container.sh("aws iam list-roles --max-items 1 --output json", check=False).returncode == 0
    account = session["host_identity"]["Account"]
    hop = container.sh(f"aws sts assume-role --role-arn arn:aws:iam::{account}:role/{ROLE} "
                       f"--role-session-name session-hop", check=False)
    assert hop.returncode != 0 and "AccessDenied" in hop.stderr, hop.stderr


def test_rotation_assumes_the_role_again(session):
    session_dir = session["layout"].session_dir(session["session_id"])
    meta = wait_for(lambda: (m := load_metadata(session_dir)) and len(m.access_key_ids) >= 2 and m,
                    timeout=120, what="a second AccessKeyId in meta.json", interval=2)
    wait_for(lambda: json.loads(session["container"].sh(f"cat {AWS_MOUNT}/{PROFILE}.json").stdout)["AccessKeyId"]
             == meta.access_key_ids[-1], timeout=30, what="the container to see the new key")
    identity = json.loads(session["container"].sh("aws sts get-caller-identity --output json").stdout)
    assert f":assumed-role/{ROLE}/" in identity["Arn"]
