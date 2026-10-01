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

> **Approximate.** The AWS budget is an indicative estimate made from what CloudTrail shows, not a bill. It can be well below what the session really costs ([Limits](#limits)). Check the AWS Billing console, and set limits that must hold in [AWS Budgets](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html).

AWS's own billing data comes too late for a running session (AWS Budgets, for one, is updated up to three times a day, 8 to 12 hours apart), so the AWS budget is built from CloudTrail, with [live monitoring](reports.md#live-monitoring), in two parts:

1. **Priced by your machine.** For the resources agents start most, the CloudTrail event says what was created (an instance type, a volume size, a database class) and the stop or delete event says when it ended. Cactus looks up its on-demand price for that region and counts it for as long as it runs, with no model.
2. **Estimated by the model.** For every other call, the review of each window also estimates what it costs once and per hour. It sees what your machine priced and says if something there looks wrong. It adds no model call, and none for a quiet window.

Without live monitoring the AWS budget is not checked, and the start says so. When it is on, the start and the Web UI say that the figure is approximate.

### Prices

| Source | When | Covers |
|---|---|---|
| [AWS Price List Query API](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/using-price-list-query-api.html) (`pricing:GetProducts`) | A host profile may call it: `budget.pricing_profile`, else the session's own profiles in turn | Every resource below |
| The public data AWS's pricing pages load (no credentials; not a documented API) | Without the permission | EC2 instances only |
| The model's own knowledge | Neither has the price | The rest |

Prices are cached in `~/.cactus/pricing-cache.json` for a week, so a resource type is looked up once. Add `pricing:GetProducts` to your permission set ([Setting up AWS](aws-setup.md#prerequisites-and-permissions)) or name a profile that has it:

```yaml
budget:
  aws_usd: 20
  pricing_profile: billing   # optional: a host profile allowed pricing:GetProducts
```

### Resources priced by your machine

| Service | Started by | Ended by | Priced |
|---|---|---|---|
| EC2 instances | `RunInstances`, `StartInstances` | `StopInstances`, `TerminateInstances` | Linux, shared tenancy, on demand |
| EBS volumes | `CreateVolume` | `DeleteVolume` | Per GB-month, by volume type (not extra IOPS or throughput) |
| NAT gateways, public IPv4 addresses | `CreateNatGateway`, `AllocateAddress` | `DeleteNatGateway`, `ReleaseAddress` | Per hour (not data processed) |
| Interface VPC endpoints | `CreateVpcEndpoint` | `DeleteVpcEndpoints` | Per hour and Availability Zone |
| Load balancers | `CreateLoadBalancer` | `DeleteLoadBalancer` | The hourly fee (not capacity units) |
| RDS (MySQL, PostgreSQL, MariaDB, Aurora), DocumentDB, Neptune | `CreateDBInstance`, `StartDBInstance` | `StopDBInstance`, `DeleteDBInstance` | Per instance, Single- or Multi-AZ, and the storage until the instance is deleted |
| ElastiCache | `CreateCacheCluster`, `CreateReplicationGroup` | the matching `Delete…` | Per node |
| EKS | `CreateCluster` | `DeleteCluster` | The control plane (nodes are EC2 instances, above, when the agent starts them) |
| OpenSearch | `CreateDomain` | `DeleteDomain` | Per instance, dedicated masters included (not storage) |
| Redshift | `CreateCluster`, `ResumeCluster` | `PauseCluster`, `DeleteCluster` | Per node |
| KMS keys, Secrets Manager secrets, Route 53 hosted zones | `CreateKey`, `CreateSecret`, `CreateHostedZone` | `ScheduleKeyDeletion`, `DeleteSecret`, `DeleteHostedZone` | The monthly fee, per hour |

A resource the session did not create (an instance started again after an earlier session) is left to the model: its type is not in the session's events.

### Costly commitments and subscriptions

Some calls spend a lot the moment they succeed, or start a charge that is hard to stop. With live monitoring, each one raises an alert at once, whatever the budget and whatever the model thinks of the task; the report lists them too:

- **commitments** (high): reserved instances or nodes of EC2, RDS, ElastiCache, Redshift, OpenSearch, MemoryDB, DynamoDB; Savings Plans; Dedicated Hosts and their reservations; EC2 Capacity Blocks; Shield Advanced; domain registrations, transfers and renewals; Bedrock Provisioned Throughput; Outposts orders; Snow Family jobs; Direct Connect connections; QuickSight subscriptions;
- **services billed by volume from then on** (medium): EC2 Capacity Reservations, Kendra indexes, SageMaker endpoints, GuardDuty, Macie, Security Hub, Inspector, Detective, AWS Config recorders, CloudTrail Lake event data stores, Global Accelerator, WorkSpaces, FSx file systems, Transfer Family servers.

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
> - **Usage billed without a call.** Data transfer, storage that grows or simply stays (S3, snapshots, logs), per-request and per-GB charges (API Gateway, CloudWatch, NAT processing, load balancer capacity units), model tokens: CloudTrail has no event for the amount used.
> - **Resources other services start for you.** Instances launched by Auto Scaling, EKS node groups or Elastic Beanstalk, resources made by a CloudFormation stack with a service role, jobs a pipeline runs: they are called with the service's credentials, not the session's, so they are not the session's events. Only the call that set them up is seen, and its cost is at best guessed.
> - **Other regions.** Events are looked up in each profile's region and in us-east-1 (where global services such as IAM log): a resource the agent starts in another region is not seen.
> - **Read events** are included only with `analysis.level: low`; a window keeps at most 150 events.
> - **Your prices.** Everything is at on-demand list price in US dollars: Savings Plans, Reserved Instances, Spot, the free tier, negotiated discounts and taxes are ignored; an EC2 instance is priced as Linux.
> - **Timing.** CloudTrail can take up to about 15 minutes to deliver an event, a window the model could not review adds nothing of its own, and the estimate stops at the session's end: resources left running keep costing.

Tokens: the editor's own AI (Cursor's, Kiro's) and the analyses' own model calls are not counted.

## How it works

Design: [The budget](design/overview.md#the-budget), in [Architecture and design](design/overview.md).
