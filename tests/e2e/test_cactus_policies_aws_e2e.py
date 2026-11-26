"""
End-to-end: Cactus's own `readonly` and `viewonly` are never wider than the
AWS managed policies a cactus role gets in their place (ReadOnlyAccess,
job-function/ViewOnlyAccess).

A pattern is compared action by action: AWS's Service Reference (public,
servicereference.us-east-1.amazonaws.com) lists every action of a service, and
each action a Cactus pattern matches must be granted on every resource by the
managed policy, read from IAM with the host profile. AWS adds actions all the
time, and a wildcard that was exact can come to take in a new one the managed
policy does not have yet: this test is what notices.

AWS calls: iam:GetPolicy and iam:GetPolicyVersion on the two managed policies
(read only). Internet: the Service Reference, one file per service.

    CACTUS_E2E=1 pytest tests/e2e/test_cactus_policies_aws_e2e.py -v
"""

import fnmatch
import json
import os
import urllib.request

import pytest

from cactus.policies import (JOB_FUNCTION_ARNS, job_function_statements, org_readonly_statements, readonly_statements,
                             viewonly_statements)

from .conftest import PROFILE

pytestmark = [pytest.mark.e2e, pytest.mark.aws, pytest.mark.network]

SERVICE_REFERENCE = "https://servicereference.us-east-1.amazonaws.com/"
MANAGED = {"readonly": "arn:aws:iam::aws:policy/ReadOnlyAccess",
           "viewonly": "arn:aws:iam::aws:policy/job-function/ViewOnlyAccess",
           "orgreadonly": "arn:aws:iam::aws:policy/AWSOrganizationsReadOnlyAccess",
           **JOB_FUNCTION_ARNS}


def _get_json(url: str):
    with urllib.request.urlopen(url, timeout=60) as response:  # nosec B310 (a fixed https URL of AWS's)
        return json.loads(response.read())


@pytest.fixture(scope="module")
def iam():
    if os.environ.get("CACTUS_E2E") != "1":
        pytest.skip("set CACTUS_E2E=1 to run the end-to-end tests")
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError
    client = boto3.Session(profile_name=PROFILE).client("iam")
    try:
        client.get_policy(PolicyArn=MANAGED["readonly"])
    except (BotoCoreError, ClientError) as e:
        pytest.skip(f"profile {PROFILE} cannot read AWS managed policies: {e}")
    return client


@pytest.fixture(scope="module")
def service_actions():
    try:
        index = {entry["service"]: entry["url"] for entry in _get_json(SERVICE_REFERENCE)}
    except OSError as e:
        pytest.skip(f"AWS's Service Reference is not reachable: {e}")
    cache: dict[str, list[str]] = {}

    def actions(service: str) -> list[str]:
        if service not in cache:
            cache[service] = [f"{service}:{a['Name']}".lower() for a in _get_json(index[service])["Actions"]]
        return cache[service]
    return actions


def _granted_everywhere(iam, arn: str) -> list[str]:
    """The managed policy's Allow patterns on every resource, unconditioned (lower case)."""
    version = iam.get_policy(PolicyArn=arn)["Policy"]["DefaultVersionId"]
    document = iam.get_policy_version(PolicyArn=arn, VersionId=version)["PolicyVersion"]["Document"]
    statements = document["Statement"] if isinstance(document["Statement"], list) else [document["Statement"]]
    patterns: list[str] = []
    for statement in statements:
        if statement.get("Effect") != "Allow" or "Condition" in statement or statement.get("Resource") not in ("*", ["*"]):
            continue
        action = statement.get("Action", [])
        patterns += [action] if isinstance(action, str) else action
    return [p.lower() for p in patterns]


def _offered() -> list[str]:
    """The AWS managed policies the start form offers for scoped credentials (job functions are a role's)."""
    from cactus.policies import CACTUS_POLICIES
    try:
        from api.routes.config import COMMON_POLICIES
    except ImportError:  # the Web UI's extras are not installed
        return []
    # Cactus's own are named in place of readonly, not beside it.
    return [p["value"] for p in COMMON_POLICIES
            if not p["value"].startswith("job-function/") and p["value"] not in CACTUS_POLICIES]


def test_every_offered_policy_fits_beside_readonly(iam):
    """
    Each policy the start form offers, named beside readonly, fits the session layer as it is read from
    IAM today (policies.compact_named leaves out what readonly already allows), with room for grants.
    """
    import boto3

    from cactus.config import PolicySpec
    from cactus.policies import INLINE_POLICY_MAX_CHARS, resolve_policy

    offered = _offered()
    if not offered:
        pytest.skip("the Web UI's extras are not installed")
    account = boto3.Session(profile_name=PROFILE).client("sts").get_caller_identity()["Account"]
    rooms = {}
    for name in offered:
        policy = resolve_policy(PolicySpec(managed=["readonly", name]), account, iam)
        rooms[name] = INLINE_POLICY_MAX_CHARS - len(policy.layers()[-1])
    assert all(room > 0 for room in rooms.values()), rooms


@pytest.mark.parametrize("named", [["readonly", "AWSLambda_FullAccess"], ["netadmin"], ["dbadmin"], ["sysadmin"]])
def test_sts_takes_the_session_layer(iam, named):
    """A compacted layer, and Cactus's parts of the job functions, are ones STS accepts; the credentials work."""
    import boto3

    from cactus.config import PolicySpec
    from cactus.credentials import profile_credentials, scoped_credentials
    from cactus.policies import resolve_policy

    session = boto3.Session(profile_name=PROFILE)
    region = session.region_name or "us-east-1"
    account = session.client("sts").get_caller_identity()["Account"]
    policy = resolve_policy(PolicySpec(managed=named), account, iam)

    def next_client(credentials):
        return boto3.Session(aws_access_key_id=credentials.access_key_id,
                             aws_secret_access_key=credentials.secret_access_key,
                             aws_session_token=credentials.session_token, region_name=region).client("sts")
    profile_credentials(session)  # temporary ones only, as a session's
    credentials = scoped_credentials(session.client("sts", region_name=region), policy.layers(), 900,
                                     "cactus-e2e-compact", next_client)
    assert next_client(credentials).get_caller_identity()["Account"] == account


@pytest.mark.parametrize("name,statements", [
    ("readonly", readonly_statements), ("viewonly", viewonly_statements), ("orgreadonly", org_readonly_statements),
    *((name, lambda name=name: job_function_statements(name)) for name in JOB_FUNCTION_ARNS)])
def test_never_wider_than_the_managed_policy(iam, service_actions, name, statements):
    # Beyond the first (an Allow on every resource), a statement is one of the managed policy's own, as it is.
    version = iam.get_policy(PolicyArn=MANAGED[name])["Policy"]["DefaultVersionId"]
    document = iam.get_policy_version(PolicyArn=MANAGED[name], VersionId=version)["PolicyVersion"]["Document"]
    theirs = [{k: v for k, v in s.items() if k != "Sid"} for s in
              (document["Statement"] if isinstance(document["Statement"], list) else [document["Statement"]])]
    for statement in statements()[1:]:
        assert statement in theirs, f"{name}: {statement} is not one of {MANAGED[name]}'s statements"
    managed = _granted_everywhere(iam, MANAGED[name])
    wider: dict[str, list[str]] = {}
    for pattern in statements()[0]["Action"]:
        matched = [a for a in service_actions(pattern.split(":")[0]) if fnmatch.fnmatchcase(a, pattern.lower())]
        assert matched, f"{name}: {pattern} matches no action of the service"
        extra = [a for a in matched if not any(fnmatch.fnmatchcase(a, m) for m in managed)]
        if extra:
            wider[pattern] = extra
    assert not wider, f"{name} grants what {MANAGED[name].rsplit('/', 1)[-1]} does not: {wider}"
