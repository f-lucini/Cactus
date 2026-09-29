# Reports and monitoring

The activity report compares what you asked the agent in the chat with what CloudTrail shows it did in AWS. Live monitoring does the same while the session runs, and alerts you only when something looks wrong. Both send session data to a model, so both are **off until you turn them on**.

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
- [How it works](#how-it-works)

## Running a report

CloudTrail delivers events within about 5 minutes (not guaranteed), so run the report a little after the session ends, here or in the Web UI's **Reports** page:

```bash
cactus report                              # the recent sessions
cactus report <session id>                 # the report, with the model's analysis
cactus report <session id> --no-analysis   # the evidence and the deterministic findings only; no model
cactus report <session id> --level low     # also read events: slower, costlier
```

| Level (`analysis.level`, `--level`) | Reports |
|---|---|
| `critical` (default) | Only the most severe issues |
| `medium` | Also medium and high security findings, and discrepancies with real but limited impact |
| `low` | Also read events: over-broad reads, reads unrelated to the task |

CloudTrail is read with your host profiles (`cloudtrail:LookupEvents`); the analysis runs on the login your sessions share, or on Amazon Nova ([below](#which-model-runs-the-analyses)). The first report builds the analysis sandbox image.

## What a report contains

`~/.cactus/sessions/<id>/report.md` has three parts:

- **Deterministic findings**, whatever the model says: write events and how many succeeded, `AccessDenied` responses, high-impact actions (destructive, IAM/STS/KMS, network exposure, audit changes, code execution), permission requests and their answers, connections the [network allowlist](egress.md) refused, git hook or config changes, and who ran the session.
- **The chat**, from the session's [journal](chat-journal.md), the copy your machine made (a session from before the journal falls back to the agent's own transcript, and says so). For the editor's own AI (Cursor, Kiro) it holds your prompts and its tool calls, not its replies ([The editor's own AI](agents-and-editors.md#the-editors-own-ai)). Transcript changes after the fact go to the analysis, not the findings ([Chat journal](chat-journal.md#a-transcript-changed-after-the-fact)).
- **The analysis**, by a model: what you asked, what was done in AWS, and each discrepancy with its severity; the impact of dangerous actions and whether they were needed; resources against AWS best practices; attempts to get around the session's limits; suspected prompt injection.

Next to it: `evidence.json` (what the analysis saw) and `observed-policy.json` (every action that succeeded, as an `Allow` policy: a start for a narrower session policy).

## Automatic reports and live monitoring

Both are a number of minutes; `0`, the default, is off:

```yaml
analysis:
  auto_minutes: 5        # a report that many minutes after each session ends
  monitor_minutes: 15    # review a running session every N minutes (5 to 240)
```

Per session: `--report-after 5`, `--monitor-every 15` (`0` turns either off); in the Web UI, under **Reports and monitoring**. The automatic report writes `auto-report.log` next to it; raise `auto_minutes` if it finds 0 events (CloudTrail was catching up). With `auto_minutes` set, the [checks on permission requests](permission-requests.md#checks-before-you-answer) run too.

## Live monitoring

Every N minutes a small model reviews what is new (CloudTrail events from LookupEvents, never Athena; permission requests; refused connections) against your requests and its verdicts on earlier windows, since an event usually lands in the window after the chat that caused it.

- **Alerts** only on an anomaly: actions the task does not call for, attempts to get around the session's limits, data leaving for unrelated places, instructions planted in what the agent read. If the model cannot run, the deterministic checks decide.
- **Revoking**: the alert in the Web UI and VS Code offers **Revoke AWS session** (for sessions started there); a terminal session asks. The container keeps running without AWS access ([Taking permissions back](permission-requests.md#taking-permissions-back)).
- **Cost**: a quiet window is not sent at all; a busy one sends only its own chat and events, with one line per earlier window, to a small model (Claude Haiku, Codex at low reasoning effort, or Nova Micro); the final report reuses the verdicts instead of sending those windows again.

## Notifications

A report or monitoring window notifies you **only when it found something**: high-impact actions, planted instructions, a conflict about who ran the session, five or more `AccessDenied`, many refused connections, or serious model findings. They show in the Web UI and VS Code, and are kept in `~/.cactus/notifications.jsonl`. Turn them off with `analysis.notify: false`, `--no-notify` (one report) or `cactus.showAnalysisNotifications` (VS Code).

## Events from Athena

By default reports call CloudTrail `LookupEvents` in each account and region the session used: no setup, 90 days of history. With a log archive account, one Athena query over the organization trail covers every account and region, as far back as the bucket goes:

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

`cactus setup` deploys the table and writes these settings ([The Athena table](aws-setup.md#the-athena-table)). Per report: `--athena true|false`; a failed query falls back to LookupEvents. The event source is independent of the [engine](#which-model-runs-the-analyses): the same for `claude`, `codex` and `bedrock`.

## Which model runs the analyses

Reports, [reviews of permission requests](permission-requests.md#checks-before-you-answer) and live monitoring run on one engine, `analysis.engine`:

| Engine | Where it runs | On which login |
|---|---|---|
| `claude` | Claude Code's CLI in the analysis sandbox (image `cactus-analyzer`) | The Claude login your sessions share, or `~/.cactus/analyzer-token` |
| `codex` | Codex's CLI in the analysis sandbox (image `cactus-analyzer-codex`) | The Codex login your sessions share (ChatGPT or an API key) |
| `bedrock` | One call to Amazon Nova from your machine ([below](#analyses-on-bedrock-instead-of-claude)) | `analysis.profile`, a host profile |

Which one a session gets:

- **With agents**: its own agents' CLI and login, even for a report run later from a configuration with another agent. `claude` or `codex` only chooses when the session had both.
- **With no agent** (the editor's own AI, Cursor or Kiro): the CLI `claude` or `codex` names; with no engine set, the agent the configuration names (`agent:`), Claude Code when none.
- **`bedrock`**: every session, whatever its agents; the default with `auth: bedrock`.

```yaml
agent: [claude-code, codex]
analysis:
  engine: codex          # a session with both agents analyses on Codex; one with Claude Code alone, on Claude
```

For one report: `--engine claude|codex|bedrock`. The analysis section names the engine that wrote it.

**Codex in the sandbox** runs with every tool off, the analysis prompt as its only instructions and no configuration or saved session, on the account's default model (low reasoning effort for monitoring). Its login comes from a session: sign in to Codex once inside the container. To confine the sandbox's network: [The analysis sandbox](egress.md#the-analysis-sandbox).

## Analyses on Bedrock instead of Claude

On Amazon Nova the analyses spend none of your Claude or OpenAI plan, and far less per token:

```yaml
analysis:
  engine: bedrock
  profile: ai-platform   # the host profile Nova runs on; it stays on your machine
  region: eu-west-1      # optional: default `region`, then the profile's
```

It replaces the sandbox analysis. **Nova Lite** writes the report, **Nova Micro** reviews requests and monitoring windows, each in one tool-less call from your machine with the same prompts and answer checks. The profile needs only `bedrock:InvokeModel` on those models through their `us.`, `eu.` or `apac.` inference profiles (chosen from the region); no Marketplace subscription or model access request. Nova is smaller than Claude: the analysis stays advisory, and the deterministic findings do not depend on it.

## Who ran a session

Each session has its own name in CloudTrail (`claude-<session id>`). The report establishes who started it from AWS's record (the source identity STS stamped on the session, or the `AssumeRole` event that issued its credentials), says how, and flags a conflict with Cactus's own record. To make every session carry the user's name, set `require_source_identity: true` on the role in the setup file ([Setting up AWS](aws-setup.md#setup-file-reference)).

## How it works

Design: [The analyses](design/overview.md#the-analyses), in [Architecture and design](design/overview.md).
