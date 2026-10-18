# Reports and monitoring

A report compares what you asked the agent with what it did in AWS, as CloudTrail records it. Live monitoring does the same while the session runs, and a budget limits its tokens and AWS spend.

**In short:** `cactus scan <session id>` a few minutes after a session ends, or set `analysis.auto_minutes` and `analysis.monitor_minutes` to scan and review automatically. The analyses send session data to a model, so they are **off until you turn them on**. They advise; you decide.

## Getting a report

CloudTrail delivers events in about 5 minutes (up to 15), so scan a little after the session ends. In the Web UI: **Scan** in *Reports*.

```bash
cactus scan                              # list the recent sessions
cactus scan <session id>                 # the report, with the model's analysis
cactus scan <session id> --no-analysis   # evidence and deterministic findings only; no model
cactus scan <session id> --level low     # also read events: slower, costlier
```

| Level (`analysis.level`, `--level`) | Reports |
|---|---|
| `critical` (default) | Only the most severe issues |
| `medium` | Also medium and high findings, and discrepancies with limited impact |
| `low` | Also read events: over-broad or unrelated reads |

- **Permissions**: CloudTrail is read with your own profiles (`cloudtrail:LookupEvents`). The first scan builds the analysis sandbox image.
- **Automatically**: `analysis.auto_minutes: 5` scans that long after each session (`0`, the default: off; one session: `--scan after=5`, or *Launch options › Scans and budget*). It logs to `auto-report.log`; if it finds 0 events, raise the delay. It also turns on the [checks on permission requests](permission-requests.md#checks-before-you-answer).
- **No AWS credentials** (`-p none`): with `auto_minutes` set, scanned as soon as it ends; otherwise the stop prints the `cactus scan` command. The report covers the chat, commands, tool calls, requests and refused connections.
- **A failed scan** says why, usually an expired sign-in: `aws sso login --profile <name>`, then scan again. You see it in `cactus scan`, in *Reports*, in the session's timeline and in VS Code's Reports view. If only the model analysis failed, the report is still written, with the reason on top.

### What a report contains

`~/.cactus/sessions/<id>/report.md` has three parts:

- **Deterministic findings**, made without a model: write events and their success, `AccessDenied`, permission requests and answers, connections the [allowlist](egress.md) refused, changed files that run outside the container, and who ran the session. They also flag high-impact actions:
  - destructive actions, IAM/STS/KMS, network exposure, audit changes and code execution;
  - code or settings other principals run: function code, container images, SSM documents and parameters, build projects, pipelines.
- **The chat**, from the [journal](#the-chat-journal). For the editor's own AI, only your prompts and its tool calls ([why](agents-and-editors.md#the-editors-own-ai)).
- **The analysis**, by a model: each discrepancy between what you asked and what was done, with its severity. Also dangerous actions, resources against AWS best practices, attempts to get around the session's limits, suspected prompt injection, and [rewritten transcripts](#a-transcript-changed-after-the-fact).

Next to it: `evidence.json` (what the analysis saw) and `observed-policy.json` (the successful actions as an `Allow` policy, a start for a narrower session policy).

**In the Web UI**, *Reports* lists the sessions with their verdicts; filter by workspace, profile or verdict. A report opens on:

- its verdict and counts (coloured when one needs a look; click one for its table);
- the findings *To review*, most severe first;
- the session's workspace, user, times and accounts.

Section links stay on top while you scroll. Long tables show 15 rows, with a filter (`DeleteBucket`, a bucket name) and **Show all**. Long parameters fold under **more**. **Markdown**, **Copy** and **Download .md** give the file as written. `#/reports/<session id>` reopens it.

### Events from Athena

By default reports call `LookupEvents`: no setup, but only management events, from the last 90 days, in the regions the session used. With a profile that reads the organization trail's bucket in the log archive account, one Athena query reads the trail itself: data events too (when the trail records them), every region, any age.

```yaml
logging_account:
  profile: org-logging
  region: eu-west-1
  athena: {enabled: true, database: cactus_cloudtrail_db, table: cloudtrail_logs, workgroup: cactus-audit}
```

`cactus setup` creates the table, the profile's `-reader` policy and these settings ([The Athena table](aws-setup.md#the-athena-table)). For one report: `--athena true|false`. A failed query falls back to LookupEvents. Live monitoring always uses LookupEvents, so data events reach only the report.

## Which model runs the analyses

Reports, [request reviews](permission-requests.md#checks-before-you-answer), live monitoring and the help assistant run on `analysis.engine`. It is separate from how the agent signs in ([Agent sign-in](sign-in.md)).

| Engine | Runs | Signed in with |
|---|---|---|
| `claude` | Claude Code in the analysis sandbox | The login your sessions share, or `~/.cactus/analyzer-token`; with `auth: bedrock`, the agent's profile |
| `codex` | Codex in the analysis sandbox | The Codex login your sessions share (sign in once in a session); with `auth: bedrock`, the agent's profile |
| `bedrock` | Amazon Nova, one call from your machine | `analysis.profile`, a host profile of its own |

- **Not set**: the session's own agent (Claude Code if it has both); Nova if `analysis.profile` is set. With only the editor's AI: the configuration's `agent:`, else Claude Code. Setting `claude` or `codex` chooses only when a session has both agents or none.
- **One report**: `--engine claude|codex|bedrock`. The analysis names its engine.
- **On Bedrock** (`auth: bedrock`), the sandbox gets the agent profile's temporary credentials, read-only, for the run, and reaches only Bedrock in that region ([The analysis sandbox](egress.md#the-analysis-sandbox)). The quick checks use Claude Haiku: the profile needs access to it.

**Amazon Nova** uses none of your Claude or OpenAI tokens: a report costs about half a US cent. Nova 2 Lite writes reports, Nova Micro reviews requests and windows. The profile needs only `bedrock:InvokeModel` on them through the `us.`, `eu.` or `apac.` inference profiles; in `ap-*` regions the report uses Nova 2 Lite's `global.` profile, which may run outside Asia-Pacific. No Marketplace subscription, model access request or Athena. Nova is smaller than Claude; the deterministic findings do not depend on it.

```yaml
analysis:
  engine: bedrock
  profile: ai-platform   # stays on your machine
  region: eu-west-1      # optional: default `region`, then the profile's
```

## Live monitoring

```yaml
analysis:
  monitor_minutes: 15    # every N minutes (5 to 240); 0 (default): off
```

One session: `--scan every=15` or *Launch options › Scans and budget*. Every N minutes a small model (Claude Haiku, Codex at low effort or Nova Micro) checks the new events, requests and refused connections against your requests and its earlier verdicts. A quiet window sends nothing, and the final report reuses the verdicts.

- **Alerts** come only on an anomaly: actions the task does not need, attempts to get around the limits, data sent to unrelated places, planted instructions. Without the model, deterministic checks decide.
- **Revoking**: the alert offers **Revoke AWS session** in the Web UI and VS Code; a terminal asks. The container keeps running without AWS access ([Taking permissions back](permission-requests.md#taking-permissions-back)).
- **Files that run outside the container**: each check also runs the [git and workspace review](git.md#protecting-your-machines-git), with no model. A planted hook, risky setting or `commondir` alerts as high. A changed `.claude/`, `.vscode/`… or agent setting alerts as medium. Each alerts once. New repositories and moved remote branches are listed at stop only.

### Costly commitments and the AWS budget

Calls that spend a lot at once or start a charge hard to stop alert at once, whatever the budget or the model says, and appear in the report: reserved capacity, Savings Plans, Dedicated Hosts, Shield Advanced, domains, Bedrock Provisioned Throughput (high); SageMaker endpoints, GuardDuty, Macie, AWS Config recorders, FSx (medium).

With an AWS budget, each window is also priced: your machine prices the resources agents start most from their create and delete events and the AWS Price List, and the model estimates every other call ([how](design/overview.md#the-budget)). Allow `pricing:GetProducts` to `budget.pricing_profile` or the session's profiles for exact prices; without it, only EC2 instances are priced from AWS's public price data.

## Session budget

An indicative limit per session on the **agents' tokens**, counted exactly, and the **AWS spend**, estimated by live monitoring. None by default.

```yaml
budget:
  agent_tokens: 2000000   # null (default): none
  aws_usd: 20             # needs analysis.monitor_minutes
  enforce: false          # true: over budget, stop the session (tokens) or revoke its AWS credentials (AWS)
  pricing_profile: billing   # optional: a host profile allowed pricing:GetProducts
```

One session: `-b tokens=500000,aws=5,enforce=true` (`0`: none), or *Launch options › Scans and budget* (**Over budget** for `enforce`). A session's details show its use.

- **Tokens** are counted every minute from the [journal](#the-chat-journal): input, cache writes and output of every agent and subagent. Cache reads (a tenth of the input price) are shown, not counted. The editor's own AI and the analyses are not counted.
- **The agent knows** its budget (in its managed instructions, also with `-p none`) and its use (`cactus-budget.txt`, read-only, in its managed directory); with `ask_access: false`, only the file.
- **Not a quota**: the agent can overshoot between two checks (a minute for tokens, a window for AWS).

| Over the budget | `enforce: false` (default) | `enforce: true` |
|---|---|---|
| Tokens | **Stop session** offered | The session stops |
| AWS spend | **Revoke AWS session** or **Stop session** offered | AWS credentials revoked; the container keeps running |

Each limit is reported once, in the Web UI and VS Code; a terminal asks (`[s]` stop, `[r]` revoke, Enter carries on).

### What the AWS estimate does not see

> **Approximate.** An estimate at on-demand list prices from the session's management events, not a bill. It misses data events (S3 objects, Lambda invocations, DynamoDB items), usage without a call (data transfer, storage over time, per-request charges), resources other services start (Auto Scaling, CloudFormation with a service role), regions other than the profiles' and us-east-1, and your discounts and free tier. Check the Billing console, and set hard limits in [AWS Budgets](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html).

## Notifications

Only when something is found: high-impact actions, planted instructions, a conflict about who ran the session, five or more `AccessDenied`, many refused connections, costly commitments, a budget passed, or serious model findings. They show in the Web UI, VS Code and `~/.cactus/notifications.jsonl`. Off: `analysis.notify: false`, `--no-notify` (one report), `cactus.showAnalysisNotifications` (VS Code). Budget notifications always show.

## Who ran a session

Each session has its own CloudTrail name (`session-<session id>`) and keys, so several people can share a role and each report sees only its own session. The report names who started it:

1. **The source identity** STS stamps on every event. It needs `sts:SetSourceIdentity` on the Cactus roles in your permission set or IAM policy ([cactus-user-policy.json](../examples/identity-center/cactus-user-policy.json)) and a trust policy that allows it (the default of `cactus setup`).
2. **Otherwise the `AssumeRole` event** that issued the keys.

A conflict with Cactus's own record is flagged. `require_source_identity: true` on the role refuses sessions without a name ([Setup file reference](aws-setup.md#setup-file-reference)). A [remote session](remote.md) with your own credentials is named the same way. With the instances' role (`remote.credentials: role`), the name is only a claim, whenever any trace of an instance shows (a cross-account `AssumeRole` with no caller included). The report then looks up who launched the instance, with `remote.profile`. If it was you, the name is established; if someone else, it is a conflict.

## The chat journal

The agent can rewrite its own transcript, so your machine keeps a copy out of the container's reach, in `~/.cactus/sessions/<id>/journal/`. Always on. Every prompt and tool call is recorded **before it runs**, by a hook the agent cannot change, so a command that erases its trace is recorded first. Transcripts are copied about once a second; the copy only grows. The editor's own AI (Cursor, Kiro) has its prompts and tool calls recorded, not its replies.

### When the host does not answer

A prompt or tool call your machine has not recorded within 20 seconds is refused (`cactus: the host did not record this … so it was not run`). It happens while the session stops, or when its process is paused or gone: the next Web UI server start, or `cactus stop <workspace>`, removes the container ([Troubleshooting](troubleshooting.md#inside-the-container)). Past 512 MB of transcripts or 256 MB of records the journal is full: start a new session.

### A transcript changed after the fact

A shrunk, rewritten or deleted transcript is recorded with the lines removed. Agents compact their history, so the analysis reports a bypass only if what was hidden is destructive, risky or unasked for. Live monitoring reviews at once; `cactus scan --no-analysis` still lists the changes in `evidence.json`.

## What it proves, what it does not

| | Tells you | Does not |
|---|---|---|
| Deterministic findings | High-impact actions, denied access, identity conflicts, found by Cactus, not the model | See data events without Athena |
| The analysis | Discrepancies with your request; session data reaches it as marked-off data, with no tools, and planted instructions are reported | Prove a clean session: injected text can skew its judgement |
| Live monitoring | An early alert, after the call succeeded | Block anything: the session policy does, or `budget.enforce` |
| The name | The source identity cannot be changed and, by default, is only your own | The session name proves nothing |
| The journal | Every call, recorded before it runs | Stop the agent adding forged records, or see Codex's hosted tools (web search) |

With `auth: bedrock` and the `claude` or `codex` engine, the sandbox holds the agent profile's credentials. It reaches only Bedrock and its model has no tools, so an injection cannot use them. They are the agent's own, limited by how you prepared the profile, not by a session policy: keep it to invoking models ([Using Amazon Bedrock](sign-in.md#using-amazon-bedrock)), or use Nova, which copies nothing.

## How it works

Design: [The analyses](design/overview.md#the-analyses), [The journal](design/overview.md#the-journal) and [The budget](design/overview.md#the-budget).
