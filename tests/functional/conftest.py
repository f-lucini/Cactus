"""
Functional tests on an emulated AWS: Moto (https://github.com/getmoto/moto)
answers boto3's calls in this process, so cactus's own code runs end to end
(CloudFormation stacks, IAM roles, STS sessions, revocation, EC2) with no
account, no network and no listener.

What Moto does not do: evaluate IAM. Every call is allowed, whatever the
session policy, the permissions boundary or a deny says; a policy's effect is
still checked only on real AWS (tests/e2e, `-m aws`). These tests check what
cactus asks AWS for and what it does with the answers.

Skipped when Moto is not installed (`pip install -e '.[dev]'` installs it).
"""

import os

import pytest

moto = pytest.importorskip("moto")

ACCOUNT = "123456789012"  # Moto's default account
REGION = "eu-west-1"
# The caller Moto reports for any access key: what a deploying profile's trust names.
CALLER_ARN = f"arn:aws:iam::{ACCOUNT}:user/moto"


@pytest.fixture
def emulated_aws(monkeypatch, tmp_path):
    """
    Moto, with host profiles of their own (`default`, `remote`) in files under
    tmp: the developer's ~/.aws and environment never reach these tests.
    """
    aws = tmp_path / "host-aws"
    aws.mkdir()
    (aws / "config").write_text(f"[default]\nregion = {REGION}\n[profile remote]\nregion = {REGION}\n")
    (aws / "credentials").write_text("[default]\naws_access_key_id = AKIAEXAMPLEDEFAULT\naws_secret_access_key = x\n"
                                     "[remote]\naws_access_key_id = AKIAEXAMPLEREMOTE\naws_secret_access_key = x\n")
    for name in list(os.environ):
        if name.startswith("AWS_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(aws / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(aws / "credentials"))
    with moto.mock_aws():
        yield aws


@pytest.fixture
def cactus_role(emulated_aws):
    """`cactus setup -p default=ReadOnlyAccess -t <the caller>`: the cactus role, deployed by its own stack."""
    import boto3

    from cactus import deploy

    plan, _notes = deploy.plan_from_flags(boto3.Session, permission="default=arn:aws:iam::aws:policy/ReadOnlyAccess",
                                          trust=CALLER_ARN)
    deploy.deploy(plan, boto3.Session, sleep=lambda _seconds: None)
    return plan
