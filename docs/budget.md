# Session budget

A budget puts an indicative limit on what one session may use: the **agents' tokens**, counted exactly, and the **AWS spend**, an approximate estimate. Over it you are notified and offered to stop the session or revoke its AWS credentials; with `budget.enforce` Cactus does it at once. No budget is set by default.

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

> **Approximate.** The AWS budget is an indicative estimate, made from what CloudTrail shows, not a bill. It can be well below what the session really costs ([Limits](#limits)). Check the AWS Billing console, and set limits that must hold in [AWS Budgets](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html).

CloudTrail says what the agent called, not what it cost, and AWS's own billing data comes too late for a running session: AWS Budgets, for one, is updated up to three times a day, 8 to 12 hours apart. So the AWS budget needs [live monitoring](reports.md#live-monitoring): the same model call that reviews each window also estimates what its AWS calls cost:

- **once**: per-request charges, data written or transferred, one-off purchases;
- **per hour**: what the resources they started or created (instances, NAT gateways, databases, clusters) cost while they run, taken off again when they are stopped or deleted.

Cactus adds them up: the one-off costs, plus each hourly rate for the time it has been running. A window with no AWS activity costs no model call, and the estimate still grows while resources run. Without live monitoring the AWS budget is not checked, and the start says so. When it is on, the start and the Web UI say that the figure is approximate.

The prices are the on-demand list prices the model knows, not AWS's current ones: for an exact figure on one resource, the [AWS Price List Query API](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/using-price-list-query-api.html) has them.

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

The budget is advice and a trigger, not a quota: the agent can go over it between two checks (a minute for tokens, a monitoring window for AWS).

> **What the AWS estimate does not see.** Anything that is not one of the session's own management events in CloudTrail, in the regions it looks at:
>
> - **Data events.** Live monitoring reads CloudTrail with `LookupEvents`, which returns [management events only](https://docs.aws.amazon.com/awscloudtrail/latest/APIReference/API_LookupEvents.html), never data events, even when a trail records them: S3 object reads and writes, Lambda invocations, DynamoDB item operations and the like are not seen, nor what they cost per request.
> - **Usage billed without a call.** Data transfer, storage that grows or simply stays (S3, EBS, snapshots, logs), per-request and per-GB charges (API Gateway, CloudWatch, NAT processing), model tokens: CloudTrail has no event for the amount used.
> - **Resources other services start for you.** Instances launched by Auto Scaling, EKS or Elastic Beanstalk, resources made by a CloudFormation stack with a service role, jobs a pipeline runs: they are called with the service's credentials, not the session's, so they are not the session's events. Only the call that set them up is seen, and its cost is at best guessed.
> - **Other regions.** Events are looked up in each profile's region and in us-east-1 (where global services such as IAM log): a resource the agent starts in another region is not seen.
> - **Read events** are included only with `analysis.level: low`; a window keeps at most 150 events.
> - **Your prices.** Savings Plans, Reserved Instances, Spot, the free tier, negotiated discounts and taxes are ignored; everything is in US dollars at list price.
> - **Timing.** CloudTrail can take up to about 15 minutes to deliver an event, a window the model could not review adds nothing, and the estimate stops at the session's end: resources left running keep costing.

Tokens: the editor's own AI (Cursor's, Kiro's) and the analyses' own model calls are not counted.

## How it works

Design: [The budget](design/overview.md#the-budget), in [Architecture and design](design/overview.md).
