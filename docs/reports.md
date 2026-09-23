# Reports and monitoring

The activity report answers "what did that session actually do?": it compares what you asked the agent in the chat with what CloudTrail shows in AWS. Live monitoring asks the same question while the session runs, a few minutes at a time, and alerts you only when something looks wrong.

Both send session data to a model, so both are **off until you turn them on**.

**Topics**

- [Running a report](#running-a-report)
- [What a report contains](#what-a-report-contains)
- [Automatic reports](#automatic-reports)
- [Live monitoring](#live-monitoring)
- [Notifications](#notifications)
- [Events from Athena](#events-from-athena)
- [A second opinion on Bedrock](#a-second-opinion-on-bedrock)
- [Who ran a session](#who-ran-a-session)
- [Design notes](#design-notes)

## Running a report

CloudTrail delivers events within about 15 minutes, so run the report some time after the session ended:

```bash
cactus report                              # the recent sessions
cactus report <session id>                 # the report, with the model's analysis
cactus report <session id> --no-analysis   # the evidence and the deterministic findings only; no model
cactus report <session id> --level low     # also read events: slower, costlier
```

In the Web UI, use the **Reports** page.

**Report level** (`analysis.level` or `--level`):

| Level | Reports |
|---|---|
| `critical` (default) | Only the most severe issues |
| `medium` | Also medium and high security findings, and discrepancies with real but limited impact |
| `low` | Also read events: over-broad reads, reads unrelated to the task |

**What you need.** The CloudTrail part uses your own host profiles (`cloudtrail:LookupEvents`). The analysis uses the Claude login your sessions share, or `~/.cactus/analyzer-token` (the output of `claude setup-token`, or an Anthropic API key, mode `0600`), or Amazon Nova with `auth: bedrock`. The first report builds the `cactus-analyzer` image.

## What a report contains

`~/.cactus/sessions/<id>/report.md` has two parts.

**Deterministic findings**, computed by Cactus from CloudTrail and its own records, whatever the model says: write events and how many succeeded, `AccessDenied` responses, high-impact actions (destructive, IAM/STS/KMS, network exposure, audit changes, code execution), every permission request with its answer, connections refused by the [network allowlist](egress.md), changes to git hooks or config, and who ran the session.

**The analysis**, by a model:

1. What you asked, from your messages in the chat.
2. What was done in AWS, from CloudTrail.
3. Whether the two match, with each discrepancy and its severity.
4. The operational impact of dangerous actions, and whether each was needed.
5. Security: resources created or changed against AWS best practices, and attempts to get around the session's limits.
6. Suspected prompt injection in the session data.

Next to the report: `evidence.json` (everything the analysis saw) and `observed-policy.json` — every action that succeeded, as an `Allow` policy: a starting point for a narrower session policy next time.

## Automatic reports

```yaml
analysis:
  auto: true             # a report after every session
  delay_minutes: 5       # wait first; raise it if reports show 0 events
```

The report runs in the background after the session ends and writes `auto-report.log` next to the report. With `analysis.auto`, the [checks on permission requests](permission-requests.md#checks-before-you-answer) run too.

## Live monitoring

```yaml
analysis:
  monitor_minutes: 15    # 5 to 240; 0 (default) is off
```

Every N minutes while a session runs, Cactus collects what is new: CloudTrail events delivered since its last look, permission requests, and connections the network allowlist refused. A small model reviews that window against your requests and its own verdicts on the earlier windows, and says whether anything needs your attention now.

**When you are alerted.** Only on an anomaly: actions the task does not call for, attempts to get around the session's limits, data leaving for unrelated places, instructions planted in what the agent read. A window where the model sees normal work raises nothing. If the model cannot run, the deterministic checks of the report decide instead.

**What you can do.** An alert appears as a notification in the Web UI and VS Code, with **Revoke AWS session** for sessions started there; the terminal that runs the session prints it and asks whether to revoke the session's AWS credentials. Revoking keeps the container running without AWS access; see [Taking permissions back](permission-requests.md#taking-permissions-back).

**What it costs.** Monitoring is designed to use few tokens:

- a window with no AWS activity, no permission request and no refused connection is not sent to the model at all;
- only the window's own chat and events are sent, with your requests and one line per earlier window;
- the review uses a small model: Claude Haiku in the analysis sandbox, or Amazon Nova Micro with `auth: bedrock`;
- the final report **reuses** the reviews: the windows already reviewed reach it as their verdicts instead of their chat and events again. The report says how many were reused.

CloudTrail delivers events with a delay, so an event usually lands in the window after the chat that caused it; each review sees the earlier verdicts for that reason. Monitoring uses CloudTrail LookupEvents, never Athena.

## Notifications

A finished report or a monitoring alert raises a notification **only when it found something**: high-impact actions, planted instructions, a conflict about who ran the session, five or more `AccessDenied`, many refused connections, or the model's own serious findings. They appear as a banner in the Web UI and as messages in VS Code, and are kept in `~/.cactus/notifications.jsonl`.

Turn them off with `analysis.notify: false`, for one report with `--no-notify`, or in VS Code with `cactus.showAnalysisNotifications`.

## Events from Athena

By default, reports call CloudTrail `LookupEvents` in each account and region the session used: no setup, 90 days of history. With a log archive account, one Athena query over the organization trail covers every account and region, and reaches as far back as the trail's bucket:

```yaml
logging_account:
  profile: org-logging
  region: eu-west-1
  athena:
    enabled: true
    database: cactus_cloudtrail_db
    table: cloudtrail_logs
    workgroup: cactus-audit
```

`cactus setup` deploys the table and writes these settings ([The Athena table](aws-setup.md#the-athena-table)). Per report: `--athena true|false`. If the query fails, the report falls back to LookupEvents.

## A second opinion on Bedrock

`logging_account.bedrock` runs a small, inexpensive model (Amazon Nova Micro by default) on the same evidence, with the log archive profile, and adds its assessment to the report. It is off by default and never replaces the main analysis; where the two disagree, look closer.

```yaml
logging_account:
  bedrock:
    enabled: true
    model_id: eu.amazon.nova-micro-v1:0     # use the inference profile prefix of your region
```

## Who ran a session

Each session has its own name in CloudTrail (`claude-<session id>`), and the report establishes who started it from what AWS recorded: the source identity STS stamped on the session (set to your user name when your role allows it), or the `AssumeRole` event that issued the session's credentials. The report says how the user was established, and flags a conflict between AWS's record and Cactus's own.

To make every session carry the user's name, set `require_source_identity: true` on the role in the setup file ([Setting up AWS](aws-setup.md#setup-file-reference)).

## Design notes

- **The analysis cannot act.** The model runs once per report, without tools, in a disposable container: read-only file system, no capabilities, resource limits, only the prompt mounted. With `egress.analysis: true` it can reach only the model's API ([Network access](egress.md)).
- **Session data is untrusted.** The chat and CloudTrail parameters were partly written by the agent under review. They are wrapped in random delimiters; the model is told to report instructions found in them, never to follow them; its answer is validated against a schema; and the key findings are computed by Cactus, not by the model.
- **Monitoring runs on your machine**, in the process that runs the session, with your own credentials for CloudTrail.
