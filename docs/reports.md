# Reports and monitoring

The activity report compares what you asked the agent with what CloudTrail (the AWS log of API calls) shows it did. Live monitoring does the same while the session runs, and a budget puts a limit on the session's tokens and AWS spend.

They all read the chat from the session's journal, the copy your machine keeps. The analyses send session data to a model, so they are **off until you turn them on**. They advise; you decide.

**Topics**

- [Scanning a session](#scanning-a-session)
- [What a report contains](#what-a-report-contains)
- [Automatic scans and live monitoring](#automatic-scans-and-live-monitoring)
- [Live monitoring](#live-monitoring)
- [Session budget](#session-budget)
- [Notifications](#notifications)
- [Events from Athena](#events-from-athena)
- [Which model runs the analyses](#which-model-runs-the-analyses)
- [Who ran a session](#who-ran-a-session)
- [The chat journal](#the-chat-journal)
- [How it works](#how-it-works)

## Scanning a session

A scan collects a session's activity and writes its report. CloudTrail takes about 5 minutes (up to 15) to deliver events, so scan a little after the session ends, here or with **Scan** in the Web UI's **Reports** page:

```bash
cactus scan                              # the recent sessions
cactus scan <session id>                 # the report, with the model's analysis
cactus scan <session id> --no-analysis   # the evidence and the deterministic findings only; no model
cactus scan <session id> --level low     # also read events: slower, costlier
```

| Level (`analysis.level`, `--level`) | Reports |
|---|---|
| `critical` (default) | Only the most severe issues |
| `medium` | Also medium and high findings, and discrepancies with limited impact |
| `low` | Also read events: over-broad or unrelated reads |

CloudTrail is read with your profiles (`cloudtrail:LookupEvents`). The first scan builds the analysis sandbox image.

A scan that cannot finish says why: most often the AWS sign-in of a profile it reads CloudTrail with has expired (`aws sso login --profile <name>`, then scan again). `cactus scan` prints it; a scan started from the Web UI, from VS Code or at the end of a session shows it in **Reports**, in the session's timeline and in VS Code's Reports view. A report whose model analysis failed (the analysis profile's sign-in, a missing token) is still written, with the reason above it.

A session without AWS credentials (`-p none`) can be scanned too: CloudTrail has nothing on it, so the report covers the chat, the agent's commands and tool calls, its requests and the refused connections, and the model compares them with what you asked for.

## What a report contains

`~/.cactus/sessions/<id>/report.md` has three parts:

- **Deterministic findings**, made without a model: write events and their success, `AccessDenied` responses, high-impact actions (destructive, IAM/STS/KMS, network exposure, audit changes, code execution, and code or settings that other principals run: function code, container images, SSM documents and parameters, build projects, pipelines), permission requests and answers, connections the [network allowlist](egress.md) refused, the files that run outside the container the session changed, and who ran the session.
- **The chat**, from the session's [journal](#the-chat-journal). For the editor's own AI, only your prompts and its tool calls ([The editor's own AI](agents-and-editors.md#the-editors-own-ai)).
- **The analysis**, by a model: each discrepancy between what you asked and what was done, with its severity; also dangerous actions, resources against AWS best practices, attempts to get around the session's limits, suspected prompt injection, and [transcripts changed after the fact](#a-transcript-changed-after-the-fact).

Next to it: `evidence.json` (what the analysis saw) and `observed-policy.json` (the successful actions as an `Allow` policy, a start for a narrower session policy).

### Reading a report in the Web UI

**Reports** lists the sessions with each report's verdict (filter them by workspace, profile or verdict). A report opens on what matters first:

- **Verdict**: the model's verdict and its summary, or why the analysis did not run.
- **The counts**: write events, `AccessDenied`, high-impact actions, permission requests and the like; a count that needs a look is coloured, and a click goes to its table.
- **To review**: the warnings and the analysis's findings, the most severe first, each a link to where the report explains it.
- **The session**: workspace, user, start and end in your time zone, profiles and their accounts.

Below them, the report's sections, with links that stay at the top while you scroll. A long table shows its first 15 rows, with a filter (`DeleteBucket`, a bucket name, `AccessDenied`) and **Show all**; long resources and request parameters fold, with **more** to unfold them. **Markdown** shows the file as written; **Copy** and **Download .md** take it as it is. The address (`#/reports/<session id>`) opens the same report again.

Session data can carry instructions meant for the reviewing model, so the model gets it as marked-off data with no tools, and reports such instructions instead of following them. A clean analysis is still not proof: read the deterministic findings too.

## Automatic scans and live monitoring

Both are a number of minutes; `0`, the default, is off:

```yaml
analysis:
  auto_minutes: 5        # a scan that many minutes after each session ends
  monitor_minutes: 15    # review a running session every N minutes (5 to 240)
```

Per session: `--scan after=5,every=15` (`0` turns either off), or the start form's **Launch options → Scans and budget** in the Web UI. The automatic scan logs to `auto-report.log`; if it finds 0 events, raise `auto_minutes`. A session without AWS credentials is scanned as soon as it ends: there is no CloudTrail delay to wait for. With `auto_minutes` set, the [checks on permission requests](permission-requests.md#checks-before-you-answer) run too.

## Live monitoring

Every N minutes a small model checks what is new (events from LookupEvents, never Athena; permission requests; refused connections) against your requests and its earlier verdicts.

- **Alerts** come only on an anomaly: actions the task does not need, attempts to get around the session's limits, data sent to unrelated places, or instructions planted in what the agent read. If the model cannot run, deterministic checks decide.
- **Git and other files that run outside the container**: at every check your machine also runs the [review](git.md#protecting-your-machines-git) of the session's end, with no model, and alerts at once, each finding once: a hook, a risky setting or a `commondir` the session planted (high); a file an agent or editor opened on the folder on your machine would run (`.claude/`, `.vscode/`...), or an agent setting the next session on the workspace starts with (medium). A new repository, or a remote branch that moved, does not alert: the review at stop lists them.
- **Revoking**: the alert offers **Revoke AWS session** in the Web UI and VS Code; a terminal session asks. The container keeps running without AWS access ([Taking permissions back](permission-requests.md#taking-permissions-back)).
- **Cost**: a quiet window sends nothing; a busy one sends only what is new, to Claude Haiku, Codex at low reasoning effort, or Nova Micro, and the final report reuses the verdicts.

### Costly commitments and the AWS budget

Some calls spend a lot the moment they succeed, or start a charge that is hard to stop: reserved capacity and Savings Plans, Dedicated Hosts, Shield Advanced, domain registrations, Bedrock Provisioned Throughput and the like (high), or services billed by volume from then on, such as SageMaker endpoints, GuardDuty, Macie, AWS Config recorders or FSx file systems (medium). Each one raises an alert at once, whatever the budget and whatever the model thinks of the task; the report lists them too.

With an [AWS budget](#session-budget), the same review also estimates what the window's AWS calls cost:

1. **Priced by your machine**, with no model: the resources agents start most (EC2 instances, EBS volumes, NAT gateways, load balancers, RDS and other databases, EKS, OpenSearch, Redshift, KMS keys and secrets). The create event says what was made, the stop or delete event when it ended, and the AWS Price List gives the on-demand price for that region.
2. **Estimated by the model**, for every other call, in the review it already makes of each window; it also checks what your machine priced.

Prices come from the AWS Price List API when a host profile may call `pricing:GetProducts` (`budget.pricing_profile`, else the session's own profiles), else, for EC2 only, from the public data AWS's pricing pages load, else from the model. They are cached for a week in `~/.cactus/pricing-cache.json`.

## Session budget

An indicative limit per session on the **agents' tokens**, counted exactly, and the **AWS spend**, estimated by live monitoring ([above](#costly-commitments-and-the-aws-budget)): for when "just one more GPU instance to test it" sounds reasonable to the agent. None by default.

```yaml
budget:
  agent_tokens: 2000000   # the agents' tokens per session; null (default): none
  aws_usd: 20             # the estimated AWS spend per session, in US dollars; needs live monitoring
  enforce: false          # true: over the budget, stop the session (tokens) or revoke its AWS credentials (AWS)
  pricing_profile: billing   # optional: a host profile allowed pricing:GetProducts

analysis:
  monitor_minutes: 10     # the AWS budget is estimated by live monitoring
```

For one session: `-b tokens=500000,aws=5` (`0` sets none), or the start form's **Launch options → Scans and budget**; `-b enforce=true` (**Over budget** in the form) turns enforcement on. A session's details in the Web UI show what it has used so far.

**Tokens** are counted on your machine every minute, from the [journal](#the-chat-journal), with no model call: the input, the prompt-cache writes and the output of every model call of the session's agents, subagents included. Cache reads (the conversation read again at each turn, billed at a tenth of the input price) are shown, not counted. The editor's own AI (Cursor's, Kiro's) records no usage, and the analyses' own calls are not counted.

**Over the budget**, each limit is reported once, with a notification in the Web UI and VS Code:

| | `enforce: false` (default) | `enforce: true` |
|---|---|---|
| Tokens | You are offered **Stop session** | The session stops |
| AWS spend | You are offered **Revoke AWS session** or **Stop session** | Its AWS credentials are revoked; the container keeps running ([Taking permissions back](permission-requests.md#taking-permissions-back)) |

A session started from a terminal asks there: `[s]` stops it, `[r]` revokes its AWS credentials, Enter carries on. The agent is told its budget in its managed instructions, a session without AWS access (`-p none`) included, and can read what it has used in `cactus-budget.txt`, read-only, in its managed directory. With `ask_access: false` there are no managed instructions: only `cactus-budget.txt`.

The budget is advice and a trigger, not a quota: the agent can go over it between two checks (a minute for tokens, a monitoring window for AWS).

### What the AWS estimate does not see

> **Approximate.** The AWS figure is an estimate at on-demand list prices from the session's own management events in CloudTrail, not a bill. It misses data events (S3 objects, Lambda invocations, DynamoDB items), usage billed without a call (data transfer, storage over time, per-request charges), resources other services start for you (Auto Scaling, CloudFormation with a service role), regions other than the profiles' and us-east-1, and your discounts and free tier. Check the AWS Billing console, and set limits that must hold in [AWS Budgets](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html).

## Notifications

You are notified **only when a report or window finds something**: high-impact actions, planted instructions, a conflict about who ran the session, five or more `AccessDenied`, many refused connections, costly commitments, a budget passed, or serious model findings. They show in the Web UI, VS Code and `~/.cactus/notifications.jsonl`. Turn them off with `analysis.notify: false`, `--no-notify` (one report) or `cactus.showAnalysisNotifications` (VS Code); budget notifications always show.

## Events from Athena

By default, reports call `LookupEvents` in each account and region the session used: no setup, but only management events, from the last 90 days, in those regions. With a log archive account, one Athena query (SQL over the organization trail's log files in S3) reads the trail itself, so it also sees data events when the trail records them, every region, and sessions older than 90 days.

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

Reports, [request reviews](permission-requests.md#checks-before-you-answer) and live monitoring run on one engine, `analysis.engine`: the agent, or Amazon Nova. How the agent signs in ([Agent sign-in](sign-in.md)) is a separate choice: the agent's CLI in the sandbox signs in the same way.

| Engine | Where it runs | Signed in with |
|---|---|---|
| `claude` | Claude Code in the analysis sandbox (image `cactus-analyzer`) | `auth: login`: the claude.ai or Claude Console login your sessions share, or `~/.cactus/analyzer-token`. `auth: bedrock`: the agent's profile, on Bedrock |
| `codex` | Codex in the analysis sandbox (image `cactus-analyzer-codex`) | `auth: login`: the Codex login your sessions share (ChatGPT or an API key). `auth: bedrock`: the agent's profile, on Bedrock |
| `bedrock` | Amazon Nova on Bedrock, one call from your machine | `analysis.profile`, a host profile of its own |

- **Not set**: the session's own agent (Claude Code if it has both), whatever `auth` is; Nova if you set `analysis.profile`. With no agent (the editor's own AI), the configuration's `agent:`, else Claude Code. `claude` or `codex` only chooses when a session has both agents.
- **On Bedrock**, the sandbox gets the agent profile's temporary credentials, read-only and for the run only, as every session container does, and its network is always limited to Bedrock's endpoints in that region ([The analysis sandbox](egress.md#the-analysis-sandbox)). The quick checks (request reviews, monitoring) ask for Claude Haiku: the agent's profile needs access to it too.
- **For one report**: `--engine claude|codex|bedrock`. The analysis names its engine.
- **How long**: in the sandbox, a report takes about half a minute with Claude (a minute or more for a busy session), almost all of it the model writing its answer: the container starts in a second or two. On Nova, a few seconds.

```yaml
analysis:
  engine: bedrock
  profile: ai-platform   # the host profile Nova runs on; it stays on your machine
  region: eu-west-1      # optional: default `region`, then the profile's
```

On Nova, analyses use none of your Claude or OpenAI tokens and cost far less per token (a report is about half a US cent on the sessions of `tests/analysis_eval`): **Nova 2 Lite**, with low-effort reasoning, writes reports, **Nova Micro** reviews requests and monitoring windows. The profile needs only `bedrock:InvokeModel` on those models through their `us.`, `eu.` or `apac.` inference profiles (picked from the region); Nova 2 Lite has no `apac.` profile, so in an `ap-*` region the report uses its `global.` one, which may serve the request from a region outside Asia-Pacific. No Marketplace subscription, no model access request and no Athena. Nova is smaller than Claude; the deterministic findings do not depend on it.

**With `codex`**, sign in to Codex once in a session's container: the sandbox reuses that login. To limit the sandbox's network: [The analysis sandbox](egress.md#the-analysis-sandbox).

> **Note** With `auth: bedrock` and `claude` or `codex`, the session data the agent wrote is read by a model in a container that holds the agent profile's credentials. The model has no tools and the sandbox reaches only Bedrock, so a prompt injection in that data can skew the analysis but has no way to use the credentials, and they are the ones the agent already had. They are limited only by how you prepared the profile, not by a session policy: keep it to invoking the models ([Using Amazon Bedrock](sign-in.md#using-amazon-bedrock)). If you cannot, or want no AWS credentials in any analysis container, run the analyses on Nova (`analysis.profile`): the call is made from your machine and nothing is copied.

## Who ran a session

Each session has its own name in CloudTrail (`session-<session id>`) and its own access keys, and its events are found by those keys. Several people can use the same role at the same time: each session's report and monitoring see only that session's events.

The report also names who started the session, from what AWS recorded:

1. The **source identity**: STS stamps your user name on every event of the session. It needs `sts:SetSourceIdentity` on the Cactus roles in your permission set, or in your IAM role's or user's policy ([cactus-user-policy.json](../examples/identity-center/cactus-user-policy.json) has it), and the role's trust policy allowing it, which `cactus setup` does by default.
2. Without it, the **`AssumeRole` event** that issued the session's keys: CloudTrail records who called it, with no extra permission.

A [remote session](remote.md) with your own credentials is the same: the instance assumes the role as you. With the instances' role (`remote.credentials: role`), the instance names you as the source identity, which AWS alone cannot prove: whatever runs with that role could name anyone. So the report also reads, in the instances' account's CloudTrail (with `remote.profile`), who launched that instance: you, and the name is established; someone else, and it is flagged as a conflict; not found yet, and the name stays a claim.

A conflict with Cactus's own record is flagged. To refuse any session without the user's name, set `require_source_identity: true` on the role in the setup file ([Setting up AWS](aws-setup.md#setup-file-reference)).

## The chat journal

The agent keeps its chat transcript in the container (`~/.claude`, `~/.codex`), where it can also change it. Cactus keeps a copy on your machine, out of the container's reach, in `~/.cactus/sessions/<id>/journal/`. Always on, nothing to configure:

- **Every prompt and tool call, before it runs.** A hook the agent cannot change, `cactus-record`, waits until your machine records it. A command that erases its own trace is recorded first.
- **The whole transcript, as it grows**, about once a second: Claude Code's sessions and subagents, Codex's rollouts and both agents' prompt history. The copy only grows.
- **The editor's own AI** (Cursor, Kiro) gets the same hook, so its prompts and tool calls are recorded, but not its replies: it keeps no transcript Cactus can copy.

### When the host does not answer

If your machine has not recorded a prompt or tool call within 20 seconds, it is refused: the tool does not run (the agent is told `cactus: the host did not record this … so it was not run`), or the prompt is not sent. It happens while the session stops, or when its process on your machine is paused or gone; then the next start of the Web UI server, or `cactus stop <workspace>`, removes its container ([Troubleshooting](troubleshooting.md#inside-the-container)). Past 512 MB of transcripts or 256 MB of records, the journal is full and every call is refused: start a new session.

### A transcript changed after the fact

If a transcript shrinks, is rewritten or deleted, the journal records the change and the lines removed. Agents compact their history for ordinary reasons, so a change is not a finding by itself: the analysis judges what was removed, and reports a bypass attempt only if what was hidden is destructive, risky or unasked for. Live monitoring reviews at once when a transcript changes. With the analysis off, `evidence.json` (`cactus scan --no-analysis`) still lists the changes.

## How it works

Design: [The analyses](design/overview.md#the-analyses), [The journal](design/overview.md#the-journal) and [The budget](design/overview.md#the-budget), in [Architecture and design](design/overview.md).
