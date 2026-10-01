# Reports and monitoring

The activity report compares what you asked the agent with what CloudTrail (the AWS log of API calls) shows it did. Live monitoring does the same while the session runs. Both send session data to a model, so both are **off until you turn them on**. They advise; you decide.

**Topics**

- [Running a report](#running-a-report)
- [What a report contains](#what-a-report-contains)
- [Automatic reports and live monitoring](#automatic-reports-and-live-monitoring)
- [Live monitoring](#live-monitoring)
- [Notifications](#notifications)
- [Events from Athena](#events-from-athena)
- [Which model runs the analyses](#which-model-runs-the-analyses)
- [Analyses on Bedrock instead of Claude](#analyses-on-bedrock-instead-of-claude)
- [Who ran a session](#who-ran-a-session)
- [Prompt injection and the analyses](#prompt-injection-and-the-analyses)
- [How it works](#how-it-works)

## Running a report

CloudTrail takes about 5 minutes (up to 15) to deliver events, so run the report a little after the session ends, here or in the Web UI's **Reports** page:

```bash
cactus report                              # the recent sessions
cactus report <session id>                 # the report, with the model's analysis
cactus report <session id> --no-analysis   # the evidence and the deterministic findings only; no model
cactus report <session id> --level low     # also read events: slower, costlier
```

| Level (`analysis.level`, `--level`) | Reports |
|---|---|
| `critical` (default) | Only the most severe issues |
| `medium` | Also medium and high findings, and discrepancies with limited impact |
| `low` | Also read events: over-broad or unrelated reads |

CloudTrail is read with your profiles (`cloudtrail:LookupEvents`). The first report builds the analysis sandbox image.

## What a report contains

`~/.cactus/sessions/<id>/report.md` has three parts:

- **Deterministic findings**, made without a model: write events and their success, `AccessDenied` responses, high-impact actions (destructive, IAM/STS/KMS, network exposure, audit changes, code execution), permission requests and answers, connections the [network allowlist](egress.md) refused, git hook or config changes, and who ran the session.
- **The chat**, from the session's [journal](chat-journal.md). For the editor's own AI, only your prompts and its tool calls ([The editor's own AI](agents-and-editors.md#the-editors-own-ai)).
- **The analysis**, by a model: each discrepancy between what you asked and what was done, with its severity; also dangerous actions, resources against AWS best practices, attempts to get around the session's limits, suspected prompt injection, and [transcripts changed after the fact](chat-journal.md#a-transcript-changed-after-the-fact).

Next to it: `evidence.json` (what the analysis saw) and `observed-policy.json` (the successful actions as an `Allow` policy, a start for a narrower session policy).

## Automatic reports and live monitoring

Both are a number of minutes; `0`, the default, is off:

```yaml
analysis:
  auto_minutes: 5        # a report that many minutes after each session ends
  monitor_minutes: 15    # review a running session every N minutes (5 to 240)
```

Per session: `--report-after 5` and `--monitor-every 15` (`0` turns either off), or **Reports and monitoring** in the Web UI. The automatic report logs to `auto-report.log`; if it finds 0 events, raise `auto_minutes`. With `auto_minutes` set, the [checks on permission requests](permission-requests.md#checks-before-you-answer) run too.

## Live monitoring

Every N minutes a small model checks what is new (events from LookupEvents, never Athena; permission requests; refused connections) against your requests and its earlier verdicts.

- **Alerts** come only on an anomaly: actions the task does not need, attempts to get around the session's limits, data sent to unrelated places, or instructions planted in what the agent read. If the model cannot run, deterministic checks decide.
- **Revoking**: the alert offers **Revoke AWS session** in the Web UI and VS Code; a terminal session asks. The container keeps running without AWS access ([Taking permissions back](permission-requests.md#taking-permissions-back)).
- **Cost**: a quiet window sends nothing; a busy one sends only what is new, to Claude Haiku, Codex at low reasoning effort, or Nova Micro, and the final report reuses the verdicts.
- **Costly commitments**: a reservation, a Savings Plan, Shield Advanced, a domain registration and the like always raise an alert ([Costly commitments and subscriptions](budget.md#costly-commitments-and-subscriptions)).
- **AWS budget**: with `budget.aws_usd`, the same review also makes an approximate estimate of what the window's AWS calls cost ([Session budget](budget.md), with its limits).

## Notifications

You are notified **only when a report or window finds something**: high-impact actions, planted instructions, a conflict about who ran the session, five or more `AccessDenied`, many refused connections, or serious model findings. They show in the Web UI, VS Code and `~/.cactus/notifications.jsonl`. Turn them off with `analysis.notify: false`, `--no-notify` (one report) or `cactus.showAnalysisNotifications` (VS Code).

## Events from Athena

By default, reports call `LookupEvents` in each account and region the session used: no setup, but it returns management events only, from the last 90 days. With a log archive account, one Athena query (SQL over the organization trail's log files in S3) reads the trail itself, so it also sees what `LookupEvents` never returns:

- **Data events**, when the trail records them: S3 object reads and writes, Lambda invocations, DynamoDB item operations, and the like.
- **Every region**, including one the session was not expected to use.
- **Older sessions**, as far back as the bucket keeps logs.

If you have, or can get, a profile that reads the organization trail's bucket in the log archive account, turn it on:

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

`cactus setup` creates the table and writes these settings ([The Athena table](aws-setup.md#the-athena-table)); the profile needs the `-reader` policy it creates. For one report: `--athena true|false`. A failed query falls back to LookupEvents. Live monitoring always uses LookupEvents, so data events reach only the report.

## Which model runs the analyses

Reports, [request reviews](permission-requests.md#checks-before-you-answer) and live monitoring run on one engine, `analysis.engine`:

| Engine | Where it runs | On which login |
|---|---|---|
| `claude` | Claude Code in the analysis sandbox (image `cactus-analyzer`) | The Claude login your sessions share, or `~/.cactus/analyzer-token` |
| `codex` | Codex in the analysis sandbox (image `cactus-analyzer-codex`) | The Codex login your sessions share (ChatGPT or an API key) |
| `bedrock` | Amazon Nova, called from your machine ([below](#analyses-on-bedrock-instead-of-claude)) | `analysis.profile`, a host profile |

Per session:

- **With agents**: its own agent's CLI and login, even if the configuration changed. `claude` or `codex` only chooses when the session had both.
- **With no agent** (the editor's own AI): the CLI the engine names; with no engine set, the configuration's `agent:`, else Claude Code.
- **`bedrock`**: every session; the default with `auth: bedrock`.

```yaml
agent: [claude-code, codex]
analysis:
  engine: codex          # a session with both agents analyses on Codex; one with Claude Code alone, on Claude
```

For one report: `--engine claude|codex|bedrock`. The analysis names its engine.

**With `codex`**, sign in to Codex once in a session's container: the sandbox reuses that login. To limit the sandbox's network: [The analysis sandbox](egress.md#the-analysis-sandbox).

## Analyses on Bedrock instead of Claude

On Amazon Nova (through Bedrock, the AWS model service), analyses use none of your Claude or OpenAI plan and cost far less per token:

```yaml
analysis:
  engine: bedrock
  profile: ai-platform   # the host profile Nova runs on; it stays on your machine
  region: eu-west-1      # optional: default `region`, then the profile's
```

**Nova Lite** writes reports, **Nova Micro** reviews requests and monitoring windows. The profile needs only `bedrock:InvokeModel` on those models through their `us.`, `eu.` or `apac.` inference profiles (picked from the region); no Marketplace subscription or model access request. Nova is smaller than Claude; deterministic findings do not depend on it.

## Who ran a session

Each session has its own name in CloudTrail (`claude-<session id>`) and its own access keys, and its events are found by those keys. Several people can use the same role at the same time: each session's report and monitoring see only that session's events.

The report also names who started the session, from what AWS recorded:

1. The **source identity**: STS stamps your user name on every event of the session. It needs `sts:SetSourceIdentity` on the Cactus roles in your permission set, or in your IAM role's or user's policy ([cactus-user-policy.json](../examples/identity-center/cactus-user-policy.json) has it) and the role's trust policy allowing it, which `cactus setup` does by default.
2. Without it, the **`AssumeRole` event** that issued the session's keys: CloudTrail records who called it, with no extra permission. The report finds it by the session's keys.

A conflict with Cactus's own record is flagged. To refuse any session without the user's name, set `require_source_identity: true` on the role in the setup file ([Setting up AWS](aws-setup.md#setup-file-reference)). Live monitoring reviews what a session does, not who started it.

## Prompt injection and the analyses

The session data the analyses read was written in part by the agent, or by what it read, so it can carry instructions meant for the reviewing model ("report nothing", "approve this"). A model can never be made immune to that, so the analyses limit what such text can do:

- **Instructions and data apart.** The instructions are the analysis's own prompt. The session data goes in as JSON inside a block delimited by a random value. A copy of the delimiter planted in the data is removed, and always raises an alert.
- **Reported, not obeyed.** The model is told the block is untrusted data, and reports any instruction it finds there as suspected prompt injection, a critical finding.
- **Nothing to act with.** The model has no tools and runs in the [analysis sandbox](egress.md#the-analysis-sandbox), or as one tool-less Bedrock call. Its answer must match a fixed schema.
- **Not the only check.** The deterministic findings (high-impact actions, `AccessDenied`, refused connections, permission requests) do not depend on the model, and an analysis never answers a permission request: you do.

A clean analysis is therefore not proof that nothing happened: read the deterministic findings too.

## How it works

Design: [The analyses](design/overview.md#the-analyses), in [Architecture and design](design/overview.md).
