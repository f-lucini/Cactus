# Reports and monitoring

Cactus records what the session did and compares it with what you asked, after the session or while it runs.

<!-- cards -->
- 📜 [Tamper-proof log](#the-chat-journal): its CloudTrail events, and each prompt and tool call journaled on your machine first.
- 🤖 [AI comparison](#what-a-report-contains): what you asked against what was done: unrequested or destructive actions, planted instructions.
- 🚨 [Security alerts](#live-monitoring): actions the task does not need or that get around its limits; AWS best-practice breaks.
- 📊 [Session reports](#getting-a-report): one report after the session, or a review every N minutes.

**In short:** `cactus scan <session id>` a few minutes after a session ends, or set `analysis.auto_minutes` and `analysis.monitor_minutes`. The analyses send session data to a model, so they are **off until you turn them on**. They advise; you decide.

![The journal and CloudTrail feed deterministic findings and a sandboxed AI analysis: a report at the end, alerts while it runs](images/cactus-observability.png)

## Getting a report

CloudTrail takes about 5 minutes (up to 15) to deliver events. Web UI: **Scan** in *Analysis*, with the bar's choices and the options above the list, as `cactus scan`'s.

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

- **Automatically**: `analysis.auto_minutes: 5` scans that long after each session (default `0`: off; one session: `--scan after=5`, or *Options › Analysis and budget*). It logs to `auto-report.log` and also turns on the [checks on permission requests](permission-requests.md#checks-before-you-answer). 0 events found: raise the delay.
- **Permissions**: your own profiles read CloudTrail (`cloudtrail:LookupEvents`) in every region their account has enabled, listed with `ec2:DescribeRegions` (without it, every region, skipping those not enabled). The agent chooses the region of each call, so none is left out. The first scan builds the analysis sandbox image.
- **A scan less than 5 minutes after the end** (or of a running session): the report warns that CloudTrail may not show the last calls yet and says when to scan again; a call the chat shows but CloudTrail does not is then treated as possibly not delivered, not as a discrepancy.
- **No AWS credentials** (`-p none`): with `auto_minutes` set, scanned as soon as it ends; otherwise the stop prints the `cactus scan` command. The report covers the chat, commands, tool calls, requests and refused connections.
- **Events that could not be downloaded** (a lookup refused in a region, an Athena table missing with no fallback that works): the report opens with *CloudTrail events could not be downloaded* and each reason; the verdict is *undetermined*, not *no AWS activity*, and a notification says so.
- **A failed scan** says why, usually an expired sign-in (`aws sso login --profile <name>`, then scan again), in `cactus scan`, *Analysis*, the timeline and VS Code. If only the model analysis failed, the report is still written, with the reason on top.

### When the settings apply

| Setting | When it is decided |
|---|---|
| Live checks (`monitor_minutes`), the budget, the scan after the session (`auto_minutes`) and with it the checks on permission requests | At the start, for the whole session: change them for the next one |
| Level, model, notifications, the CloudTrail source | At each scan. By default, the session's own: its configuration file and organization, and the choices made at its start (`--scan level=`, *Options › Analysis and budget*), read as those files are now |
| A scan's own options (`--level`, `--engine`, `--athena`, `-c`, `--org`; the *Analysis* bar's unsaved choices) | Laid over the session's, for that scan only |

Scan any session, finished or still running (its report then covers up to now), as often as you like; each report replaces the last. A session's start options are kept in its `meta.json` (*Start again* reuses them); approvals, revocations and budget actions are kept in its records and shown on its timeline.

### What a report contains

`~/.cactus/sessions/<id>/report.md`:

- **Deterministic findings**, without a model: write events, `AccessDenied`, requests and answers, refused connections, changed files that run outside the container, who ran the session. Flagged: destructive actions, IAM/STS/KMS, network exposure, audit changes, code execution, and code or settings other principals run (functions, images, pipelines).
- **The chat**, from the [journal](#the-chat-journal). For the editor's own AI, prompts and tool calls only ([why](agents-and-editors.md#the-editors-own-ai)).
- **The analysis**, by a model: each discrepancy between request and actions, with its severity; dangerous actions, resources against AWS best practices, attempts to get around the limits, suspected prompt injection, [rewritten transcripts](#a-transcript-changed-after-the-fact). A report with no analysis (refused, failed, or `--no-analysis`) says *No AI review* in its verdict, and a [partial one](#when-the-model-refuses) says *partial review*.

Next to it: `evidence.json` (what the analysis saw) and `observed-policy.json` (the successful actions as an `Allow` policy, a start for a narrower session policy). The Web UI's *Analysis* lists them by verdict (filter by workspace, profile or verdict) and opens each on its verdict and the findings *To review*, most severe first; **Markdown**, **Copy** and **Download .md** give the file, `#/reports/<session id>` reopens it (an alert's **Open report** too, scrolled to it).

### Events from Athena

`LookupEvents`, the default, sees management events only, for 90 days, in each region the account has enabled, looked up one by one. Athena on the organization trail (a profile reading its bucket in the log archive account) adds data events when the trail records them, every region, any age.

```yaml
logging_account:
  profile: org-logging
  region: eu-west-1
  athena: {enabled: true, database: cactus_cloudtrail_db, table: cloudtrail_logs, workgroup: cactus-audit}
```

`cactus setup` creates the table, the profile's `-reader` policy and these settings ([The Athena table](aws-setup.md#the-athena-table)); in the Web UI they are in *Analysis › Configure › CloudTrail events*. One report: `--athena true|false`. Each of the session's profiles Athena finds nothing for (a failed query, an account outside the organization trail, a quiet session) is looked up with LookupEvents too, even when Athena found events of another: the report names them. A table deployed by an older version of Cactus may read fewer regions: the report names them, and `cactus setup` again fixes it. [Live monitoring](#live-monitoring) uses the same source, the session's from its start: one query per window, billed by Athena per data scanned (the day's logs of the session's accounts so far), then LookupEvents for the profiles it found nothing for.

- **Several organizations**: put each one's `logging_account` in [its configuration file](configuration.md) (`~/.cactus/orgs/<name>.yaml`), and none, or `athena: false`, in those whose sessions use LookupEvents. A session uses the log archive of the configuration it starts with (*Configuration* in the Web UI's start form, `--org`).
- **One session**: *Options › Analysis and budget › CloudTrail events* (`-s logging_account.athena.enabled=false`), kept for its scans.

## Which model runs the analyses

Reports, [request reviews](permission-requests.md#checks-before-you-answer), live monitoring and the help assistant run on `analysis.engine`, separate from the agent's [sign-in](sign-in.md).

| Engine | Runs | Signed in with |
|---|---|---|
| `claude` | Claude Code in the analysis sandbox | Your sessions' shared login or `~/.cactus/analyzer-token`; with `auth: bedrock`, the agent's profile |
| `codex` | Codex in the analysis sandbox | Your sessions' Codex login (sign in once in a session); with `auth: bedrock`, the agent's profile |
| `bedrock` | Amazon Nova, one call from your machine | `analysis.profile`, a host profile of its own |

- **Not set**: the session's own agent (Claude Code if both), or Nova if `analysis.profile` is set; with only the editor's AI, the configuration's `agent:`, else Claude Code. Setting `claude` or `codex` chooses only when a session has both agents or none. One report: `--engine claude|codex|bedrock`; the analysis names its engine.
- **With `auth: bedrock`**, the sandbox gets the agent profile's temporary credentials, scoped down to calling models, and reaches only Bedrock in that region ([The analysis sandbox](egress.md#the-analysis-sandbox)); its quick checks use Claude Haiku, so the profile needs access to it.

**Amazon Nova** spends none of your Claude or OpenAI tokens: about half a US cent a report. The profile needs only `bedrock:InvokeModel` on Nova 2 Lite (writes reports) and Nova Micro (reviews requests and windows), through the `us.`, `eu.` or `apac.` inference profiles (in `ap-*`, the `global.` one, which may run outside Asia-Pacific). No Marketplace subscription, model access request or Athena. Smaller than Claude; the deterministic findings do not depend on it.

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

One session: `--scan every=15`, or *Options › Analysis and budget*. A small model (Claude Haiku, Codex at low effort or Nova Micro) checks each window's events, requests and refused connections against your requests. Quiet windows send nothing; the final report reuses the verdicts.

- **Alerts** only on an anomaly: actions the task does not need, attempts to get around the limits, data sent to unrelated places, planted instructions. Without the model, deterministic checks decide. [Costly commitments](budget.md#costly-commitments) alert at once.
- **Revoke**: an alert offers **Revoke AWS session** (a terminal asks); the container keeps running without AWS ([Taking permissions back](permission-requests.md#taking-permissions-back)).
- **Files that run outside the container**: each check also runs the [git and workspace review](git.md#protecting-your-machines-git). A planted hook, risky git setting or `commondir` alerts as high, a changed `.claude/`, `.vscode/` or agent setting as medium, each once.
- **Is it working?** *Analysis › Monitoring* shows each running session's last check, the windows reviewed and the last problem (a CloudTrail lookup that failed, the model). At `analysis.level: medium` read-only calls do not count as activity, so a session that only reads stays quiet. A [remote session](remote.md) is monitored on its instance: its alerts and `/status` are in its chat.

Limits on tokens and AWS spend: [Session budget](budget.md).

## When the model refuses

Session data can make the reviewer refuse instead of answering: a context bomb planted by a customer's deception tooling, or text a hijacked agent wrote on purpose to blind the review. Cactus never takes that for an ordinary failure.

- **Said, and alerted on**: *Analysis refused by the model* among the report's findings and a high notification, whatever the rest of the session shows. A live-monitoring window alerts the same way; a permission request shows **AI REVIEW REFUSED** or **AI REVIEW PARTIAL**.
- **Narrowed down**: the review runs again on parts of what it was sent: CloudTrail, the requests and the chat as wholes first, then halves of the one left; at most 4 more calls for a report, 3 for a window, and 1 for a request (without the chat, as you are waiting). What passes is reviewed and the verdict reads *partial review*; what is left is listed under *Analysis* by time and tool, for you to inspect by hand, and is never sent to a model again (the report does not resend a window the live monitoring held back). If no retry passes, the report says the cause may be in what every retry carries, such as your own requests.
- **Values the reviewer does not need** never reach it: secret values (`SecretString`, a decrypted parameter, key material), the values of an environment dump (its names stay) and base64 or hex blobs of 200 or 128 characters and more are replaced, before every model call, by `<redacted: N chars, sha256:…>` (the first 12 hex digits, so equal values still match). The report counts them; `evidence.json`, on your machine only, keeps them.

## Notifications

Only when something is found (high-impact actions, planted instructions, a review the model refused, an identity conflict, five or more `AccessDenied`, many refused connections, costly commitments, a budget passed, serious model findings), in the Web UI, VS Code and `~/.cactus/notifications.jsonl`. Off: `analysis.notify: false`, `cactus scan --no-notify`, or `cactus.showAnalysisNotifications` in VS Code; budget ones always show.

## Who ran a session

With scoped credentials the agent's calls carry your own identity in CloudTrail, as your own work does, so a search by user name finds both. The report separates them by the access keys Cactus records for every credential it issues, so your own work at the same time is left out. Who started the session comes from the `GetScopedCredentials` event that issued the keys, which nothing in the container can change; a conflict with Cactus's record is flagged. When that event also records the person behind your role (`onBehalfOf`: your IAM Identity Center user, and your user name once your administrator turns on Identity Center's simplified trusted identity propagation), the report names them too, and decides by them whether a session over several accounts had one person behind it, whatever its roles are called (such as roles assigned with IAM account access manager). A [remote session](remote.md) is named the same way ([why](design/overview.md#who-the-agent-is-in-cloudtrail)).

## The chat journal

The agent can rewrite its transcript, so your machine keeps its own copy in `~/.cactus/sessions/<id>/journal/`, out of the container's reach. Always on. Every prompt and tool call is recorded **before it runs**, by a hook the agent cannot change, so a command that erases its trace is recorded first. The copy only grows. The editor's own AI (Cursor, Kiro): prompts and tool calls, not replies. How: [The journal](design/overview.md#the-journal).

### When the host does not answer

A call not recorded within 20 seconds is refused (`cactus: the host did not record this … so it was not run`): while the session stops, or its process is paused or gone; the next Web UI server start, or `cactus stop <workspace>`, cleans up ([Troubleshooting](troubleshooting.md#inside-the-container)). Past 512 MB of transcripts or 256 MB of records, start a new session.

### A transcript changed after the fact

A shrunk, rewritten or deleted transcript is recorded with the lines removed. Agents compact their history, so a bypass is reported only if what was hidden is destructive, risky or unasked for. Live monitoring reviews at once; `cactus scan --no-analysis` still lists the changes in `evidence.json`.

## What it proves, what it does not

| | Tells you | Does not |
|---|---|---|
| Deterministic findings | High-impact actions, denied access, identity conflicts | See data events without Athena |
| The analysis | Discrepancies with your request; session data reaches it marked off as data, with no tools, and planted instructions are reported; a refusal is said, narrowed down and alerted on | Prove a clean session: injected text can skew it, and a partial review covers only what it saw |
| Live monitoring | An early alert, after the call succeeded | Block anything: the session policy does, or `budget.enforce` |
| The name | Who issued the session's keys, from the `GetScopedCredentials` event, which the container cannot change, and the person AWS recorded behind them when it did | Tell the agent's calls from yours without the recorded keys: both carry your identity |
| The journal | Every call, recorded before it runs | Stop forged additions, or see Codex's web search |

> **Warning** With `auth: bedrock` and the `claude` or `codex` engine, the sandbox holds the agent profile's credentials, scoped down to calling models as a session's are; if STS refuses to scope them, they are limited only by how you prepared the profile. It reaches only Bedrock and its model has no tools, so an injection cannot use them. Allow the profile `sts:GetScopedCredentials` ([Using Amazon Bedrock](sign-in.md#using-amazon-bedrock)), or use Nova, which copies nothing.

*How it works and why:* [The analyses](design/overview.md#the-analyses) and [The journal](design/overview.md#the-journal).
