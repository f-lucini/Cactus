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

from cactus.policies import org_readonly_statements, readonly_statements, viewonly_statements

from .conftest import PROFILE

pytestmark = [pytest.mark.e2e, pytest.mark.aws, pytest.mark.network]

SERVICE_REFERENCE = "https://servicereference.us-east-1.amazonaws.com/"
MANAGED = {"readonly": "arn:aws:iam::aws:policy/ReadOnlyAccess",
           "viewonly": "arn:aws:iam::aws:policy/job-function/ViewOnlyAccess",
           "orgreadonly": "arn:aws:iam::aws:policy/AWSOrganizationsReadOnlyAccess"}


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


@pytest.mark.parametrize("name,statements", [("readonly", readonly_statements), ("viewonly", viewonly_statements),
                                             ("orgreadonly", org_readonly_statements)])
def test_never_wider_than_the_managed_policy(iam, service_actions, name, statements):
    managed = _granted_everywhere(iam, MANAGED[name])
    wider: dict[str, list[str]] = {}
    for pattern in statements()[0]["Action"]:
        matched = [a for a in service_actions(pattern.split(":")[0]) if fnmatch.fnmatchcase(a, pattern.lower())]
        assert matched, f"{name}: {pattern} matches no action of the service"
        extra = [a for a in matched if not any(fnmatch.fnmatchcase(a, m) for m in managed)]
        if extra:
            wider[pattern] = extra
    assert not wider, f"{name} grants what {MANAGED[name].rsplit('/', 1)[-1]} does not: {wider}"
