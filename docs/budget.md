# Session budget

A budget puts an indicative limit on what one session may use: the **agents' tokens**, and the **AWS spend**. Over it you are notified and offered to stop the session or revoke its AWS credentials; with `budget.enforce` Cactus does it at once. No budget is set by default.

**Topics**

- [Setting a budget](#setting-a-budget)
- [How tokens are counted](#how-tokens-are-counted)
- [How the AWS spend is estimated](#how-the-aws-spend-is-estimated)
- [Over the budget](#over-the-budget)
- [What the agent is told](#what-the-agent-is-told)
- [Limits](#limits)
- [How it works](#how-it-works)

## Setting a budget

A default for every session, in the configuration (or **Settings → Reports and monitoring → Budget**):

```yaml
budget:
  agent_tokens: 2000000   # the agents' tokens per session; null (default): none
  aws_usd: 20             # the estimated AWS spend per session, in US dollars; needs live monitoring
  enforce: false          # true: over the budget, stop the session (tokens) or revoke its AWS credentials (AWS)

analysis:
  monitor_minutes: 10     # the AWS budget is estimated by live monitoring
```

For one session: `--token-budget 500000` and `--aws-budget 5` (`0` sets none for that session), or the **Token budget** and **AWS budget** fields of the start form, under *Advanced → Reports, monitoring and budget*. `--set budget.enforce=true` turns enforcement on for one session.

A session's details, in the Web UI's **Sessions** page, show what it has used so far.

## How tokens are counted

On your machine, every minute, with no model call: from the session's [chat journal](chat-journal.md), the host's copy of the agents' transcripts, which the container cannot rewrite.

- **Counted**: the input, the prompt-cache writes and the output of every model call of the session's agents, subagents included.
- **Shown, not counted**: cache reads, the conversation read again from the prompt cache at each turn (billed at a tenth of the input price); they would pass any budget on their own in a long session.
- **Codex**: the tokens of this session only, even in a conversation resumed from an earlier one.
- **Not counted**: the editor's own AI (Cursor's, Kiro's), which records no usage; the analyses' own model calls.

## How the AWS spend is estimated

CloudTrail says what the agent called, not what it cost. So the AWS budget needs [live monitoring](reports.md#live-monitoring): the same model call that reviews each window also estimates what its AWS calls cost:

- **once**: per-request charges, data written or transferred, one-off purchases;
- **per hour**: what the resources they started or created (instances, NAT gateways, databases, clusters) cost while they run, taken off again when they are stopped or deleted.

Cactus adds them up: the one-off costs, plus each hourly rate for the time it has been running. A window with no AWS activity costs no model call, and the estimate still grows while resources run. Without live monitoring the AWS budget is not checked, and the start says so.

The figure is an estimate from list prices the model knows, not a bill: check the AWS Billing console, and use [AWS Budgets](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html) for limits that must hold.

## Over the budget

Each limit is reported once per session, with a notification in the Web UI and VS Code (whatever `analysis.notify` says), and:

| | `enforce: false` (default) | `enforce: true` |
|---|---|---|
| Tokens | You are offered **Stop session** | The session stops |
| AWS spend | You are offered **Revoke AWS session** or **Stop session** | Its AWS credentials are revoked; the container keeps running ([Taking permissions back](permission-requests.md#taking-permissions-back)) |

A session started from a terminal asks there: `[s]` stops it, `[r]` revokes its AWS credentials, Enter carries on. The Web UI and VS Code stop only the sessions their server started; stop a terminal's with `cactus stop`.

## What the agent is told

With [permission requests](permission-requests.md) on (`ask_access`, the default), the agent's managed instructions state its budget, how often it is checked and what happens over it, and ask it to stay within it: small steps, no large re-reads, no resources left running. What has been used so far is in `cactus-budget.txt` in its managed directory (`/etc/claude-code`, `/etc/codex`), read-only, updated at each check.

## Limits

- The budget is advice and a trigger, not a quota: the agent can go over it between two checks (a minute for tokens, a monitoring window for AWS).
- The AWS estimate knows only what CloudTrail shows in the window (write events; read events too at `analysis.level: low`), and CloudTrail can take 15 minutes to deliver them.
- Resources left running after the session keep costing: the estimate stops at the session's end.

## How it works

Design: [The budget](design/overview.md#the-budget), in [Architecture and design](design/overview.md).
