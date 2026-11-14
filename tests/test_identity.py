"""Who a session belonged to, resolved from what AWS recorded (src/identity.py)."""

import json
from datetime import datetime, timezone

from cactus.identity import (
    ORIGIN_ASSUME_ROLE_EVENT,
    ORIGIN_HOST_RECORD,
    ORIGIN_SOURCE_IDENTITY,
    ORIGIN_UNKNOWN,
    AssumeRoleRecord,
    collect_assume_role_events,
    issued_access_keys,
    read_assume_role,
    requested_session_name,
    requested_source_identity,
    resolve_identity,
    session_name_from_arn,
    source_identity_of,
)


SSO_ARN = "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Admin_abc/jane.doe"
OTHER_ARN = "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Admin_abc/mallory"


def assume_role_detail(access_key="ASIASESSION00000", session_name="claude-abc123",
                       caller=SSO_ARN, source_identity=None, principal_id="AROA1:jane.doe"):
    user_identity = {"arn": caller, "principalId": principal_id}
    if source_identity:
        user_identity["sourceIdentity"] = source_identity
    return {
        "eventName": "AssumeRole",
        "eventSource": "sts.amazonaws.com",
        "eventTime": "2026-09-22T10:00:00Z",
        "userIdentity": user_identity,
        "requestParameters": {"roleSessionName": session_name,
                              "roleArn": "arn:aws:iam::123456789012:role/CactusAgentRole"},
        "responseElements": {"credentials": {"accessKeyId": access_key}},
    }


def event(source_identity=""):
    return {"event_id": "e1", "name": "CreateBucket", "source_identity": source_identity}


class TestSessionNameFromArn:
    """
    The separator in an assumed-role ARN is `:assumed-role/`, not
    `/assumed-role/` - the segment before it ends with the account id and a
    colon. Looking for the wrong one silently finds nothing, which made the
    report's "is this our session's event?" filter pass everything through.
    """

    def test_the_session_name_is_the_last_segment(self):
        assert session_name_from_arn(
            "arn:aws:sts::123456789012:assumed-role/CactusAgentRole/claude-abc123") == "claude-abc123"

    def test_an_sso_role_session(self):
        assert session_name_from_arn(SSO_ARN) == "jane.doe"

    def test_anything_else_has_no_session_name(self):
        assert session_name_from_arn("arn:aws:iam::123456789012:user/jane.doe") == ""
        assert session_name_from_arn("arn:aws:sts::1:assumed-role/OnlyARole") == ""
        assert session_name_from_arn(None) == ""
        assert session_name_from_arn("") == ""


class TestReadingCloudTrail:
    def test_a_session_event_carries_it_under_session_context(self):
        """Measured against real CloudTrail: userIdentity.sessionContext.sourceIdentity."""
        assert source_identity_of(
            {"userIdentity": {"sessionContext": {"sourceIdentity": "jane.doe"}}}) == "jane.doe"
        assert source_identity_of({"userIdentity": {"sourceIdentity": "jane.doe"}}) == "jane.doe"
        assert source_identity_of({"userIdentity": {}}) is None
        assert source_identity_of({}) is None

    def test_the_assume_role_event_carries_it_in_request_parameters_instead(self):
        """
        The AssumeRole call records the value under requestParameters, NOT under
        userIdentity - looking only at userIdentity finds nothing and the report
        silently falls back to a weaker origin.
        """
        detail = assume_role_detail()
        detail["requestParameters"]["sourceIdentity"] = "jane.doe"
        assert source_identity_of(detail) is None
        assert requested_source_identity(detail) == "jane.doe"

        record = read_assume_role(detail, {"ASIASESSION00000"}, "claude-abc123")
        assert record.source_identity == "jane.doe"

    def test_a_requested_source_identity_on_a_FAILED_call_establishes_nothing(self):
        """Anyone may ask for any value; only a call STS accepted proves one."""
        detail = assume_role_detail()
        detail["requestParameters"]["sourceIdentity"] = "someone.else"
        detail["errorCode"] = "AccessDenied"
        assert requested_source_identity(detail) is None

    def test_a_chained_caller_that_already_had_one_is_still_read(self):
        detail = assume_role_detail(source_identity="jane.doe")
        assert read_assume_role(detail, {"ASIASESSION00000"}, "claude-abc123").source_identity == "jane.doe"

    def test_issued_access_keys_reads_the_response(self):
        assert issued_access_keys(assume_role_detail("ASIAKEY0000000000")) == {"ASIAKEY0000000000"}
        assert issued_access_keys({"responseElements": None}) == set()

    def test_requested_session_name(self):
        assert requested_session_name(assume_role_detail(session_name="claude-xyz")) == "claude-xyz"
        assert requested_session_name({"requestParameters": {}}) is None

    def test_only_assume_role_events_for_this_session_are_read(self):
        keys = {"ASIASESSION00000"}
        assert read_assume_role(assume_role_detail(), keys, "claude-abc123") is not None
        # Someone else's AssumeRole, in the same window: not ours.
        assert read_assume_role(assume_role_detail("ASIAOTHER0000000", "claude-zzz"), keys, "claude-abc123") is None
        # A different API call entirely.
        assert read_assume_role({"eventName": "GetCallerIdentity"}, keys, "claude-abc123") is None

    def test_a_failed_assume_role_is_still_ours_when_the_session_name_matches(self):
        """It issued no key, but it is evidence about this session, so it is kept."""
        detail = assume_role_detail(session_name="claude-abc123")
        detail["responseElements"] = None
        record = read_assume_role(detail, {"ASIASESSION00000"}, "claude-abc123")
        assert record is not None and record.caller_arn == SSO_ARN

    def test_control_characters_are_stripped_from_what_cloudtrail_returns(self):
        detail = assume_role_detail(caller="arn:aws:sts::1:assumed-role/R/ja\x1b[31mne")
        record = read_assume_role(detail, {"ASIASESSION00000"}, None)
        assert "\x1b" not in record.caller_arn


class TestResolveIdentity:
    def test_source_identity_wins_when_sts_stamped_one(self):
        identity = resolve_identity([event("jane.doe")], [])
        assert identity.source_identity == "jane.doe"
        assert identity.user == "jane.doe"
        assert identity.origin == ORIGIN_SOURCE_IDENTITY
        assert identity.trusted

    def test_a_source_identity_only_on_the_assume_role_event_is_still_the_strongest_origin(self):
        """
        The session's own events have not been delivered yet (CloudTrail takes
        ~15 minutes), but the AssumeRole event already proves the source identity.
        """
        records = [AssumeRoleRecord(SSO_ARN, "AROA1:jane.doe", "jane.doe", "claude-abc123", "ASIA1")]
        identity = resolve_identity([], records)
        assert identity.source_identity == "jane.doe"
        assert identity.origin == ORIGIN_SOURCE_IDENTITY
        assert identity.trusted

    def test_falls_back_to_the_assume_role_event(self):
        """No source identity: the AssumeRole event still says who got the credentials."""
        records = [AssumeRoleRecord(SSO_ARN, "AROA1:jane.doe", None, "claude-abc123", "ASIASESSION00000")]
        identity = resolve_identity([event()], records)
        assert identity.source_identity is None
        assert identity.caller_arn == SSO_ARN
        assert identity.user == "jane.doe"  # from the principalId
        assert identity.origin == ORIGIN_ASSUME_ROLE_EVENT
        assert identity.trusted

    def test_a_source_identity_stated_by_an_instances_role_is_only_a_claim(self):
        """Remote sessions, the role way: the instance, not a person, called AssumeRole and named the user."""
        instance = "arn:aws:sts::123456789012:assumed-role/CactusRemoteHost/i-0123456789abcdef0"
        records = [AssumeRoleRecord(instance, "AROA2:i-0123456789abcdef0", "jane.doe", "session-abc123", "ASIA1")]
        identity = resolve_identity([event("jane.doe")], records)
        assert identity.user == "jane.doe" and identity.origin == "stated_by_instance"
        assert not identity.trusted and "proves nothing" in identity.describe()

    def test_an_instance_caller_without_an_arn_is_still_only_a_claim(self):
        """
        A cross-account AssumeRole is recorded in the role's account with no caller ARN (only the principal id),
        and a lookup can find nothing at all: an instance named anywhere still makes the source identity a claim.
        """
        from cactus.identity import stating_instance

        records = [AssumeRoleRecord(None, "AROA2:i-0123456789abcdef0", "jane.doe", "session-abc123", "ASIA1")]
        identity = resolve_identity([event("jane.doe")], records)
        assert identity.origin == "stated_by_instance" and not identity.trusted
        assert identity.caller_principal_id == "AROA2:i-0123456789abcdef0"
        assert stating_instance(identity) == "i-0123456789abcdef0"

        instance = "arn:aws:sts::123456789012:assumed-role/CactusRemoteHost/i-0123456789abcdef0"
        recorded = resolve_identity([event("jane.doe")], [], host_caller_arns={"default": instance})
        assert recorded.origin == "stated_by_instance" and not recorded.trusted
        assert stating_instance(recorded) == "i-0123456789abcdef0"

    def test_who_launched_the_instance_settles_it(self):
        from cactus.identity import confirm_launcher, read_run_instances, stating_instance

        instance = "arn:aws:sts::123456789012:assumed-role/CactusRemoteHost/i-0123456789abcdef0"
        records = [AssumeRoleRecord(instance, "AROA2:i-0123456789abcdef0", "jane.doe", "session-abc123", "ASIA1")]
        launched = {"eventName": "RunInstances", "userIdentity": {"arn": SSO_ARN},
                    "responseElements": {"instancesSet": {"items": [{"instanceId": "i-0123456789abcdef0"}]}}}
        found = read_run_instances(launched, "i-0123456789abcdef0")
        assert read_run_instances(launched, "i-0fffffffffffffff0") is None
        identity = resolve_identity([event("jane.doe")], records)
        assert stating_instance(identity) == "i-0123456789abcdef0"
        confirm_launcher(identity, found, "i-0123456789abcdef0")
        assert identity.trusted and "launched that instance" in identity.describe()
        mallory = resolve_identity([event("jane.doe")], records)
        confirm_launcher(mallory, ("arn:aws:sts::123456789012:assumed-role/Ops/mallory", None), "i-0123456789abcdef0")
        assert not mallory.trusted and "mallory" in mallory.conflicts[0]

    def test_the_host_record_is_the_last_resort_and_says_so(self):
        """CloudTrail has not caught up: the answer is the host's, and it is not 'trusted'."""
        identity = resolve_identity([], [], {"default": "jane.doe"}, {"default": SSO_ARN})
        assert identity.user == "jane.doe"
        assert identity.origin == ORIGIN_HOST_RECORD
        assert not identity.trusted

    def test_nothing_anywhere(self):
        identity = resolve_identity([], [])
        assert identity.user is None and identity.origin == ORIGIN_UNKNOWN and not identity.trusted
        assert "unknown" in identity.describe()

    def test_two_source_identities_on_one_session_is_a_conflict(self):
        identity = resolve_identity([event("jane.doe"), event("mallory")], [])
        assert identity.conflicts and "more than one source identity" in identity.conflicts[0]
        assert not identity.trusted

    def test_two_callers_for_one_session_is_a_conflict(self):
        records = [
            AssumeRoleRecord(SSO_ARN, "AROA1:jane.doe", None, "claude-abc123", "ASIA1"),
            AssumeRoleRecord(OTHER_ARN, "AROA1:mallory", None, "claude-abc123", "ASIA2"),
        ]
        identity = resolve_identity([], records)
        assert identity.conflicts and "more than one caller" in identity.conflicts[0]
        assert not identity.trusted

    def test_one_identity_center_user_across_accounts_is_no_conflict(self):
        """A session over three accounts: each account's own SSO role issued its part, all for the same user."""
        def sso(account, suffix, user="jane.doe"):
            return (f"arn:aws:sts::{account}:assumed-role/AWSReservedSSO_AdministratorAccess_{suffix}/{user}")
        records = [AssumeRoleRecord(sso("111111111111", "aaa"), "AROA1:jane.doe", "jane.doe", "session-x", "ASIA1"),
                   AssumeRoleRecord(sso("222222222222", "bbb"), "AROA2:jane.doe", "jane.doe", "session-x", "ASIA2"),
                   AssumeRoleRecord(sso("333333333333", "ccc"), "AROA3:jane.doe", "jane.doe", "session-x", "ASIA3")]
        assert resolve_identity([], records).conflicts == []
        # Another user in one of the accounts is one, and so are two principals in the same account.
        mallory = AssumeRoleRecord(sso("222222222222", "bbb", "mallory"), "AROA2:mallory", "mallory", "session-x", "ASIA4")
        assert any("more than one caller" in c for c in resolve_identity([], records + [mallory]).conflicts)
        same_account = AssumeRoleRecord("arn:aws:sts::111111111111:assumed-role/Other/jane.doe", "AROA9:jane.doe",
                                        "jane.doe", "session-x", "ASIA5")
        assert any("more than one caller" in c for c in resolve_identity([], records + [same_account]).conflicts)

    def test_cloudtrail_disagreeing_with_the_host_record_is_reported_not_resolved(self):
        """The host record is this tool's own word; CloudTrail is AWS's. A mismatch is a finding."""
        records = [AssumeRoleRecord(OTHER_ARN, "AROA1:mallory", None, "claude-abc123", "ASIA1")]
        identity = resolve_identity([], records, host_caller_arns={"default": SSO_ARN})
        assert identity.caller_arn == OTHER_ARN  # CloudTrail's answer stands
        assert any("session record names" in c for c in identity.conflicts)
        assert not identity.trusted

    def test_a_source_identity_the_host_did_not_record_is_a_conflict(self):
        identity = resolve_identity([event("mallory")], [], host_source_identities={"default": "jane.doe"})
        assert any("stamped the source identity mallory" in c for c in identity.conflicts)

    def test_to_dict_carries_everything_the_report_shows(self):
        data = resolve_identity([event("jane.doe")], []).to_dict()
        assert data["user"] == "jane.doe" and data["origin"] == ORIGIN_SOURCE_IDENTITY
        assert data["trusted"] is True and data["conflicts"] == []


class FakeCloudTrail:
    """A LookupEvents client returning one page of prepared records."""

    def __init__(self, details, fail=False):
        self.details = details
        self.fail = fail
        self.calls = []

    def lookup_events(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("AccessDenied")
        return {"Events": [{"CloudTrailEvent": json.dumps(d)} for d in self.details]}


class TestCollectAssumeRoleEvents:
    def test_collects_and_deduplicates_across_regions(self):
        client = FakeCloudTrail([assume_role_detail(), {"eventName": "Other"}])
        records, warnings = collect_assume_role_events(
            lambda profile, region: client, [("default", "eu-west-1"), ("default", "us-east-1")],
            {"ASIASESSION00000"}, "claude-abc123",
            datetime(2026, 9, 22, tzinfo=timezone.utc), datetime(2026, 9, 22, 12, tzinfo=timezone.utc),
        )
        assert len(records) == 1 and records[0].caller_arn == SSO_ARN
        assert warnings == []
        assert len(client.calls) == 2
        assert client.calls[0]["LookupAttributes"] == [
            {"AttributeKey": "EventName", "AttributeValue": "AssumeRole"}]

    def test_a_failing_lookup_is_a_warning_not_an_error(self):
        """The identity then comes from the next source down; the report still runs."""
        records, warnings = collect_assume_role_events(
            lambda profile, region: FakeCloudTrail([], fail=True), [("default", "eu-west-1")],
            {"ASIA1"}, "claude-abc123",
            datetime(2026, 9, 22, tzinfo=timezone.utc), datetime(2026, 9, 22, 12, tzinfo=timezone.utc),
        )
        assert records == []
        assert len(warnings) == 1 and "AssumeRole lookup failed" in warnings[0]


def test_the_report_reads_who_launched_the_instance_with_the_remote_profile(tmp_path):
    import json as _json
    from types import SimpleNamespace

    from cactus.config import Layout
    from cactus.remote import RemoteState
    from cactus.report import verify_instance_launcher

    layout = Layout(base=tmp_path / ".cactus")
    RemoteState(id="r20300101-000000-abcdef", workspace="/w", ws_hash="h", profile="sandbox", region="eu-west-1",
                status="fetched", instance_id="i-0123456789abcdef0",
                launched_at="2030-01-01T10:00:00+00:00").save(layout)
    instance = "arn:aws:sts::123456789012:assumed-role/CactusRemoteHost/i-0123456789abcdef0"
    records = [AssumeRoleRecord(instance, "AROA2:i-0123456789abcdef0", "jane.doe", "session-abc123", "ASIA1")]
    launched = {"eventName": "RunInstances", "userIdentity": {"arn": SSO_ARN},
                "responseElements": {"instancesSet": {"items": [{"instanceId": "i-0123456789abcdef0"}]}}}
    asked = []
    client = SimpleNamespace(get_paginator=lambda name: SimpleNamespace(
        paginate=lambda **kw: [{"Events": [{"CloudTrailEvent": _json.dumps(launched)}]}]))
    identity = resolve_identity([event("jane.doe")], records)
    assert verify_instance_launcher(identity, layout, lambda p, r: asked.append((p, r)) or client) == []
    assert asked == [("sandbox", "eu-west-1")] and identity.trusted
    stranger = resolve_identity([event("jane.doe")], [AssumeRoleRecord(
        instance.replace("0123456789abcdef0", "0fffffffffffffff0"), "AROA2:x", "jane.doe", "s", "ASIA1")])
    assert "did not launch it" in verify_instance_launcher(stranger, layout, lambda p, r: client)[0]
