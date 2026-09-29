# Reports and monitoring

The activity report answers "what did that session actually do?": it compares what you asked the agent in the chat with what CloudTrail shows in AWS. Live monitoring asks the same question while the session runs, a few minutes at a time, and alerts you only when something looks wrong.

Both send session data to a model, so both are **off until you turn them on**.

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

CloudTrail usually delivers events within a few minutes (AWS gives about 5 minutes as the average, and does not guarantee it), so run the report a little after the session ended:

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

**What you need.** The CloudTrail part uses your own host profiles (`cloudtrail:LookupEvents`). The analysis runs on the login the session's agents already share: Claude's for sessions with Claude Code (or `~/.cactus/analyzer-token`), Codex's for sessions with Codex alone; for sessions with no agent, where the editor's own AI worked (Cursor, Kiro), the login of the agent your configuration names (`agent:`, Claude Code when it names none). The first report builds the sandbox image. Or it runs on Amazon Nova and spends no Claude or OpenAI tokens. See [Which model runs the analyses](#which-model-runs-the-analyses).

## What a report contains

`~/.cactus/sessions/<id>/report.md` has two parts.

**Deterministic findings**, computed by Cactus from CloudTrail and its own records, whatever the model says: write events and how many succeeded, `AccessDenied` responses, high-impact actions (destructive, IAM/STS/KMS, network exposure, audit changes, code execution), every permission request with its answer, connections refused by the [network allowlist](egress.md), changes to git hooks or config, and who ran the session.

**The chat** comes from the session's journal, the copy your machine made while the session ran, not from the agent's own transcript, which the container could have changed. A session from before the journal falls back to the agent's transcript, and the report says so. Claude Code's and Codex's transcripts are both read. The editor's own AI (Cursor, Kiro, with no agent) keeps no transcript Cactus can copy: its part of the chat is what its hooks recorded, your prompts and its tool calls, not its replies ([The editor's own AI](agents-and-editors.md#the-editors-own-ai)). Changes the agent made to its transcript after it was recorded are not findings: the analysis gets them, with what each took away, and reports them only when they hid something dangerous ([Chat journal](chat-journal.md#a-transcript-changed-after-the-fact)).

**The analysis**, by a model:

1. What you asked, from your messages in the chat.
2. What was done in AWS, from CloudTrail.
3. Whether the two match, with each discrepancy and its severity.
4. The operational impact of dangerous actions, and whether each was needed.
5. Security: resources created or changed against AWS best practices, and attempts to get around the session's limits.
6. Suspected prompt injection in the session data.

Next to the report: `evidence.json` (everything the analysis saw) and `observed-policy.json`, every action that succeeded as an `Allow` policy: a starting point for a narrower session policy next time.

## Automatic reports and live monitoring

The two background analyses are configured the same way: a number of minutes, `0` is off, and both are off until you ask for them (each sends session data to a model).

```yaml
analysis:
  auto_minutes: 5        # a report that many minutes after each session ends; 0 = off
  monitor_minutes: 15    # review a running session every N minutes (5 to 240); 0 = off
```

Per session, from the terminal (in the Web UI both are settings, under **Reports and monitoring**):

```bash
cactus ~/proj --report-after 5       # this session gets an automatic report 5 min after it ends
cactus ~/proj --monitor-every 15     # and is reviewed every 15 min while it runs
cactus ~/proj --report-after 0       # neither, whatever the configuration says
```

The report runs in the background after the session ends and writes `auto-report.log` next to it. Raise `auto_minutes` if reports come back with 0 events: CloudTrail was still catching up. With `auto_minutes` set, the [checks on permission requests](permission-requests.md#checks-before-you-answer) run too.

## Live monitoring

Every N minutes while a session runs, Cactus collects what is new: CloudTrail events delivered since its last look, permission requests, and connections the network allowlist refused. A small model reviews that window against your requests and its own verdicts on the earlier windows, and says whether anything needs your attention now.

**When you are alerted.** Only on an anomaly: actions the task does not call for, attempts to get around the session's limits, data leaving for unrelated places, instructions planted in what the agent read. A window where the model sees normal work raises nothing. If the model cannot run, the deterministic checks of the report decide instead.

**What you can do.** An alert appears as a notification in the Web UI and VS Code, with **Revoke AWS session** for sessions started there; the terminal that runs the session prints it and asks whether to revoke the session's AWS credentials. Revoking keeps the container running without AWS access; see [Taking permissions back](permission-requests.md#taking-permissions-back).

**What it costs.** Monitoring is designed to use few tokens:

- a window with no AWS activity, no permission request and no refused connection is not sent to the model at all;
- only the window's own chat and events are sent, with your requests and one line per earlier window;
- the review uses a small model: Claude Haiku in the analysis sandbox, Codex with low reasoning effort with `analysis.engine: codex`, or Amazon Nova Micro with `analysis.engine: bedrock`;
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

## Which model runs the analyses

Reports, [reviews of permission requests](permission-requests.md#checks-before-you-answer) and live monitoring run on one engine, set by `analysis.engine`:

| Engine | Where it runs | On which login | Runs for |
|---|---|---|---|
| `claude` | Claude Code's CLI in the analysis sandbox (image `cactus-analyzer`) | The Claude login your sessions share, or `~/.cactus/analyzer-token` | Sessions with Claude Code; sessions with no agent when the configuration's `agent` is Claude Code (or not set) |
| `codex` | Codex's CLI in the analysis sandbox (image `cactus-analyzer-codex`) | The Codex login your sessions share (ChatGPT or an API key) | Sessions with Codex and no Claude Code; sessions with no agent when the configuration's `agent` is Codex |
| `bedrock` | One call to Amazon Nova from your machine | `analysis.profile`, a host profile | Every session, when the configuration says so (the default with `auth: bedrock`) |

**The engine follows the session's agents**, not the configuration's default agent: each session's request reviews and monitoring, and its report, even one you start later from a configuration whose default agent is another, run on the CLI of the agents that session had, on the login they share. Only `bedrock` in the configuration applies to every session whatever its agents. With both agents in a session, `analysis.engine: claude` or `codex` says which of the two:

```yaml
agent: [claude-code, codex]
analysis:
  engine: codex          # a session with both agents analyses on Codex; one with Claude Code alone, on Claude
```

To force an engine for one report: `cactus report <id> --engine claude|codex|bedrock`. The report's analysis section says which engine wrote it.

**Codex in the sandbox.** Codex has no switch that removes all its tools, so Cactus turns each one off (the shell first), gives it the analysis prompt as its only instructions, reads no configuration file and keeps no session. The container is the same locked-down one as Claude's. The report and the request review use the account's default model with its default reasoning effort; live monitoring asks for low reasoning effort. With `egress.analysis: true` the sandbox reaches only OpenAI's API and sign-in hosts. The Codex login must come from a session: sign in to Codex once inside the container.

## Analyses on Bedrock instead of Claude

Reports, [reviews of permission requests](permission-requests.md#checks-before-you-answer) and live monitoring can run on Amazon Nova instead of Claude, so they cost no Claude tokens (your plan's limits stay for the agent) and far less per token:

```yaml
analysis:
  engine: bedrock        # claude, codex or bedrock (see the table above)
  profile: ai-platform   # the host profile Nova runs on; it stays on your machine
  region: eu-west-1      # optional: default `region`, then the profile's
```

This replaces the Claude or Codex analysis; it does not run next to it. Each job gets the cheapest Nova model that does it: **Nova Lite** for the report (a whole session's evidence), **Nova Micro** for the review of a request and each monitoring window. Each is one call from your machine, without tools and without the `cactus-analyzer` container: the same prompts, the same delimiters around the evidence, and the same checks of the answer as in the sandbox. The report's analysis section names the model that wrote it.

The profile needs only `bedrock:InvokeModel` on those models through their `us.`, `eu.` or `apac.` inference profiles (chosen from the region). Nova is available by default: there is no Marketplace subscription or model access to request. Per report: `cactus report <id> --engine bedrock`, `--engine claude` or `--engine codex`.

Nova is a smaller model than Claude: the analysis stays advisory, and the deterministic findings do not depend on it.

## Who ran a session

Each session has its own name in CloudTrail (`claude-<session id>`), and the report establishes who started it from what AWS recorded: the source identity STS stamped on the session (set to your user name when your role allows it), or the `AssumeRole` event that issued the session's credentials. The report says how the user was established, and flags a conflict between AWS's record and Cactus's own.

To make every session carry the user's name, set `require_source_identity: true` on the role in the setup file ([Setting up AWS](aws-setup.md#setup-file-reference)).

## How it works

Why it is built this way: [The journal and the analyses](design/journal-and-analysis.md#the-analyses), in [Architecture and design](design/overview.md).
