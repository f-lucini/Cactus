# Session policies

A session reaches only the AWS accounts you choose, with less access than you have, never more.

<!-- cards -->
- 🧱 [Account isolation](#only-the-accounts-you-choose): never the other accounts and roles your SSO sign-in reaches.
- 🪪 [Your permissions, scoped down](#your-permissions-are-the-ceiling): nothing to deploy; the session never does more than you can.
- 🔐 [Session policy](#choosing-a-session-policy): read-only by default, per session and profile.
- 🚫 [Escalation guard](#escalation-guard): no hopping to another role, ever; denies against privilege escalation, proposed at start for admin-capable sessions.
- 🔌 [AWS through MCP only](#aws-through-mcp-only): the agent reaches AWS only through the AWS MCP Server, never the CLI or an SDK.
- 🏦 [Data in your accounts](#keeping-data-in-your-accounts): a data perimeter against copies to other accounts inside AWS.
- 🗑️ [Deleting resources](#deleting-resources): no delete, terminate or purge, or only the agent's own CloudFormation stacks.

**In short:** sessions get `readonly`, Cactus's compact read-only policy, by default. Pass `-p PROFILE=POLICY` for one session, or add `policies:` rules to your configuration.

## Only the accounts you choose

A session gets only the profiles you name (`-p`, or `profiles:`), each as a container profile of the same name with its own short-lived credentials. Your `~/.aws` and SSO login stay on your machine: the agent cannot reach your other accounts, nor assume another role ([several accounts](cli.md#working-with-several-accounts)).

## Your permissions are the ceiling

![Your SSO access, narrowed to the chosen accounts: your permission set is the ceiling, STS scopes it down with Cactus's guard layer and the session layer, grants add to the session layer, denies always win](images/cactus-permissions.png)

Cactus takes your profile's own temporary credentials and scopes them down with [`sts:GetScopedCredentials`](https://docs.aws.amazon.com/STS/latest/APIReference/API_GetScopedCredentials.html): what the session may do is what you may do, narrowed by the session policy. No role is deployed, and no session policy or grant can go beyond your own permissions. So the profile you give a session decides the most it could ever do: with an administrator permission set, only the session policy and the guards stand in the way.

**A ceiling of your own**, under your permissions and set once: `ceiling:` names a policy (as a session policy does: `readonly`, `poweruser`, an ARN) or a JSON file. It becomes a layer of its own, and layers intersect, so no session policy and no grant goes past it; a request for something outside it is marked so before you answer. Nothing is deployed. On a [cactus role](aws-setup.md#a-cactus-role) the role's own policy is the ceiling instead, set by whoever deploys it.

```yaml
ceiling: poweruser          # or ~/.cactus/policies/ceiling.json
```

## Choosing a session policy

**For one session**: `-p` ([syntax](cli.md#options)) or the Web UI's start form.

```bash
cactus ~/proj -p default=poweruser                          # a short form, a name or an ARN
cactus ~/proj -p dev=readonly -p dev=AmazonSQSFullAccess     # two policies for one profile (2,048 characters in all)
```

**By default** the configuration decides: `-p`, then the first rule matching the profile, then `default` (`null`: an unmatched profile stops the session).

```yaml
policies:
  default:
    managed: [readonly]
  rules:
    - match: "prod-*"
      managed: [AmazonS3ReadOnlyAccess]
    - match: ["dev-*", sandbox]
      managed: [readonly, AWSLambda_FullAccess]
      inline: ~/.cactus/policies/dev-extra.json
```

**Names**: `readonly`, Cactus's own; an ARN; an AWS managed policy name (paths included), else a customer managed one in that account; or a short form, `poweruser`, `admin` (`Access` added, case and punctuation ignored). Ambiguous names stop the start. Lookups need `iam:GetPolicy`, `iam:GetPolicyVersion` and `iam:ListPolicies`: the policy's document is read and copied into the session policy, since `GetScopedCredentials` takes inline policies only.

**2,048 characters in all**: the named policies, the inline file and the grants share one session policy of 2,048 characters (whitespace and statement ids dropped). AWS's `ReadOnlyAccess` (about 100,000 characters), `ViewOnlyAccess` and `SecurityAudit` can never fit: that is why `readonly` exists. It allows the read actions (`Describe*`, `Get*`, `List*` and the like) of about thirty common services, minus reads of secret values; anything else the agent [asks for](permission-requests.md).

**On a [cactus role](aws-setup.md#a-cactus-role)**: the named policies go to `AssumeRole` by ARN, up to ten of any size, and `readonly` is AWS's `ReadOnlyAccess`; the 2,048 characters are left to Cactus's denies, the inline file and the grants.

**Inline**: a JSON policy ([example](../examples/policies/dev-extra.json)) from a rule's `inline:` or `--policy-file [PROFILE=]PATH` (which replaces the rule's). Checked locally. A rule with no `Allow` is an error.

## Keeping data in your accounts

`aws s3 cp s3://yours/data s3://theirs/data` copies inside AWS, unseen by the [network allowlist](egress.md). The [exfiltration guard](egress.md#exfiltration-guard) denies the main ways out. For a list of your own (your organization allowed, other services), a data perimeter, [examples/policies/data-perimeter.json](../examples/policies/data-perimeter.json), denies writes to other accounts' resources:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Sid": "KeepDataInThisAccount",
    "Effect": "Deny",
    "Action": ["s3:PutObject", "sqs:SendMessage", "sns:Publish", "lambda:InvokeFunction", "events:PutEvents",
               "kinesis:PutRecord", "kinesis:PutRecords", "firehose:PutRecord", "firehose:PutRecordBatch",
               "dynamodb:PutItem", "dynamodb:BatchWriteItem"],
    "Resource": "*",
    "Condition": {"StringNotEquals": {"aws:ResourceAccount": "${aws:PrincipalAccount}"}}
  }]
}
```

- **Use it as a rule's `inline:`** (one file per rule: merge it in). About 400 of the 2,048 characters; one file serves every account.
- **Your other accounts are denied too.** To allow your organization, compare `"aws:ResourceOrgID": "${aws:PrincipalOrgID}"`.
- **Add only actions whose service sets `aws:ResourceAccount`** ([Service Authorization Reference](https://docs.aws.amazon.com/service-authorization/latest/reference/reference.html)), or your own resources are denied too.
- **Not covered**: other keys or presigned URLs (need TLS inspection); exposing your own resources, such as a public bucket policy or a shared snapshot (the [exfiltration guard](egress.md#exfiltration-guard), a narrower policy or SCPs).

## Escalation guard

Denies against privilege escalation, in the session's guard layer. A deny always wins: nothing it denies can be granted back.

| Level | Also denies | Use it when |
|---|---|---|
| `off` (default) | Role assumption only | The session policy is already narrow |
| `low` | Users, keys, certificates and identity providers that outlive the session; `cloudtrail:StopLogging`, `DeleteTrail` | Building and deploying (`iam:PassRole` and IAM policy edits stay) |
| `medium` | `iam:PassRole`, creating roles, changing IAM policies, trust policies, boundaries, Identity Center assignments | No IAM changes (blocks code that creates or passes roles) |
| `high` | Running code as an existing role: Lambda, Glue, SSM and ECS exec, EC2 Instance Connect, CodeBuild, CloudFormation, EC2 user data and launch templates, SageMaker presigned URLs | Reviewing or operating, not building |

Set it with `escalation_guard:`, `-g`, or *Options › AWS* in the Web UI.

**Automatic `medium`**: when a profile's session policy allows IAM escalation (typically `AdministratorAccess`); the terminal asks first (Enter: yes), the Web UI shows a yellow triangle. `PowerUserAccess` and `readonly` never trigger it. Your own permissions are not read: the session policy alone decides.

## AWS through MCP only

`mcp_only: true` (off by default; `-s mcp_only=true` for one session, or *Options › AWS* in the Web UI) leaves the agent one way to AWS: the [AWS MCP Server](https://docs.aws.amazon.com/agent-toolkit/latest/userguide/getting-started-aws-mcp-server.html). Every profile's guard layer gets one more deny, on every request that does not come through an AWS managed MCP server (the `aws:ViaAWSMCPService` key), apart from the server's check of its own action (`aws:IsMcpServiceAction`) and what a service does on the session's behalf after such a request (`aws:ViaAWSService`, S3 decrypting with KMS, say):

```json
{"Sid": "CactusDenyOutsideMcp", "Effect": "Deny", "Action": "*", "Resource": "*",
 "Condition": {"BoolIfExists": {"aws:ViaAWSMCPService": "false", "aws:IsMcpServiceAction": "false",
                                "aws:ViaAWSService": "false"}}}
```

- **The agent gets the server** as `aws-mcp`, next to your [`mcp_servers`](container.md#locking-installs), through AWS's MCP proxy, which signs with the session's credentials (all its profiles; the first unless a call names another). Its endpoint is the first profile's Region where the server has one, else one on the same continent. The agent is told to use it; without `mcp_only` nothing is said.
- **The AWS CLI, the SDKs, Terraform and the CDK** get `AccessDenied`. What the server may do is the rest of the session policy, grants included: read-only with `readonly`, as always.
- **Without AWS** (`-p none`) it does nothing.
- **The tools image** gets the proxy in a variant of its own (`cactus-devcontainer…-aws-mcp`), built the first time, a few minutes.
- **A granted permission** reaches the server when its credentials are renewed (within 15 minutes), or at once when you restart the MCP server.
- **Limits**: the Bedrock profile of `auth: bedrock` is not a session profile and gets no deny. Claude Code then runs only the config's MCP servers and `aws-mcp`, as with any `mcp_servers`. With `allowed_tools`, `mcp__aws-mcp__*` is always allowed. The deny takes 197 characters of the guard layer, none of your session policy's.

## Deleting resources

`destructive_guard` (off by default; `-s destructive_guard=on` for one session, or **Deleting resources** in the Web UI's start panel and Settings) denies deleting, terminating and purging in about thirty services (EC2, S3, RDS, DynamoDB, Lambda, ECS, ECR, EKS, IAM, CloudWatch Logs, SNS, SQS, KMS key deletion, Secrets Manager, CloudFront, Route 53 and others), including the indirect ways that need no role: S3 lifecycle rules, DynamoDB TTL, KMS key deletion. Like every guard, a grant cannot lift it. Both credential modes.

| Value | The agent may delete |
|---|---|
| `off` | Whatever its policy allows |
| `on` | Nothing listed, CloudFormation stacks included: it says what to delete and you do it |
| `tagged` | What it created with the workspace's tag: EC2, ECS, Elastic Load Balancing and EFS resources directly (Terraform, the CLI); anything else through the CloudFormation stacks it created with that tag |

**With `tagged`**, the tag is `cactus-workspace=<the workspace's hash>`, and it counts only when given at creation: putting it on something that exists is denied. On **EC2** (instances, volumes, security groups, snapshots...: `TagSpecifications`, Terraform's `default_tags`), **ECS**, **Elastic Load Balancing** and **EFS**, the agent deletes what it created with the tag directly. These are the services where IAM tells a tag given at creation from one added later (a `CreateAction` condition key, in AWS's Service Reference); on the others (Lambda, S3, RDS, DynamoDB, SQS, SNS, KMS, Secrets Manager, Logs, ECR, EKS...) the call that tags a new resource also tags an existing one, so a tag there could be put on someone else's resource to delete it, and only CloudFormation deletes them.

For those, the agent creates each stack with `CreateStack`, tagged the same way (its instructions say how: `aws cloudformation create-stack --tags`, CDK `cdk deploy --method=direct --tags`, Terraform's `aws_cloudformation_stack`), and may then update and delete those stacks, change sets included: CloudFormation removes their resources with the session's own credentials, which AWS marks (`aws:CalledVia`), and only those deletes pass. A stack's first deployment cannot be a change set (`aws cloudformation deploy`, SAM, CDK's default): the stack it creates has no tags until it runs, and nothing in IAM tells it from a change set on someone else's stack, so it is denied. What keeps the agent to its own stacks:

- a delete made directly (the CLI, an SDK, Terraform's own resources) is denied, but on EC2, ECS, ELB and EFS resources created with the tag;
- changing or deleting a stack without the workspace's tag is denied, and so is putting that tag on one;
- importing existing resources into a stack, moving them between stacks (stack refactoring) and stacks with a service role are denied.

**Limits**: overwriting is not deleting (an object overwritten in S3; a stack's bucket, topic or queue policy replacing an existing one, removed with the stack); services not listed are not covered; a service acting with a role of its own (a Lambda function the agent creates: `iam:PassRole`, which the escalation guard's `medium` denies) is outside the session's policy. With `tagged` the denies take about 2,300 characters: on scoped credentials they spread over the two guard layers (beside the escalation guard up to `medium` and the exfiltration guard; with `high` as well, use `on`); on a cactus role they do not fit the inline session policy's 2,048, so use `on` there (about 700). Tested on a real account in November 2026: EC2 security groups, ECS clusters, ELB target groups, SQS queues and CloudFormation stacks.

## Security

- **Broad policies are the risk**: `PowerUserAccess` changes most resources, `AdministratorAccess` also IAM. Start narrow and let the agent [ask for more](permission-requests.md), or raise the guard.
- **Your own permissions are the hard limit**: a grant you approve can reach anything your profile can do, unless a `ceiling` or a [cactus role](aws-setup.md#a-cactus-role) narrows it.
- **Left to your organization**: turning off Config, GuardDuty or Security Hub. Deny it with SCPs.

## Reference

### How permissions are decided

| Layer | Set by | Example |
|---|---|---|
| Your own permissions (the ceiling) | Your permission set or role, SCPs, resource policies | An SSO permission set |
| Guard layer | Cactus: `Allow *` minus role assumption, the guards, `mcp_only`; a second one if the denies need it | `sts:AssumeRo*` |
| Session layer | You: up to 10 named policies and one inline file, copied into one policy | `readonly` (default) |
| Grants | [Requests](permission-requests.md) you approve, in the session layer | `s3:PutObject` on a prefix |

Each layer is a `GetScopedCredentials` call on the credentials of the one before: AWS allows a request only when every layer and your own permissions allow it, and an explicit deny in any of them wins. On a [cactus role](aws-setup.md#a-cactus-role) the role's own permissions are the ceiling, and the guards, your policies and the grants are one `AssumeRole` session policy (the named ones by ARN).

**Role assumption is always denied** (`sts:AssumeRole*`, `sts:AssumeRoot`): a role's credentials would carry none of the layers.

### Size limits

The session layer holds 2,048 characters: the named policies, the inline file and the grants together. The guard layer has 2,048 of its own, and a second one when the denies need more (with `high` and the exfiltration guard, say), so the guards never take room from your policies. STS also limits the whole session token, which Cactus shows as a percentage, warning above 80%. Short of space, prefer a narrower policy of your own to a broad named one, or a [cactus role](aws-setup.md#a-cactus-role), where named policies cost no characters.

## How it works

STS enforces every layer on every call. Design: [AWS access](design/overview.md#aws-access).
