# Reports and monitoring

Cactus records what the session did and compares it with what you asked, after the session or while it runs.

<!-- cards -->
- 📜 [A record the agent cannot change](#the-chat-journal): the session's own CloudTrail events, and every prompt and tool call journaled on your machine before it runs.
- 🤖 [AI comparison](#what-a-report-contains): what you asked against what was done: unrequested or destructive actions, planted instructions.
- 🚨 [Security alerts](#live-monitoring): critical and high issues, such as resources against AWS best practices.
- 📊 [Report or live monitoring](#getting-a-report): one report after the session, or a review every N minutes.

**In short:** `cactus scan <session id>` a few minutes after a session ends, or set `analysis.auto_minutes` and `analysis.monitor_minutes`. The analyses send session data to a model, so they are **off until you turn them on**. They advise; you decide.

![The journal and CloudTrail feed deterministic findings and a sandboxed AI analysis: a report at the end, alerts while it runs](images/cactus-observability.png)

## Getting a report

CloudTrail takes about 5 minutes (up to 15) to deliver events. Web UI: **Scan** in *Reports*.

```bash
cactus scan                              # the recent sessions
cactus scan <session id>                 # the report, with the model's analysis
cactus scan <session id> --no-analysis   # deterministic findings only; no model
cactus scan <session id> --level low     # also read events: slower, costlier
```

| Level (`analysis.level`) | Reports |
|---|---|
| `critical` (default) | The most severe issues |
| `medium` | Also medium and high findings, minor discrepancies |
| `low` | Also over-broad or unrelated reads |

- **Automatically**: `analysis.auto_minutes: 5` scans that long after each session (default `0`: off; one session: `--scan after=5`). It also turns on the [checks on permission requests](permission-requests.md#checks-before-you-answer). 0 events found: raise the delay.
- **Permissions**: your own profiles read CloudTrail (`cloudtrail:LookupEvents`). The first scan builds the analysis sandbox image.
- **A failed scan** says why, usually an expired sign-in (`aws sso login`, then scan again).

### What a report contains

`~/.cactus/sessions/<id>/report.md`:

- **Deterministic findings**, without a model: write events, `AccessDenied`, requests and answers, refused connections, changed files that run outside the container, who ran the session. Flagged: destructive actions, IAM/STS/KMS, network exposure, audit changes, code execution, and code or settings other principals run (functions, images, SSM documents, pipelines).
- **The chat**, from the [journal](#the-chat-journal). For the editor's own AI, prompts and tool calls only ([why](agents-and-editors.md#the-editors-own-ai)).
- **The analysis**, by a model: each discrepancy between request and actions, with its severity; dangerous actions, resources against AWS best practices, attempts to get around the limits, suspected prompt injection, [rewritten transcripts](#a-transcript-changed-after-the-fact).

Next to it: `evidence.json` (what the analysis saw) and `observed-policy.json` (the successful actions as an `Allow` policy, a start for a narrower session policy). The Web UI's *Reports* opens each on its verdict and the findings *To review*, most severe first.

### Events from Athena

`LookupEvents`, the default, sees management events only, for 90 days, in the session's regions. Athena on the organization trail adds data events, every region, any age.

```yaml
logging_account:
  profile: org-logging
  region: eu-west-1
  athena: {enabled: true, database: cactus_cloudtrail_db, table: cloudtrail_logs, workgroup: cactus-audit}
```

`cactus setup` creates the table and these settings ([The Athena table](aws-setup.md#the-athena-table)). A failed query falls back to LookupEvents, which live monitoring always uses.

## Which model runs the analyses

Reports, [request reviews](permission-requests.md#checks-before-you-answer), live monitoring and the help assistant run on `analysis.engine`, separate from the agent's [sign-in](sign-in.md).

| Engine | Runs | Signed in with |
|---|---|---|
| `claude` | Claude Code in the analysis sandbox | Your sessions' shared login or `~/.cactus/analyzer-token`; with `auth: bedrock`, the agent's profile |
| `codex` | Codex in the analysis sandbox | Your sessions' Codex login; with `auth: bedrock`, the agent's profile |
| `bedrock` | Amazon Nova, one call from your machine | `analysis.profile`, a host profile of its own |

- **Not set**: the session's own agent (Claude Code if both), or Nova if `analysis.profile` is set. One report: `--engine`.
- **With `auth: bedrock`**, the sandbox gets the agent profile's temporary credentials and reaches only Bedrock ([The analysis sandbox](egress.md#the-analysis-sandbox)); its quick checks use Claude Haiku.

**Amazon Nova** spends none of your Claude or OpenAI tokens: about half a US cent a report. The profile needs only `bedrock:InvokeModel` on Nova 2 Lite and Nova Micro (`us.`, `eu.`, `apac.` inference profiles; in `ap-*`, the `global.` one, which may run outside Asia-Pacific). Smaller than Claude; the deterministic findings do not depend on it.

```yaml
analysis:
  engine: bedrock
  profile: ai-platform   # stays on your machine
  region: eu-west-1      # optional
```

## Live monitoring

```yaml
analysis:
  monitor_minutes: 15    # every N minutes (5 to 240); 0 (default): off
```

One session: `--scan every=15`. A small model (Claude Haiku, Codex at low effort or Nova Micro) checks each window's events, requests and refused connections against your requests. Quiet windows send nothing; the final report reuses the verdicts.

- **Alerts** only on an anomaly: actions the task does not need, attempts to get around the limits, data sent to unrelated places, planted instructions. Without the model, deterministic checks decide. [Costly commitments](budget.md#costly-commitments) alert at once.
- **Revoke**: an alert offers **Revoke AWS session** (a terminal asks); the container keeps running without AWS ([Taking permissions back](permission-requests.md#taking-permissions-back)).
- **Files that run outside the container**: each check also runs the [git and workspace review](git.md#protecting-your-machines-git). A planted hook or risky git setting alerts as high, a changed `.claude/` or `.vscode/` as medium.

Limits on tokens and AWS spend: [Session budget](budget.md).

## Notifications

Only when something is found (high-impact actions, planted instructions, an identity conflict, five or more `AccessDenied`, many refused connections, a budget passed, serious model findings), in the Web UI, VS Code and `~/.cactus/notifications.jsonl`. Off: `analysis.notify: false`, `cactus scan --no-notify`, or `cactus.showAnalysisNotifications` in VS Code; budget ones always show.

## Who ran a session

Each session has its own CloudTrail name (`session-<session id>`) and keys, so people can share a role and each report sees only its session. Who started it:

1. **The source identity** STS stamps on every event: needs `sts:SetSourceIdentity` ([cactus-user-policy.json](../examples/identity-center/cactus-user-policy.json)) and a trust policy allowing it (the `cactus setup` default).
2. **Otherwise the `AssumeRole` event** that issued the keys.

A conflict with Cactus's record is flagged; `require_source_identity: true` on the role refuses unnamed sessions ([Setup file reference](aws-setup.md#setup-file-reference)). With the instances' role (`remote.credentials: role`), the name is only a claim until the report finds who launched the instance.

## The chat journal

The agent can rewrite its transcript, so your machine keeps its own copy in `~/.cactus/sessions/<id>/journal/`, out of the container's reach. Always on. Every prompt and tool call is recorded **before it runs**, by a hook the agent cannot change, so a command that erases its trace is recorded first. The copy only grows. The editor's own AI (Cursor, Kiro): prompts and tool calls, not replies.

### When the host does not answer

A call not recorded within 20 seconds is refused (`cactus: the host did not record this … so it was not run`): while the session stops, or its process is paused or gone; `cactus stop <workspace>` cleans up ([Troubleshooting](troubleshooting.md#inside-the-container)). Past 512 MB of transcripts or 256 MB of records, start a new session.

### A transcript changed after the fact

A shrunk, rewritten or deleted transcript is recorded with the lines removed. Agents compact their history, so a bypass is reported only if what was hidden is destructive, risky or unasked for.

## What it proves, what it does not

| | Tells you | Does not |
|---|---|---|
| Deterministic findings | High-impact actions, denied access, identity conflicts | See data events without Athena |
| The analysis | Discrepancies with your request; planted instructions reported, never followed | Prove a clean session: injected text can skew it |
| Live monitoring | An early alert, after the call succeeded | Block anything: the session policy does |
| The name | The source identity, only your own by default | The session name proves nothing |
| The journal | Every call, recorded before it runs | Stop forged additions, or see Codex's web search |

> **Warning** With `auth: bedrock` and the `claude` or `codex` engine, the sandbox holds the agent profile's credentials, limited only by how you prepared the profile. Keep it to invoking models ([Using Amazon Bedrock](sign-in.md#using-amazon-bedrock)), or use Nova.

## How it works

Design: [The analyses](design/overview.md#the-analyses) and [The journal](design/overview.md#the-journal).
