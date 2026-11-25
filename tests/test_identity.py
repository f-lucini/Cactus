"""Who a session belonged to: the GetScopedCredentials events that issued its keys (identity.py)."""

import json
from datetime import datetime, timezone

from cactus.identity import (
    ORIGIN_HOST_RECORD,
    ORIGIN_ISSUE_EVENT,
    ORIGIN_UNKNOWN,
    IssueRecord,
    caller_person,
    collect_issue_events,
    read_issue,
    resolve_identity,
    session_name_from_arn,
    source_identity_of,
)

USER_ARN = "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Dev_0123456789abcdef/jane.doe"
KEY = "ASIASESSIONKEY1"


def issue_event(key=KEY, arn=USER_ARN, description="0123", error=None):
    """A GetScopedCredentials event as CloudTrail records it (the shape measured in November 2026)."""
    event = {
        "eventName": "GetScopedCredentials", "eventSource": "sts.amazonaws.com",
        "eventTime": "2026-11-20T17:47:43Z",
        "userIdentity": {"type": "AssumedRole", "arn": arn, "principalId": "AROAEXAMPLE:jane.doe",
                         "accessKeyId": "ASIAPARENT1", "onBehalfOf": {"userId": "u-1"}},
        "requestParameters": {"policy": "{}", "scopedSessionDescription": description},
        "responseElements": None if error else {
            "credentials": {"accessKeyId": key, "sessionToken": "t", "expiration": "Nov 20, 2026, 6:17:43 PM"},
            "scopedPoliciesCount": 2},
    }
    if error:
        event["errorCode"] = error
    return event


class TestReadIssue:
    def test_the_event_that_issued_a_session_key(self):
        record = read_issue(issue_event(), {KEY}, "0123")
        assert record == IssueRecord(caller_arn=USER_ARN, caller_principal_id="AROAEXAMPLE:jane.doe",
                                     description="0123", access_key_id=KEY,
                                     time="2026-11-20T17:47:43Z", failed=False)

    def test_a_key_of_another_session_is_not_this_ones(self):
        """Anyone may write the same description: a successful issue counts only by its key."""
        assert read_issue(issue_event(key="ASIAOTHER1"), {KEY}, "0123") is None

    def test_a_failed_issue_is_found_by_its_description(self):
        record = read_issue(issue_event(error="AccessDenied"), {KEY}, "0123")
        assert record is not None and record.failed and record.access_key_id is None

    def test_other_events_are_ignored(self):
        assert read_issue({**issue_event(), "eventName": "GetSessionToken"}, {KEY}, None) is None
        assert read_issue({**issue_event(), "eventSource": "iam.amazonaws.com"}, {KEY}, None) is None

    def test_a_cactus_role_s_assume_role_issues_the_key_too(self):
        """On the optional cactus role, AssumeRole issued the key: its caller is the user, as with scoping."""
        event = {**issue_event(), "eventName": "AssumeRole",
                 "requestParameters": {"roleArn": "arn:aws:iam::123456789012:role/CactusAgentRole",
                                       "roleSessionName": "session-0123", "sourceIdentity": "jane.doe"}}
        record = read_issue(event, {KEY}, ["0123", "session-0123"])
        assert record.caller_arn == USER_ARN and record.description == "session-0123"
        failed = read_issue({**event, "errorCode": "AccessDenied", "responseElements": None}, {KEY},
                            ["0123", "session-0123"])
        assert failed is not None and failed.failed

    def test_layers_scoped_by_the_role_session_are_not_the_issuer(self):
        """
        Guards scoped onto a cactus role's session: GetScopedCredentials called by the role session issued the
        last key. Its caller is the session itself; the AssumeRole by the user, matched on the role's key, is
        the issue that names who the user is.
        """
        role_session = "arn:aws:sts::123456789012:assumed-role/CactusAgentRole/session-0123"
        names = ["0123", "session-0123"]
        layer = issue_event(key=KEY, arn=role_session)
        assume = {**issue_event(key="ASIAROLEKEY1"), "eventName": "AssumeRole",
                  "requestParameters": {"roleSessionName": "session-0123"}}
        assert read_issue(layer, {KEY, "ASIAROLEKEY1"}, names) is None
        records = [r for r in (read_issue(e, {KEY, "ASIAROLEKEY1"}, names) for e in (layer, assume)) if r]
        identity = resolve_identity(records, {"default": USER_ARN})
        assert identity.caller_arn == USER_ARN and not identity.conflicts
        # Another role session's call is not this one's: kept, and shown as a second caller.
        other = issue_event(key=KEY, arn="arn:aws:sts::123456789012:assumed-role/CactusAgentRole/session-9999")
        assert read_issue(other, {KEY}, names) is not None

    def test_what_cloudtrail_recorded_is_clipped(self):
        record = read_issue(issue_event(arn="arn:aws:sts::1:assumed-role/R/" + "x\n" * 400), {KEY}, None)
        assert len(record.caller_arn) <= 256 and "\n" not in record.caller_arn


class TestResolve:
    def test_the_issuing_caller_is_the_user(self):
        identity = resolve_identity([read_issue(issue_event(), {KEY}, None)], {"default": USER_ARN})
        assert identity.origin == ORIGIN_ISSUE_EVENT and identity.trusted
        assert identity.user == "jane.doe" and not identity.conflicts
        assert "GetScopedCredentials, or AssumeRole" in identity.describe()

    def test_two_people_behind_one_session_is_a_conflict(self):
        other = "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Dev_0123456789abcdef/john.roe"
        records = [read_issue(issue_event(), {KEY, "ASIAKEY2"}, None),
                   read_issue(issue_event(key="ASIAKEY2", arn=other), {KEY, "ASIAKEY2"}, None)]
        identity = resolve_identity(records)
        assert identity.conflicts and not identity.trusted

    def test_the_same_user_in_two_accounts_is_no_conflict(self):
        """Each account scopes down its own principal: different ARNs, one person."""
        other = USER_ARN.replace("123456789012", "210987654321").replace("_Dev_", "_Admin_")
        records = [read_issue(issue_event(), {KEY, "ASIAKEY2"}, None),
                   read_issue(issue_event(key="ASIAKEY2", arn=other), {KEY, "ASIAKEY2"}, None)]
        assert resolve_identity(records).conflicts == []

    def test_cloudtrail_contradicting_the_host_record_is_said(self):
        identity = resolve_identity([read_issue(issue_event(), {KEY}, None)],
                                    {"default": USER_ARN.replace("jane.doe", "john.roe")})
        assert identity.conflicts and "session record" in identity.conflicts[0]

    def test_nothing_in_cloudtrail_falls_back_to_the_host_record(self):
        identity = resolve_identity([], {"default": USER_ARN})
        assert identity.origin == ORIGIN_HOST_RECORD and not identity.trusted and identity.user == "jane.doe"

    def test_failed_issues_identify_nobody(self):
        identity = resolve_identity([read_issue(issue_event(error="AccessDenied"), set(), "0123")])
        assert identity.origin == ORIGIN_UNKNOWN and identity.user is None


class TestHelpers:
    def test_caller_person(self):
        assert caller_person(USER_ARN) == "identity-center:jane.doe"
        assert caller_person("arn:aws:sts::1:assumed-role/Ops/build") == "assumed-role/Ops/build"

    def test_session_name_from_arn(self):
        assert session_name_from_arn(USER_ARN) == "jane.doe"
        assert session_name_from_arn("arn:aws:iam::1:user/x") == ""

    def test_a_users_own_source_identity_is_read(self):
        detail = {"userIdentity": {"sessionContext": {"sourceIdentity": "jane"}}}
        assert source_identity_of(detail) == "jane" and source_identity_of({}) is None


class FakeTrail:
    def __init__(self, pages):
        self.pages, self.calls = list(pages), []

    def lookup_events(self, **kwargs):
        self.calls.append(kwargs)
        return self.pages.pop(0)


def test_collect_looks_up_issues_by_name_and_keeps_the_sessions():
    page = {"Events": [{"CloudTrailEvent": json.dumps(issue_event())},
                       {"CloudTrailEvent": json.dumps(issue_event(key="ASIAOTHER1"))},
                       {"CloudTrailEvent": "not json"}]}
    trail = FakeTrail([page])
    start = datetime(2026, 11, 20, 17, 0, tzinfo=timezone.utc)
    records, warnings = collect_issue_events(lambda profile, region: trail, [("default", "eu-west-1")], {KEY},
                                             "0123", start, start)
    assert [r.access_key_id for r in records] == [KEY] and warnings == []
    assert trail.calls[0]["LookupAttributes"] == [{"AttributeKey": "EventName",
                                                   "AttributeValue": "GetScopedCredentials"}]


def test_a_failed_lookup_is_a_warning():
    def broken(profile, region):
        raise RuntimeError("no network")
    start = datetime(2026, 11, 20, 17, 0, tzinfo=timezone.utc)
    records, warnings = collect_issue_events(broken, [("default", "eu-west-1")], {KEY}, None, start, start)
    assert records == [] and "GetScopedCredentials lookup failed for profile default" in warnings[0]
