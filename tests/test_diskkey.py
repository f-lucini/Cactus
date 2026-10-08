"""The remote instances' disk key (diskkey.py): who may use it, who may administer it, made or brought up to date."""

import json

import boto3
import pytest
from botocore.stub import Stubber

from cactus.diskkey import DiskKeyError, alias_for, ensure, key_policy, owner

SSO = "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Developers_0123456789abcdef/jane.doe@acme.example"
SSO_ID = "AROAEXAMPLEID:jane.doe@acme.example"


def test_an_identity_center_user_is_matched_alone():
    found = owner(SSO, SSO_ID)
    conditions = found["conditions"]
    # Any incarnation of the permission set's role (its id changes when it is made again)...
    assert conditions["ArnLike"]["aws:PrincipalArn"] == \
        "arn:aws:iam::123456789012:role/aws-reserved/sso.amazonaws.com/*AWSReservedSSO_Developers_*"
    # ...and only this user's sessions of it: others with the same permission set are kept out.
    assert conditions["StringLike"] == {"aws:userid": "*:jane.doe@acme.example"}
    assert conditions["StringEquals"] == {"aws:PrincipalAccount": "123456789012"}
    assert alias_for(found) == "alias/cactus-remote/jane-doe-acme-example"


def test_another_role_or_a_user():
    role = owner("arn:aws:sts::123456789012:assumed-role/Builder/session-1", "AROAX:session-1")
    assert role["conditions"]["ArnLike"]["aws:PrincipalArn"] == [
        "arn:aws:iam::123456789012:role/Builder", "arn:aws:iam::123456789012:role/*/Builder"]
    assert "StringLike" not in role["conditions"]  # a role's session names are its caller's choice
    user = owner("arn:aws:iam::123456789012:user/ci/jane", "AIDAX")
    assert user["conditions"]["ArnEquals"] == {"aws:PrincipalArn": "arn:aws:iam::123456789012:user/ci/jane"}
    with pytest.raises(DiskKeyError):
        owner("arn:aws:iam::123456789012:root", "123456789012")


def test_who_administers_it():
    found = owner(SSO, SSO_ID)
    by_sid = lambda policy: {s["Sid"]: s for s in policy["Statement"]}  # noqa: E731
    account = by_sid(key_policy(found, "account"))
    assert account["TheOwner"]["Action"] == "kms:*" and account["TheOwner"]["Principal"] == {"AWS": "*"}
    assert account["SpotRestarts"]["Condition"]["ArnEquals"]["aws:PrincipalArn"].endswith("AWSServiceRoleForEC2Spot")
    administration = account["Administration"]
    assert administration["Principal"] == {"AWS": "arn:aws:iam::123456789012:root"}
    assert not {"kms:Decrypt", "kms:CreateGrant", "kms:*"} & set(administration["Action"])  # manage, never use
    tagged = by_sid(key_policy(found, "tagged"))["Administration"]
    assert tagged["Condition"] == {"StringEquals": {"aws:PrincipalTag/cactus:key-admin": "true"}}
    assert set(by_sid(key_policy(found, "none"))) == {"TheOwner", "SpotRestarts"}
    with pytest.raises(DiskKeyError):
        key_policy(found, "everyone")


class FakeSession:
    def __init__(self, kms):
        self.kms = kms
        self.sts = type("Sts", (), {"get_caller_identity": lambda _self: {"Arn": SSO, "UserId": SSO_ID}})()

    def client(self, name):
        return {"kms": self.kms, "sts": self.sts}[name]


def kms_client():
    return boto3.client("kms", region_name="eu-west-1", aws_access_key_id="x", aws_secret_access_key="y")


def test_made_the_first_time():
    kms = kms_client()
    stub = Stubber(kms)
    stub.add_client_error("describe_key", "NotFoundException")
    arn = "arn:aws:kms:eu-west-1:123456789012:key/0123abcd-0000-4000-8000-000000000001"
    stub.add_response("create_key", {"KeyMetadata": {"KeyId": "0123abcd-0000-4000-8000-000000000001", "Arn": arn}})
    stub.add_response("create_alias", {}, {"AliasName": "alias/cactus-remote/jane-doe-acme-example",
                                           "TargetKeyId": "0123abcd-0000-4000-8000-000000000001"})
    with stub:
        assert ensure(FakeSession(kms), "account", say=lambda _: None) == arn


def test_its_policy_follows_the_setting():
    kms = kms_client()
    arn = "arn:aws:kms:eu-west-1:123456789012:key/0123abcd-0000-4000-8000-000000000001"
    metadata = {"KeyMetadata": {"KeyId": "0123abcd-0000-4000-8000-000000000001", "Arn": arn, "KeyState": "Enabled"}}
    stub = Stubber(kms)
    stub.add_response("describe_key", metadata)
    stub.add_response("get_key_policy", {"Policy": json.dumps(key_policy(owner(SSO, SSO_ID), "account"))})
    stub.add_response("put_key_policy", {}, {"KeyId": "0123abcd-0000-4000-8000-000000000001", "PolicyName": "default",
                                             "Policy": json.dumps(key_policy(owner(SSO, SSO_ID), "none"))})
    stub.add_response("describe_key", {"KeyMetadata": {**metadata["KeyMetadata"], "KeyState": "PendingDeletion"}})
    with stub:
        assert ensure(FakeSession(kms), "none", say=lambda _: None) == arn
        with pytest.raises(DiskKeyError, match="PendingDeletion"):
            ensure(FakeSession(kms), "none", say=lambda _: None)
