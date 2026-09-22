"""Querying the organizational trail through Athena (cactus/athena.py)."""

from datetime import datetime, timezone

import pytest

from cactus.athena import (
    AthenaError,
    QueryResult,
    build_assume_role_query,
    build_query,
    partition_filter,
    rows_to_events,
    run_query,
)
from cactus.config import AthenaConfig


START = datetime(2026, 9, 21, 22, 0, tzinfo=timezone.utc)
END = datetime(2026, 9, 22, 2, 0, tzinfo=timezone.utc)
ACCOUNTS = ["123456789012"]
KEYS = ["ASIASESSION00000"]


def config(**overrides):
    defaults = {"enabled": True, "database": "cactus_cloudtrail_db", "table": "cloudtrail_logs",
                "workgroup": "cactus-audit"}
    return AthenaConfig(**{**defaults, **overrides})


def clip(text, limit):
    return text if len(text) <= limit else text[:limit] + "..."


class TestPartitionFilter:
    def test_account_id_is_always_filtered_because_the_partition_is_injected(self):
        """Athena rejects a query over an injected partition that does not filter on it."""
        sql = partition_filter(ACCOUNTS, START, END)
        assert "account_id IN ('123456789012')" in sql

    def test_every_day_the_window_spans_is_listed(self):
        sql = partition_filter(ACCOUNTS, START, END)
        assert "(year='2026' AND month='09' AND day='21')" in sql
        assert "(year='2026' AND month='09' AND day='22')" in sql

    def test_a_runaway_window_is_refused(self):
        far = datetime(2026, 12, 31, tzinfo=timezone.utc)
        with pytest.raises(AthenaError, match="more than"):
            partition_filter(ACCOUNTS, START, far)

    def test_no_accounts_is_refused_rather_than_scanning_everything(self):
        with pytest.raises(AthenaError, match="nothing to query for"):
            partition_filter([], START, END)


class TestSqlSafety:
    """Account ids and access keys come from a session record; they never reach SQL unchecked."""

    def test_an_injected_account_id_is_refused(self):
        with pytest.raises(AthenaError, match="account id"):
            build_query(config(), ["123' OR '1'='1"], KEYS, START, END)

    def test_an_injected_access_key_is_refused(self):
        with pytest.raises(AthenaError, match="access key id"):
            build_query(config(), ACCOUNTS, ["ASIA'; DROP TABLE x--"], START, END)

    def test_an_injected_session_name_is_refused(self):
        with pytest.raises(AthenaError, match="role session name"):
            build_query(config(), ACCOUNTS, KEYS, START, END, session_name="claude-x' OR '1'='1")

    def test_an_injected_table_name_is_refused(self):
        with pytest.raises(AthenaError, match="athena.table"):
            build_query(config(table='logs" UNION SELECT'), ACCOUNTS, KEYS, START, END)


class TestBuildQuery:
    def test_the_session_is_matched_on_its_access_keys(self):
        sql = build_query(config(), ACCOUNTS, KEYS, START, END)
        assert "useridentity.accesskeyid IN ('ASIASESSION00000')" in sql
        assert 'FROM "cactus_cloudtrail_db"."cloudtrail_logs"' in sql

    def test_the_session_name_is_a_second_way_in(self):
        sql = build_query(config(), ACCOUNTS, KEYS, START, END, session_name="claude-abc123")
        assert "useridentity.arn LIKE '%/claude-abc123'" in sql

    def test_read_events_are_excluded_unless_asked_for(self):
        assert "lower(readonly) <> 'true'" in build_query(config(), ACCOUNTS, KEYS, START, END)
        assert "lower(readonly) <> 'true'" not in build_query(config(), ACCOUNTS, KEYS, START, END,
                                                              include_read=True)

    def test_the_source_identity_is_selected_from_wherever_cloudtrail_put_it(self):
        sql = build_query(config(), ACCOUNTS, KEYS, START, END)
        assert "useridentity.sessioncontext.sourceidentity" in sql
        assert "useridentity.sourceidentity" in sql

    def test_the_assume_role_query_looks_for_this_session_name(self):
        sql = build_assume_role_query(config(), ACCOUNTS, START, END, "claude-abc123")
        assert "eventname = 'AssumeRole'" in sql
        assert "requestparameters LIKE '%claude-abc123%'" in sql
        assert "responseelements" in sql  # the issued key is matched in Python


class FakeAthena:
    def __init__(self, states, rows=None, columns=None):
        self.states = list(states)
        self.rows = rows or []
        self.columns = columns or []
        self.started = []
        self.stopped = []

    def start_query_execution(self, **kwargs):
        self.started.append(kwargs)
        return {"QueryExecutionId": "q-1"}

    def get_query_execution(self, QueryExecutionId):
        state = self.states.pop(0) if self.states else "SUCCEEDED"
        return {"QueryExecution": {"Status": {"State": state, "StateChangeReason": "because"},
                                   "Statistics": {"DataScannedInBytes": 2048}}}

    def stop_query_execution(self, QueryExecutionId):
        self.stopped.append(QueryExecutionId)

    def get_query_results(self, **kwargs):
        header = {"Data": [{"VarCharValue": c} for c in self.columns]}
        data = [{"Data": [{"VarCharValue": r.get(c, "")} for c in self.columns]} for r in self.rows]
        return {"ResultSet": {"ResultSetMetadata": {"ColumnInfo": [{"Name": c} for c in self.columns]},
                              "Rows": [header, *data]}}


class TestRunQuery:
    def test_a_successful_query_returns_its_rows_without_the_header(self):
        client = FakeAthena(["RUNNING", "SUCCEEDED"], rows=[{"eventid": "e1"}], columns=["eventid"])
        result = run_query(client, "SELECT 1", config(), sleep=lambda s: None)
        assert result.rows == [{"eventid": "e1"}]
        assert result.scanned_bytes == 2048
        assert client.started[0]["WorkGroup"] == "cactus-audit"

    def test_the_configured_output_location_is_used_when_set(self):
        client = FakeAthena(["SUCCEEDED"], columns=["eventid"])
        run_query(client, "SELECT 1", config(output_location="s3://bucket/prefix/"), sleep=lambda s: None)
        assert client.started[0]["ResultConfiguration"]["OutputLocation"] == "s3://bucket/prefix/"

    def test_no_output_location_leaves_it_to_the_workgroup(self):
        client = FakeAthena(["SUCCEEDED"], columns=["eventid"])
        run_query(client, "SELECT 1", config(), sleep=lambda s: None)
        assert "ResultConfiguration" not in client.started[0]

    def test_a_failed_query_is_an_error_with_its_reason(self):
        client = FakeAthena(["FAILED"])
        with pytest.raises(AthenaError, match="ended as FAILED: because"):
            run_query(client, "SELECT 1", config(), sleep=lambda s: None)

    def test_a_query_that_overruns_is_cancelled_not_just_abandoned(self):
        """An abandoned query keeps scanning, and keeps billing."""
        client = FakeAthena(["RUNNING"] * 50)
        clock = iter([0.0] + [1000.0] * 50)
        with pytest.raises(AthenaError, match="did not finish"):
            run_query(client, "SELECT 1", config(timeout_seconds=10), sleep=lambda s: None,
                      now=lambda: next(clock))
        assert client.stopped == ["q-1"]


class TestRowsToEvents:
    def test_rows_take_the_shape_the_rest_of_the_report_expects(self):
        rows = [{
            "eventid": "e1", "eventtime": "2026-09-22T01:00:00Z", "eventsource": "s3.amazonaws.com",
            "eventname": "CreateBucket", "awsregion": "eu-west-1", "errorcode": "", "errormessage": "",
            "requestparameters": '{"bucketName":"b"}', "useragent": "aws-cli/2",
            "readonly": "false", "recipientaccountid": "123456789012",
            "useridentity_arn": "arn:aws:sts::1:assumed-role/CactusAgentRole/claude-abc123",
            "source_identity": "jane.doe", "access_key_id": "ASIASESSION00000",
            "resource_arns": "arn:aws:s3:::b, arn:aws:s3:::b/*",
        }]
        [event] = rows_to_events(rows, "logging", clip, 800, 400)
        assert event["name"] == "CreateBucket" and event["read_only"] is False
        assert event["session_name"] == "claude-abc123"
        assert event["source_identity"] == "jane.doe"
        assert event["resources"] == ["arn:aws:s3:::b", "arn:aws:s3:::b/*"]
        assert event["account"] == "123456789012"
        assert event["is_session_event"] is True

    def test_an_unknown_readonly_stays_unknown(self):
        [event] = rows_to_events([{"readonly": ""}], "logging", clip, 800, 400)
        assert event["read_only"] is None

    def test_long_request_parameters_are_clipped(self):
        [event] = rows_to_events([{"requestparameters": "x" * 5000}], "logging", clip, 100, 50)
        assert len(event["request_parameters"]) <= 103
