"""
`cactus scan` on a real session (report.py run_report, cli.py scan).

A session on CACTUS_E2E_PROFILE makes a few read-only AWS calls from the
container (ec2:DescribeVpcs, s3:ListBuckets: both read-only, and allowed by a
PowerUserAccess ceiling as by ReadOnlyAccess) and stops. CloudTrail
delivers its events 5 to 15 minutes later, so the scan is run again every
minute, for up to SCAN_WAIT_MINUTES, until it finds them: by the session's
own access keys, under its own session name. `--level low` because the calls
are reads, which the default level leaves out; nothing is created.

Then, with CACTUS_E2E_MODEL=1, the analysis on Amazon Bedrock (Nova, one
tool-less call from the host): on CACTUS_E2E_BEDROCK_PROFILE, else the
`analysis.profile` of your own ~/.cactus/cactus.yaml; without either it is
skipped. The analysis in the Claude or Codex sandbox needs an agent login
and is covered by test_analysis_e2e.py.

Slow by nature: opt in with CACTUS_E2E_SLOW=1.

    CACTUS_E2E=1 CACTUS_E2E_SLOW=1 pytest tests/e2e/test_scan_e2e.py -v -s
    CACTUS_E2E=1 CACTUS_E2E_SLOW=1 CACTUS_E2E_MODEL=1 pytest tests/e2e/test_scan_e2e.py -v -s
"""

import json
import os
import time

import pytest

from cactus.config import Config
from cactus.session import load_metadata, session_role_name

from .conftest import PROFILE, ROLE_NAME, new_workspace, running_session, stop
from .session_helpers import cactus

pytestmark = [pytest.mark.e2e, pytest.mark.aws, pytest.mark.slow]

SCAN_WAIT_MINUTES = 20
EXPECTED = {"DescribeVpcs", "ListBuckets"}


def bedrock_settings() -> tuple:
    """(profile, region) the analysis may run Nova on, from the environment or your own config."""
    profile = os.environ.get("CACTUS_E2E_BEDROCK_PROFILE")
    region = os.environ.get("CACTUS_E2E_BEDROCK_REGION")
    if not profile:
        try:
            analysis = Config.load().analysis
        except ValueError:
            return None, None
        profile, region = analysis.profile, region or analysis.region
    return profile, region


def found_events(state: dict) -> set:
    """The event names the last scan put in evidence.json."""
    evidence = state["session_dir"] / "evidence.json"
    if not evidence.is_file():
        return set()
    return {e["name"] for e in json.loads(evidence.read_text(encoding="utf-8"))["cloudtrail"]["events"]}


@pytest.fixture(scope="module")
def scanned(aws_env, tmp_path_factory):
    """The session, its calls, its stop, and the scans until CloudTrail has delivered them."""
    if os.environ.get("CACTUS_E2E_SLOW") != "1":
        pytest.skip(f"waits up to {SCAN_WAIT_MINUTES} minutes for CloudTrail: set CACTUS_E2E_SLOW=1")
    workspace = new_workspace(tmp_path_factory, "e2e-scan")
    default = "" if PROFILE == "default" else f"default_profile: {PROFILE}\n"
    config = f"profiles: [{PROFILE}]\n{default}role_name: {ROLE_NAME}\nanalysis:\n  auto_minutes: 0\n"
    with running_session(aws_env, workspace, config) as state:
        container = state["container"]
        for call in ("aws ec2 describe-vpcs --output json", "aws s3api list-buckets --output json"):
            result = container.sh(call, check=False)
            assert result.returncode == 0, f"{call}: {result.stderr}"
        stop(state)
        config_file = workspace.parent / f"{workspace.name}.yaml"
        state["config_file"] = config_file

        deadline = time.time() + SCAN_WAIT_MINUTES * 60
        while True:
            scan = cactus("scan", state["session_id"], "--no-analysis", "--level", "low", "--no-notify",
                          "-c", str(config_file), timeout=600)
            state["scan"] = scan
            # A failed scan is not CloudTrail being late (lookup errors are warnings): no point waiting.
            if scan.returncode != 0 or EXPECTED <= found_events(state) or time.time() > deadline:
                break
            time.sleep(60)
        yield state


def test_the_scan_finds_the_sessions_calls(scanned):
    scan = scanned["scan"]
    assert scan.returncode == 0, scan.stdout + scan.stderr
    names = found_events(scanned)
    assert EXPECTED <= names, f"not in CloudTrail after {SCAN_WAIT_MINUTES} min: {EXPECTED - names}\n{scan.stdout}"

    evidence = json.loads((scanned["session_dir"] / "evidence.json").read_text(encoding="utf-8"))
    meta = load_metadata(scanned["session_dir"])
    ours = [e for e in evidence["cloudtrail"]["events"] if e["name"] in EXPECTED]
    # By this session's keys and name: another session on the same role is not mixed in.
    assert all(e["access_key_id"] in meta.access_key_ids for e in ours), ours
    assert all(e["session_name"] in (None, "", session_role_name(meta.session_id)) for e in ours), ours
    assert evidence["session"]["identity"], evidence["session"]
    assert "Identity:" in scan.stdout

    report = (scanned["session_dir"] / "report.md").read_text(encoding="utf-8")
    assert "skipped (--no-analysis)" in report
    assert (scanned["session_dir"] / "observed-policy.json").is_file()


@pytest.mark.model
def test_the_analysis_runs_on_bedrock(scanned):
    profile, region = bedrock_settings()
    if not profile:
        pytest.skip("no Bedrock profile for the analysis: set CACTUS_E2E_BEDROCK_PROFILE "
                    "(or analysis.profile in ~/.cactus/cactus.yaml)")
    if not EXPECTED <= found_events(scanned):
        pytest.skip("CloudTrail has not delivered the session's events (see the test above)")
    config = scanned["config_file"].with_name("e2e-scan-bedrock.yaml")
    config.write_text("analysis:\n  engine: bedrock\n"
                      f"  profile: {json.dumps(profile)}\n" + (f"  region: {json.dumps(region)}\n" if region else ""))
    scan = cactus("scan", scanned["session_id"], "--engine", "bedrock", "--level", "low", "--no-notify",
                  "-c", str(config), timeout=900)
    assert scan.returncode == 0, scan.stdout + scan.stderr
    report = (scanned["session_dir"] / "report.md").read_text(encoding="utf-8")
    assert "## Analysis (Amazon Bedrock" in report and "**Verdict:" in report, report[-2000:]
