# Session budget

An indicative limit per session on the agents' tokens and the AWS spend, with an alert or a hard stop.

<!-- cards -->
- 💰 [Token budget](#tokens): every agent's tokens, counted exactly from the journal.
- 💰 [AWS spend](#aws-spend): an estimate from the session's CloudTrail events, priced on your machine.
- 🚨 [Costly commitments](#costly-commitments): calls that spend a lot at once are flagged, budget or not.
- ⚙️ [Alert or enforce](#over-the-budget): you are offered to stop, or Cactus stops the session or its AWS access.

**In short:** set `budget.agent_tokens` and `budget.aws_usd` (the latter needs [live monitoring](reports.md#live-monitoring)). None by default.

```yaml
budget:
  agent_tokens: 2000000   # null (default): none
  aws_usd: 20             # needs analysis.monitor_minutes
  enforce: false          # true: over budget, stop the session (tokens) or revoke its AWS credentials (AWS)
  pricing_profile: billing   # optional: a host profile allowed pricing:GetProducts
```

In the [Web UI](ui.md): *Analysis › Configure*. One session: `-b tokens=500000,aws=5,enforce=true` (`0`: none), or the start panel's *Options › Analysis and budget* (**Over budget** for `enforce`). *Analysis › Monitoring* shows the use.

## Tokens

- **Counted every minute** from the [journal](reports.md#the-chat-journal): input, cache writes and output of every agent and subagent. Cache reads (a tenth of the input price) are shown, not counted; nor are the editor's own AI and the analyses.
- **The agent knows** its budget (managed instructions, also with `-p none`) and its use (`cactus-budget.txt`, read-only), so it can avoid costly calls. With `ask_access: false`, only the file.

## AWS spend

With an AWS budget (`aws_usd`), each live monitoring window is priced: your machine prices the resources agents start most from the AWS Price List, the model estimates the rest. Exact prices need `pricing:GetProducts` for `budget.pricing_profile` or the session's profiles; without it, only EC2 is priced, from public data.

### What the AWS estimate does not see

> **Approximate.** An estimate at on-demand list prices from the session's management events, not a bill. It misses data events (S3 objects, Lambda invocations, DynamoDB items), usage without a call (data transfer, storage over time, per-request charges), resources other services start (Auto Scaling, CloudFormation with a service role), regions other than the profiles' and us-east-1, and your discounts and free tier. Check the Billing console, and set hard limits in [AWS Budgets](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html), or with a [spend limit](https://docs.aws.amazon.com/accounts/latest/reference/create-spend-limit.html): the most a project may cost per month, after which AWS pauses its resources (in AWS Settings, being released to a limited number of accounts).

## Costly commitments

Calls that spend a lot at once, or start a charge hard to stop, alert immediately with [live monitoring](reports.md#live-monitoring) on, budget or not, and appear in the report:

| Severity | Calls |
|---|---|
| High | Reserved capacity, Savings Plans, Dedicated Hosts, Shield Advanced, domains, Bedrock Provisioned Throughput |
| Medium | SageMaker endpoints, GuardDuty, Macie, AWS Config recorders, FSx |

## Over the budget

| Over the budget | `enforce: false` (default) | `enforce: true` |
|---|---|---|
| Tokens | **Stop session** offered | The session stops |
| AWS spend | **Revoke AWS session** or **Stop session** offered | AWS credentials deleted and no longer renewed (a copy taken before works until it expires, 30 minutes at most); the container keeps running |

Each limit is reported once, in the Web UI and VS Code; a terminal asks (`[s]` stop, `[r]` revoke, Enter carries on).

## Security

- **Not a quota**: the agent can overshoot between two checks (a minute for tokens, a window for AWS).
- **`enforce` acts on an estimate**, the one decision Cactus takes for you, set by you beforehand.
- **Hard limits belong in AWS**: AWS Budgets, a monthly [spend limit](https://docs.aws.amazon.com/accounts/latest/reference/create-spend-limit.html) on a project, SCPs and a narrow session policy.

*How it works and why:* counted on your machine: [The budget](design/overview.md#the-budget).
