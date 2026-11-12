"""The remote instances' disk key (diskkey.py): who may use it, who may only delete it, made or brought up to date."""

import json

import boto3
import pytest
from botocore.stub import Stubber

from cactus.diskkey import DELETE_ACTIONS, DiskKeyError, alias_for, disk_key, ensure, key_policy, owner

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


def test_the_owner_uses_it_spot_restarts_with_it_the_account_only_deletes_it():
    by_sid = {s["Sid"]: s for s in key_policy(owner(SSO, SSO_ID))["Statement"]}
    assert set(by_sid) == {"TheOwner", "SpotRestartUse", "SpotRestartGrant", "TheAccountMayDeleteIt"}
    assert by_sid["TheOwner"]["Action"] == "kms:*" and by_sid["TheOwner"]["Principal"] == {"AWS": "*"}
    spot = "AWSServiceRoleForEC2Spot"
    assert by_sid["SpotRestartUse"]["Condition"]["ArnEquals"]["aws:PrincipalArn"].endswith(spot)
    assert "kms:CreateGrant" not in by_sid["SpotRestartUse"]["Action"]  # CreateGrant is the next statement, scoped
    grant = by_sid["SpotRestartGrant"]
    assert grant["Action"] == "kms:CreateGrant" and grant["Condition"]["Bool"] == {"kms:GrantIsForAWSResource": "true"}
    # On demand needs no service access at all: the key is then the owner's alone.
    on_demand = {s["Sid"] for s in key_policy(owner(SSO, SSO_ID), allow_spot=False)["Statement"]}
    assert on_demand == {"TheOwner", "TheAccountMayDeleteIt"}
    account = by_sid["TheAccountMayDeleteIt"]
    assert account["Principal"] == {"AWS": "arn:aws:iam::123456789012:root"} and account["Action"] == DELETE_ACTIONS
    # Whoever the account allows can end its cost; never use it, grant it, or change who may.
    assert "kms:ScheduleKeyDeletion" in DELETE_ACTIONS
    assert not {"kms:Decrypt", "kms:Encrypt", "kms:CreateGrant", "kms:PutKeyPolicy", "kms:EnableKey", "kms:*"} \
        & set(DELETE_ACTIONS)


class FakeSession:
    region_name = "eu-west-1"

    def __init__(self, kms):
        self.kms = kms
        self.sts = type("Sts", (), {"get_caller_identity": lambda _self: {"Arn": SSO, "UserId": SSO_ID}})()

    def client(self, name):
        return {"kms": self.kms, "sts": self.sts}[name]


def kms_client():
    return boto3.client("kms", region_name="eu-west-1", aws_access_key_id="x", aws_secret_access_key="y")


def test_made_the_first_time_and_remembered(tmp_path):
    kms = kms_client()
    stub = Stubber(kms)
    stub.add_client_error("describe_key", "NotFoundException")
    arn = "arn:aws:kms:eu-west-1:123456789012:key/0123abcd-0000-4000-8000-000000000001"
    stub.add_response("create_key", {"KeyMetadata": {"KeyId": "0123abcd-0000-4000-8000-000000000001", "Arn": arn}})
    stub.add_response("create_alias", {}, {"AliasName": "alias/cactus-remote/jane-doe-acme-example",
                                           "TargetKeyId": "0123abcd-0000-4000-8000-000000000001"})
    record = tmp_path / "disk-keys.json"
    with stub:
        assert ensure(FakeSession(kms), say=lambda _: None, record=record) == arn
    assert json.loads(record.read_text()) == {
        "123456789012/eu-west-1/alias/cactus-remote/jane-doe-acme-example": arn}
    assert oct(record.stat().st_mode & 0o777) == "0o600"


def test_a_key_whose_alias_was_taken_is_not_left_behind(tmp_path):
    """Two starts at once: the second's alias is refused, and its key, found by nothing, would be billed for ever."""
    kms = kms_client()
    stub = Stubber(kms)
    stub.add_client_error("describe_key", "NotFoundException")
    arn = "arn:aws:kms:eu-west-1:123456789012:key/0123abcd-0000-4000-8000-000000000002"
    stub.add_response("create_key", {"KeyMetadata": {"KeyId": "0123abcd-0000-4000-8000-000000000002", "Arn": arn}})
    stub.add_client_error("create_alias", "AlreadyExistsException")
    stub.add_response("schedule_key_deletion", {}, {"KeyId": arn, "PendingWindowInDays": 7})
    record = tmp_path / "disk-keys.json"
    with stub:
        with pytest.raises(DiskKeyError, match="AlreadyExists"):
            ensure(FakeSession(kms), say=lambda _: None, record=record)
        stub.assert_no_pending_responses()
    assert not record.exists()


def test_a_session_key_on_demand_omits_the_spot_statement(tmp_path):
    kms = kms_client()
    arn = "arn:aws:kms:eu-west-1:123456789012:key/0123abcd-0000-4000-8000-00000000cafe"
    stub = Stubber(kms)
    stub.add_client_error("describe_key", "NotFoundException")  # no kept key: a per-session one is made
    captured = {}
    stub.add_response("create_key", {"KeyMetadata": {"KeyId": "k", "Arn": arn}})
    real = kms.create_key
    kms.create_key = lambda **kw: captured.update(kw) or real(**kw)
    with stub:
        key, own = disk_key(FakeSession(kms), "cactus", say=lambda _: None, record=tmp_path / "disk-keys.json",
                            remote_id="r1", spot=False)
    assert key == arn and own is True
    sids = {s["Sid"] for s in json.loads(captured["Policy"])["Statement"]}
    assert sids == {"TheOwner", "TheAccountMayDeleteIt"}  # no service may use an on-demand session's key


def test_a_key_this_computer_did_not_make_is_refused(tmp_path):
    """Someone made a key under the alias first, with a grant of their own that a new policy would not remove."""
    kms = kms_client()
    arn = "arn:aws:kms:eu-west-1:123456789012:key/0123abcd-0000-4000-8000-00000000beef"
    stub = Stubber(kms)
    stub.add_response("describe_key", {"KeyMetadata": {"KeyId": "0123abcd-0000-4000-8000-00000000beef", "Arn": arn,
                                                       "KeyState": "Enabled"}})
    with stub, pytest.raises(DiskKeyError, match="did not make"):
        ensure(FakeSession(kms), say=lambda _: None, record=tmp_path / "disk-keys.json")
    stub.assert_no_pending_responses()  # and its policy was not touched


def test_an_older_policy_is_brought_up_to_date_and_a_disabled_key_refused(tmp_path):
    kms = kms_client()
    arn = "arn:aws:kms:eu-west-1:123456789012:key/0123abcd-0000-4000-8000-000000000001"
    record = tmp_path / "disk-keys.json"
    record.write_text(json.dumps({"123456789012/eu-west-1/alias/cactus-remote/jane-doe-acme-example": arn}))
    metadata = {"KeyMetadata": {"KeyId": "0123abcd-0000-4000-8000-000000000001", "Arn": arn, "KeyState": "Enabled"}}
    stub = Stubber(kms)
    stub.add_response("describe_key", metadata)
    stub.add_response("get_key_policy", {"Policy": json.dumps({"Version": "2012-10-17", "Statement": []})})
    stub.add_response("put_key_policy", {}, {"KeyId": "0123abcd-0000-4000-8000-000000000001", "PolicyName": "default",
                                             "Policy": json.dumps(key_policy(owner(SSO, SSO_ID)))})
    stub.add_response("describe_key", {"KeyMetadata": {**metadata["KeyMetadata"], "KeyState": "PendingDeletion"}})
    stub.add_response("describe_key", {"KeyMetadata": {**metadata["KeyMetadata"], "KeyState": "PendingDeletion"}})
    with stub:
        assert ensure(FakeSession(kms), say=lambda _: None, record=record) == arn
        with pytest.raises(DiskKeyError, match="PendingDeletion"):
            ensure(FakeSession(kms), say=lambda _: None, record=record)
        # A start only looks for a kept key: one being deleted is none, and the session gets its own.
        said = []
        assert ensure(FakeSession(kms), say=said.append, record=record, make=False) is None
        assert "PendingDeletion" in said[0]
