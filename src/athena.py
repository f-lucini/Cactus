"""
CloudTrail through Athena, in the organization's log archive account.

`cactus scan` normally calls CloudTrail LookupEvents once per member account
and region. That is fine for one session, but it only reaches back 90 days, it
cannot filter on anything but its five indexed attributes, and it costs one
round trip per access key per region. With `logging_account.athena.enabled` the
report instead runs a single query against the organizational trail's table in
the log archive account: every account and region at once, as far back as the
bucket goes, and with a real WHERE clause.

The trail, its bucket and the account are assumed to exist already; the Glue
database, table and Athena workgroup are deployed by `cactus setup` (the
`athena:` section of a setup file, templates/cactus-athena-audit.yaml).

Everything interpolated into the SQL is checked against a strict pattern first
(`_safe`), because some of it - the account ids, the access keys - is read from
a session record that an agent could have influenced.
"""

import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional  # noqa: F401  (Optional is used in signatures)

from .config import AthenaConfig
from .identity import session_name_from_arn

# What may be interpolated into the query. Anything else is a bug or an attack.
ACCESS_KEY_PATTERN = re.compile(r"^[A-Z0-9]{16,128}$")
ACCOUNT_PATTERN = re.compile(r"^\d{12}$")
SESSION_NAME_PATTERN = re.compile(r"^[A-Za-z0-9=,.@_-]{1,64}$")
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")

POLL_INTERVAL = 2.0
MAX_ROWS = 1000
# Partition projection makes a day range cheap, but a runaway window is still
# worth refusing: a session lasts at most a day or two.
MAX_PARTITION_DAYS = 14

TERMINAL_STATES = ("SUCCEEDED", "FAILED", "CANCELLED")

# The columns the report needs, in the order the rows come back.
COLUMNS = (
    "eventid", "eventtime", "eventsource", "eventname", "awsregion", "errorcode", "errormessage",
    "requestparameters", "useragent", "readonly", "recipientaccountid", "useridentity_arn",
    "source_identity", "access_key_id", "resource_arns",
)


class AthenaError(Exception):
    """The query could not be run, or did not finish."""


def _safe(value: Any, pattern: re.Pattern, what: str) -> str:
    text = str(value)
    if not pattern.match(text):
        raise AthenaError(f"{what}: {text!r} is not in the expected form; refusing to build a query with it")
    return text


def _quoted_list(values: Iterable[str], pattern: re.Pattern, what: str) -> str:
    cleaned = sorted({_safe(v, pattern, what) for v in values if v})
    if not cleaned:
        raise AthenaError(f"{what}: nothing to query for")
    return ", ".join(f"'{v}'" for v in cleaned)


def partition_filter(accounts: Iterable[str], start: datetime, end: datetime) -> str:
    """
    The partition predicate.

    `account_id` is an *injected* projected partition, so Athena requires an
    equality or IN filter on it - without one the query is rejected outright.
    The day range is spelled out rather than given as a BETWEEN because the
    year/month/day partitions are strings.
    """
    accounts_sql = _quoted_list(accounts, ACCOUNT_PATTERN, "account id")
    days = []
    day = start.astimezone(timezone.utc).date()
    last = end.astimezone(timezone.utc).date()
    if (last - day).days > MAX_PARTITION_DAYS:
        raise AthenaError(f"the session window spans more than {MAX_PARTITION_DAYS} days; "
                          "narrow it before querying Athena")
    while day <= last:
        days.append(f"(year='{day.year:04d}' AND month='{day.month:02d}' AND day='{day.day:02d}')")
        day += timedelta(days=1)
    return f"account_id IN ({accounts_sql}) AND ({' OR '.join(days)})"


def build_query(
    athena: AthenaConfig,
    accounts: Iterable[str],
    access_keys: Iterable[str],
    start: datetime,
    end: datetime,
    session_name: Optional[str] = None,
    include_read: bool = False,
    limit: int = MAX_ROWS,
) -> str:
    """
    The session's events.

    Matched on the access keys the session was issued, which is exact. The
    RoleSessionName is added as a second way in, so a key the host failed to
    record is still covered; it identifies the session, never the user.
    """
    database = _safe(athena.database, IDENTIFIER_PATTERN, "athena.database")
    table = _safe(athena.table, IDENTIFIER_PATTERN, "athena.table")
    keys_sql = _quoted_list(access_keys, ACCESS_KEY_PATTERN, "access key id")
    who = [f"useridentity.accesskeyid IN ({keys_sql})"]
    if session_name:
        name = _safe(session_name, SESSION_NAME_PATTERN, "role session name")
        who.append(f"useridentity.arn LIKE '%/{name}'")
    read_clause = "" if include_read else "\n      AND (readonly IS NULL OR lower(readonly) <> 'true')"
    return (
        f"SELECT eventid, eventtime, eventsource, eventname, awsregion,\n"  # every value is checked by _safe first  # nosec B608
        f"       errorcode, errormessage, requestparameters, useragent, readonly, recipientaccountid,\n"
        f"       useridentity.arn AS useridentity_arn,\n"
        f"       COALESCE(useridentity.sessioncontext.sourceidentity, useridentity.sourceidentity) AS source_identity,\n"
        f"       useridentity.accesskeyid AS access_key_id,\n"
        f"       array_join(transform(resources, r -> r.arn), ', ') AS resource_arns\n"
        f'  FROM "{database}"."{table}"\n'
        f" WHERE {partition_filter(accounts, start, end)}\n"
        f"      AND from_iso8601_timestamp(eventtime) BETWEEN"
        f" from_iso8601_timestamp('{_iso(start)}') AND from_iso8601_timestamp('{_iso(end)}')\n"
        f"      AND ({' OR '.join(who)})"
        f"{read_clause}\n"
        f" ORDER BY eventtime\n"
        f" LIMIT {int(limit)}"
    )


def build_assume_role_query(
    athena: AthenaConfig,
    accounts: Iterable[str],
    start: datetime,
    end: datetime,
    session_name: str,
    limit: int = 100,
) -> str:
    """
    The AssumeRole events that issued this session's credentials - the report's
    fallback proof of who the session belonged to (identity.py).

    The response's access key is inside `responseelements`, a JSON string in
    this table, so the match is on the requested RoleSessionName and the rows
    are filtered again in Python.
    """
    database = _safe(athena.database, IDENTIFIER_PATTERN, "athena.database")
    table = _safe(athena.table, IDENTIFIER_PATTERN, "athena.table")
    name = _safe(session_name, SESSION_NAME_PATTERN, "role session name")
    return (
        f"SELECT eventid, eventtime, eventsource, eventname, awsregion,\n"  # every value is checked by _safe first  # nosec B608
        f"       errorcode, errormessage, requestparameters, responseelements, useragent, readonly,\n"
        f"       recipientaccountid, useridentity.arn AS useridentity_arn,\n"
        f"       useridentity.principalid AS principal_id,\n"
        f"       COALESCE(useridentity.sessioncontext.sourceidentity, useridentity.sourceidentity) AS source_identity\n"
        f'  FROM "{database}"."{table}"\n'
        f" WHERE {partition_filter(accounts, start, end)}\n"
        f"      AND eventname = 'AssumeRole' AND eventsource = 'sts.amazonaws.com'\n"
        f"      AND from_iso8601_timestamp(eventtime) BETWEEN"
        f" from_iso8601_timestamp('{_iso(start)}') AND from_iso8601_timestamp('{_iso(end)}')\n"
        f"      AND requestparameters LIKE '%{name}%'\n"
        f" ORDER BY eventtime\n"
        f" LIMIT {int(limit)}"
    )


def _iso(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- running ----------------------------------------------------------------


@dataclass
class QueryResult:
    rows: list[dict[str, str]]
    query_execution_id: str
    scanned_bytes: int = 0
    warnings: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.warnings is None:
            self.warnings = []


def run_query(
    client: Any,
    query: str,
    athena: AthenaConfig,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.monotonic,
) -> QueryResult:
    """
    Start the query, wait for it, return its rows as dicts keyed by column name.

    Raises:
        AthenaError: the query failed, was cancelled, or did not finish within
            `athena.timeout_seconds`. A query left running is cancelled first,
            so a timeout does not keep scanning (and billing).
    """
    kwargs: dict[str, Any] = {
        "QueryString": query,
        "WorkGroup": _safe(athena.workgroup, IDENTIFIER_PATTERN, "athena.workgroup"),
        "QueryExecutionContext": {"Database": _safe(athena.database, IDENTIFIER_PATTERN, "athena.database")},
    }
    if athena.output_location:
        kwargs["ResultConfiguration"] = {"OutputLocation": athena.output_location}

    try:
        execution_id = client.start_query_execution(**kwargs)["QueryExecutionId"]
    except Exception as e:
        raise AthenaError(f"could not start the Athena query: {e}") from e

    deadline = now() + athena.timeout_seconds
    state, reason, scanned = "QUEUED", "", 0
    while True:
        try:
            execution = client.get_query_execution(QueryExecutionId=execution_id)["QueryExecution"]
        except Exception as e:
            raise AthenaError(f"could not poll the Athena query {execution_id}: {e}") from e
        status = execution.get("Status", {})
        state = status.get("State", "")
        reason = status.get("StateChangeReason", "")
        scanned = (execution.get("Statistics") or {}).get("DataScannedInBytes", 0)
        if state in TERMINAL_STATES:
            break
        if now() >= deadline:
            try:
                client.stop_query_execution(QueryExecutionId=execution_id)
            except Exception:  # best effort: the timeout below is raised either way  # nosec B110
                pass
            raise AthenaError(f"the Athena query {execution_id} did not finish within "
                              f"{athena.timeout_seconds}s (state {state}); it has been cancelled")
        sleep(POLL_INTERVAL)

    if state != "SUCCEEDED":
        raise AthenaError(f"the Athena query {execution_id} ended as {state}: {reason or 'no reason given'}")
    return QueryResult(rows=_fetch_rows(client, execution_id), query_execution_id=execution_id,
                       scanned_bytes=int(scanned or 0))


def _fetch_rows(client: Any, execution_id: str, max_rows: int = MAX_ROWS) -> list[dict[str, str]]:
    """Every page of results as dicts. The first row of the first page is the header."""
    rows: list[dict[str, str]] = []
    columns: list[str] = []
    token = None
    while len(rows) < max_rows:
        kwargs: dict[str, Any] = {"QueryExecutionId": execution_id, "MaxResults": 1000}
        if token:
            kwargs["NextToken"] = token
        try:
            response = client.get_query_results(**kwargs)
        except Exception as e:
            raise AthenaError(f"could not read the results of {execution_id}: {e}") from e
        result_set = response.get("ResultSet", {})
        if not columns:
            columns = [c["Name"] for c in
                       (result_set.get("ResultSetMetadata") or {}).get("ColumnInfo", [])]
        data_rows = result_set.get("Rows", [])
        if token is None and data_rows and columns and _is_header(data_rows[0], columns):
            data_rows = data_rows[1:]
        for row in data_rows:
            values = [cell.get("VarCharValue", "") for cell in row.get("Data", [])]
            rows.append(dict(zip(columns, values, strict=False)))
            if len(rows) >= max_rows:
                break
        token = response.get("NextToken")
        if not token:
            break
    return rows


def _is_header(row: dict[str, Any], columns: list[str]) -> bool:
    values = [cell.get("VarCharValue", "") for cell in row.get("Data", [])]
    return values == columns


# --- rows -> the report's event shape ---------------------------------------


def rows_to_events(rows: list[dict[str, str]], profile: str, clip: Callable[[str, int], str],
                   max_params: int, max_message: int,
                   profile_by_account: Optional[dict[str, str]] = None) -> list[dict[str, Any]]:
    """
    Athena rows in the same shape `report.normalise_event` produces, so the
    evidence, the deterministic findings and the report itself do not care
    which backend the events came from.

    One Athena query covers every account, so each row's `recipientaccountid`
    says where the event actually happened. `profile_by_account` maps that back
    to the session profile that reached it, which is what the report's `profile`
    column means on the LookupEvents path too; an account with no mapping is
    labelled by its id rather than by the logging account's profile, which is
    where the query ran, not where the event did.
    """
    events = []
    for row in rows:
        read_only = (row.get("readonly") or "").strip().lower()
        session_name = session_name_from_arn(row.get("useridentity_arn"))
        resources = [r.strip() for r in (row.get("resource_arns") or "").split(",") if r.strip()]
        account = row.get("recipientaccountid", "")
        events.append({
            "event_id": row.get("eventid", ""),
            "time": row.get("eventtime", ""),
            "profile": (profile_by_account or {}).get(account) or (f"account {account}" if account else profile),
            "region": row.get("awsregion", ""),
            "source": row.get("eventsource", ""),
            "name": row.get("eventname", ""),
            "read_only": True if read_only == "true" else (False if read_only == "false" else None),
            "error_code": row.get("errorcode", ""),
            "error_message": clip(row.get("errormessage", ""), max_message),
            "access_key_id": row.get("access_key_id", ""),
            "resources": resources[:20],
            "request_parameters": clip(row.get("requestparameters", ""), max_params),
            "user_agent": clip(row.get("useragent", ""), 120),
            "session_name": session_name,
            "source_identity": row.get("source_identity", "") or "",
            "is_session_event": True,  # the query already selected this session's rows
            "account": account,
        })
    return events


def client_for(config: Any, service: str = "athena") -> Any:
    """A boto3 client on the logging account's profile (imported lazily: boto3 is heavy)."""
    import boto3

    if not config.profile:
        raise AthenaError("logging_account.profile is not set")
    return boto3.Session(profile_name=config.profile, region_name=config.region).client(service)
