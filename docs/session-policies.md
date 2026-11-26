# Session policies

A session reaches only the AWS accounts you choose, with less access than you have, never more.

<!-- cards -->
- 🧱 [Account isolation](#only-the-accounts-you-choose): never the other accounts and roles your SSO sign-in reaches.
- 🪪 [The ceiling](#the-ceiling): your permissions, or a narrower limit you set; never more.
- 🔐 [Session policy](#choosing-a-session-policy): read-only by default, per session and profile; your own policies saved and picked again.
- 🚫 [Escalation guard](#escalation-guard): never another role; escalation denies proposed for admin-capable sessions.
- 🗑️ [Deleting resources](#deleting-resources): no delete, terminate or purge, or only of what the agent creates itself.
- 🏦 [Data in your accounts](#keeping-data-in-your-accounts): a data perimeter against copies to other accounts inside AWS.
- 🔌 [AWS through MCP only](#aws-through-mcp-only): the agent reaches AWS only through the AWS MCP Server, never the CLI or an SDK.

**In short:** sessions get `readonly`, Cactus's compact read-only policy, by default. Pass `-p PROFILE=POLICY` for one session, or add `policies:` rules to your configuration.

**The name.** *Session policy* is what Cactus calls the policy you choose for a session's profile, whatever its credentials. AWS has a name for each way: with scoped credentials (the default) it becomes a **scope-down policy** of `GetScopedCredentials`, one of the session's layers ([how they stack](#how-permissions-are-decided)); on a [cactus role](aws-setup.md#a-cactus-role) it is an AWS **session policy** of `AssumeRole`, in the strict sense. What it allows is the same either way.

## Only the accounts you choose

A session gets only the profiles you name (`-p`, or `profiles:`), each as a container profile of the same name with its own short-lived credentials. Your `~/.aws` and SSO login stay on your machine: the agent cannot reach your other accounts, nor assume another role ([several accounts](cli.md#working-with-several-accounts)).

## The ceiling

![Your SSO access, narrowed to the chosen accounts: your permission set is the ceiling, STS scopes it down with Cactus's guard layer and the session layer, grants add to the session layer, denies always win](images/cactus-permissions.png)

Cactus takes your profile's own temporary credentials and scopes them down with [`sts:GetScopedCredentials`](https://docs.aws.amazon.com/STS/latest/APIReference/API_GetScopedCredentials.html): what the session may do is what you may do, narrowed by the session policy. No role is deployed, and no session policy or grant can go beyond your own permissions. So the profile you give a session decides the most it could ever do: with an administrator permission set, only the session policy and the guards stand in the way.

**A ceiling of your own**, under your permissions and set once: `ceiling:` names a policy (as a session policy does: `readonly`, `poweruser`, an ARN) or a JSON file. It becomes a layer of its own, and layers intersect, so no session policy and no grant goes past it; a request for something outside it is marked so before you answer. Nothing is deployed. On a [cactus role](aws-setup.md#a-cactus-role) the role's own policy is the ceiling instead, set by whoever deploys it.

```yaml
ceiling: poweruser          # or ~/.cactus/policies/ceiling.json

ceiling:                    # or one per profile glob, first match wins; a profile none matches has none
  "prod-*": readonly
  "*": poweruser
```

For one session: `-s ceiling=…` (a mapping as JSON: `-s 'ceiling={"prod-eu": "readonly"}'`), or in the Web UI's start panel, each profile's **Ceiling**, or with no profile picked, **For the config's profiles** (*Options › AWS*); for every session, *Permissions › Configure*. In the Web UI the ceiling is picked from a list: none, the start panel's policies, your saved ones, or **Name, ARN or JSON file…** for any other. A ceiling given for one session replaces the configuration's: the start panel adds the configuration's after the profiles you set, so the others keep theirs.

## Choosing a session policy

**For one session**: `-p` ([syntax](cli.md#options)) or the Web UI's start form.

```bash
cactus ~/proj -p default=poweruser                          # a short form, a name or an ARN
cactus ~/proj -p dev=readonly -p dev=AmazonSQSFullAccess     # two policies for one profile (2,048 characters in all)
cactus ~/proj -p dev=~/.cactus/policies/mine.json           # a policy of your own, saved as a file
```

**Your own policies**: in the Web UI's start form, a profile's policy list ends with **New custom policy…**, where you paste or type a policy; it is saved in `~/.cactus/policies/<name>.json` and listed from then on under **Custom, saved**, for every profile and session. From the terminal, pass the file as the policy (`-p dev=PATH.json`): it is then that profile's whole session policy, unless you name others too.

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

**Names**: `readonly`, `viewonly` and `unrestricted`, [Cactus's own](#cactuss-own-policies); an ARN; an AWS managed policy name (paths included), else a customer managed one in that account; or a short form, `poweruser`, `admin` (`Access` added, case and punctuation ignored). Ambiguous names stop the start. Lookups need `iam:GetPolicy`, `iam:GetPolicyVersion` and `iam:ListPolicies`: the policy's document is read and copied into the session policy, since `GetScopedCredentials` takes inline policies only.

**Copied as they are, less what another one already allows**: an AWS or customer managed policy you name is read from IAM and its statements copied into the session policy, the statement ids and whitespace dropped. So it allows exactly what the managed policy allows, and its name means what it says. With several, an action one of them allows on every resource unconditioned is left out of the others (`ec2:DescribeVpcs` beside `readonly`'s `ec2:Describe*`), and statements alike but for their actions become one: the same permissions in fewer characters. Measured in November 2026, every AWS policy of the start panel's list fits beside `readonly` this way (`readonly` with `AWSLambda_FullAccess` takes 1,898 characters instead of 2,488).

**Several named policies apply together**, not one of them: a rule's `managed:` list (one per line in *Permissions › Configure › Policy rules*), `-p` repeated for a profile, or in the start panel **+ Add a policy** under a profile's session policy (the list then shows under *Names or ARNs…*, editable), allows what any of them allows: `readonly` with `orgreadonly`, `readonly` with `AWSLambda_FullAccess`.

**2,048 characters in all**: the named policies, the inline file and the grants share one session policy of 2,048 characters. The Web UI's start panel counts them under each profile's policy as you choose, the way the start will: the named policies compacted, the inline file, the grants saved for the workspace and any guard deny their own layers have no room for, then what is left for the requests of the session (or why it would not start). It reads only what a start reads first: the profile's account (`sts:GetCallerIdentity`) and the named policies from IAM. The guards' denies have up to two layers of their own before the session layer: their level shows in the bar's guard figure, and takes from the session layer only once those are full (and not at all for what the session policy cannot allow anyway: with `readonly`, IAM's writes are not denied, since nothing allows them). On a role the bar counts `AssumeRole`'s inline policy instead, where the guards' denies, the inline file and the grants go, so the escalation guard's level does show there (with `readonly`, about 700 characters off, 1,550 at `high`); when the grants leave no room, the denies move to scoped layers on the role's session (MemoryDB, Quick and CloudSearch refuse those), which the bar says. The named policies are counted against the ten `AssumeRole` takes by ARN. AWS's `ReadOnlyAccess` (about 100,000 characters), `ViewOnlyAccess` and `SecurityAudit` can never fit: that is why Cactus has [its own](#cactuss-own-policies), under other names. AWS's job-function policies (`job-function/NetworkAdministrator`, `DatabaseAdministrator`, `SystemAdministrator`) are 2,400 to 7,900 characters, and do not fit even compacted: Cactus's `netadmin`, `dbadmin` and `sysadmin` are parts of them that do ([below](#cactuss-own-policies)). Anything else the agent [asks for](permission-requests.md).

**On a [cactus role](aws-setup.md#a-cactus-role)**: the named policies go to `AssumeRole` by ARN, up to ten of any size, and Cactus's own become AWS's; the 2,048 characters are left to Cactus's denies, the inline file and the grants.

**The start panel's list** groups common AWS managed policies that fit: *Read-only* (Cactus's two, then S3, EC2, VPC, Lambda, DynamoDB, RDS, ECR, CloudFormation, CloudWatch Logs, SSM, IAM), *Development* (the full-access policies of Lambda, S3, EC2, SQS, SNS, Step Functions, Kinesis, CloudFormation, API Gateway, ELB, Route 53, and ECR's power user) and *Admin* (`PowerUserAccess`, Cactus's `netadmin`, `dbadmin` and `sysadmin`, `AdministratorAccess`). Any other name or ARN is typed as it is. Cactus's own are listed as what they are for the profile's credentials: on scoped credentials the compact part (`netadmin (Cactus's compact part of NetworkAdministrator)`), on a role the AWS policy (`netadmin (AWS NetworkAdministrator)`). The choice is the same name either way, so it stays right when you switch the credentials afterwards.

**Changing it while the session runs**: in the Web UI, a running session's **AWS access…** changes its profiles, credentials, session policies, ceiling, region and guards at once, the container left running, and Claude Code is told at its next step ([how](ui.md#local-and-remote)).

**Inline**: a JSON policy ([example](../examples/policies/dev-extra.json)) from a rule's `inline:` or `--policy-file [PROFILE=]PATH` (which replaces the rule's). Checked locally. A rule with no `Allow` is an error.

## Cactus's own policies

Seven policies Cactus writes itself, known without reading IAM. All but the last are compact stand-ins for AWS managed policies too large, or larger than needed, for scoped credentials: their names differ from AWS's on purpose, because they do not allow the same. They are **never wider** than AWS's: every action they allow is one the AWS policy allows on every resource, checked action by action against AWS's Service Reference (`tests/e2e/test_cactus_policies_aws_e2e.py`, last run in November 2026). Where a service's `Describe*` or `List*` takes in an action AWS's policy leaves out, the pattern is narrower or the service is left out.

| Name | What it allows | Compared with AWS's | On a cactus role |
|---|---|---|---|
| `readonly` (default) | The read actions (`Describe*`, `Get*`, `List*`, and a few such as `dynamodb:Query`, `logs:FilterLogEvents`, EC2's `Search*` for transit and local gateway routes) of the 31 services build and operations sessions read most: EC2, S3, Lambda, CloudWatch and its logs, DynamoDB, RDS, ECS, ECR, EKS, SNS, SQS, CloudFormation, IAM, KMS, SSM, API Gateway, EventBridge, Step Functions, Route 53, ELB, Auto Scaling, CloudFront, ACM, Secrets Manager (no secret values), CloudTrail, Athena (queries, workgroups, tables), Glue (databases, tables), ElastiCache, CodeBuild, tagging. Not Organizations: from a workload account, where sessions run, most of its reads are refused (only the management account or a delegated administrator makes them) | `ReadOnlyAccess` lists specific actions of every service (about 100,000 characters). `readonly` covers fewer services, by wildcard verbs, and none of the reads `ReadOnlyAccess` leaves out (Athena's session endpoint, which hands out a token; Glue's connections, which hold passwords): a read it leaves out is [asked for](permission-requests.md) | `ReadOnlyAccess` |
| `viewonly` | Only what there is and how it is set up: the main `Describe*` and `List*` actions of EC2 (instances, VPCs, subnets, security groups, routes, network interfaces, images, volumes, transit gateways and their routes), S3's two lists, Lambda, CloudWatch and its logs, DynamoDB, RDS, ECS, ECR, EKS, SNS, SQS, CloudFormation, IAM, KMS keys, EventBridge, Step Functions, Route 53, ELB, Auto Scaling, CloudFront, ACM, Athena, ElastiCache, CodeBuild, Bedrock's models, Organizations, and CloudTrail's trails and event history (`LookupEvents`, which `ViewOnlyAccess` grants too). Never what it holds: no object, item, log event, parameter value or query result | `ViewOnlyAccess` (the job function) is a long list of actions of its own; `viewonly` is a part of it: none of Secrets Manager's, SSM's parameters or CloudWatch's alarms, which `ViewOnlyAccess` does not have either | `ViewOnlyAccess` |
| `orgreadonly` | AWS Organizations' reads (`organizations:Describe*`, `List*`): the accounts, OUs and policies, from the management account or a delegated administrator. Named beside `readonly`, which leaves Organizations out: `-p mgmt=readonly -p mgmt=orgreadonly`. About 60 characters, where `AWSOrganizationsReadOnlyAccess` copied in takes about 390 | `AWSOrganizationsReadOnlyAccess` also has the account service's contact and region reads | `AWSOrganizationsReadOnlyAccess` |
| `netadmin`, `dbadmin`, `sysadmin` | Parts of AWS's job functions NetworkAdministrator, DatabaseAdministrator and SystemAdministrator that fit one layer, named in place of `readonly` (about 1,400 characters each, about 550 left for grants): of what each allows on every resource, about 89%, 99% and 95% of the actions, as the fewest wildcards that take in nothing it leaves out (`route53:*`, `ec2:*VpcPeering*`, `rds:*`...), and its other statements as they are (the few roles it may pass, `iam:PassRole`, which the [escalation guard](#escalation-guard) points out). What they leave out is asked for | Never wider than the job function, checked action by action like the others | The job function itself |
| `unrestricted` | Everything (`Allow *`): no session policy of its own, so only the guards, a [ceiling](#the-ceiling) and the credentials it comes from narrow it. **Unrestricted** in the Web UI. It allows IAM changes, so the [escalation guard](#escalation-guard) at `medium` is offered | `AdministratorAccess` holds the same statement; `unrestricted` needs no IAM read | `AdministratorAccess` |

Why compact: a scope-down policy is inline only, 2,048 characters, shared with the inline file and the grants. A wildcard verb per service keeps `readonly` near 1,350 characters and `viewonly` near 1,200, leaving room for the rest; the price is fewer services than AWS's, which a request adds as needed. The list is full: a service comes in only in place of one used less. AWS adds actions all the time, so a wildcard exact today may one day take in a new one before AWS's policy does: the end-to-end check above is what notices.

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
{"Sid": "DenyOutsideMcp", "Effect": "Deny", "Action": "*", "Resource": "*",
 "Condition": {"BoolIfExists": {"aws:ViaAWSMCPService": "false", "aws:IsMcpServiceAction": "false",
                                "aws:ViaAWSService": "false"}}}
```

- **The agent gets the server** as `aws-mcp`, next to your [`mcp_servers`](container.md#locking-installs), through AWS's MCP proxy, which signs with the session's credentials (all its profiles; the first unless a call names another). Its endpoint is the first profile's Region where the server has one, else one on the same continent. The agent is told to use it; without `mcp_only` nothing is said.
- **The AWS CLI, the SDKs, Terraform and the CDK** get `AccessDenied`. What the server may do is the rest of the session policy, grants included: read-only with `readonly`, as always.
- **Without AWS** (`-p none`) it does nothing.
- **The tools image** gets the proxy in a variant of its own (`cactus-devcontainer…-aws-mcp`), built the first time, a few minutes.
- **A granted permission** reaches the server when its credentials are renewed (within 15 minutes), or at once when you restart the MCP server.
- **Limits**: the Bedrock profile of `auth: bedrock` is not a session profile and gets no deny. Claude Code then runs only the config's MCP servers and `aws-mcp`, as with any `mcp_servers`. With `allowed_tools`, `mcp__aws-mcp__*` is always allowed.

## Deleting resources

`destructive_guard` (off by default; `-s destructive_guard=on` for one session, or **Deleting resources** in the Web UI's start panel and Settings) denies deleting, terminating and purging in about thirty services (EC2, S3, RDS, DynamoDB, Lambda, ECS, ECR, EKS, IAM, CloudWatch Logs, SNS, SQS, KMS key deletion, Secrets Manager, CloudFront, Route 53 and others), including the indirect ways that need no role: S3 and ECR lifecycle rules, CloudWatch Logs retention, a shorter Kinesis retention, DynamoDB TTL, KMS key deletion. It also denies taking a working resource apart without deleting it, where the service has such actions:

| Service | Also denied |
|---|---|
| EC2 | `Disable*` (a transit gateway route table's propagation, a VPN gateway's route propagation, EBS encryption by default...), `Disassociate*` (route tables, Elastic IPs, transit gateway attachments, instance profiles...), `Detach*` (volumes, internet and VPN gateways, network interfaces), `Release*` (an Elastic IP given back for good), `Deregister*` |
| Elastic Load Balancing, VPC Lattice | `Deregister*` (targets); ELB also `Remove*` (listener certificates) |
| Lambda, SQS | `Remove*` (the permission to call a function or send to a queue) |
| EventBridge | `Disable*`, `Remove*` (a rule, its targets) |
| KMS | `Disable*` (a key: what it encrypts can no longer be read) |
| SNS | `Unsubscribe` |
| ECS, EKS | `Deregister*` (task definitions, clusters); EKS also `Disassociate*` |
| Auto Scaling | `Detach*` (instances, load balancers) |
| CloudWatch Logs, Route 53 | `Disassociate*` (a log group's key, a hosted zone's VPC) |
| RDS | `Remove*` (a cluster from a global database, a role from a cluster) |

Not `Stop*` (started again as easily), `Revoke*` (a security group rule taken away is a tightening as often as an outage) nor `Modify*`, `Update*`, `Put*` (an overwrite, which no guard can tell from a change).

**A check on top, not a boundary**: the guard covers the services and actions above and no others, and IAM gives it no way to name them all (no wildcard in a service prefix). Treat it as one more safety net beside a narrow session policy, backups and the account's own protections (deletion protection, termination protection, SCPs), never as what keeps resources safe. Like every guard, a grant cannot lift it: a request for an action it denies on every resource is marked *denied by this session's guards even if approved* before you answer. Both credential modes.

**Only what the session can do is denied**: on scoped credentials a guard's deny of an action the session policy and grants never allow is left out, since the session layer refuses it anyway (layers intersect). A `readonly` session carries none of the destructive guard's denies, and their room goes to the grants; a grant that allows a destructive action brings its deny back at once, and a request whose denies no longer fit is refused with the reason. The matching is exact pattern arithmetic (does some action match both patterns), not a judgement: nothing is left out that the session could call.

| Value | The agent may delete |
|---|---|
| `off` (**Allowed**) | Whatever its policy allows |
| `on` (**Denied**) | Nothing listed, CloudFormation stacks included: it says what to delete and you do it |
| `own` (**Only what the agent creates**) | What it created itself: resources named with the workspace's marker, EC2, ELB, EFS and VPC Lattice resources tagged at creation, and the stacks named with the marker, with what is in them |

**With `own`**, the agent's instructions give it the workspace's marker, `workspace-` and eight characters of the workspace's hash (`workspace-1a2b3c4d`), and it starts the name of what it creates with it:

- **By name**: S3 buckets, Lambda functions, DynamoDB tables, SQS queues, SNS topics, log groups, ECR repositories, ECS and EKS clusters, secrets, SSM parameters, EventBridge rules, Step Functions, ElastiCache, Kinesis, Backup vaults, Auto Scaling groups. A name is given at creation and is part of the resource's ARN, which IAM checks: a resource that is not the agent's never carries the marker, and these services cannot rename one.
- **By tag**: EC2 (instances, volumes, security groups, snapshots...), Elastic Load Balancing, EFS and VPC Lattice (service networks, services, target groups, listeners), whose ARNs hold ids, not names. The tag is `workspace=<marker>`, or one you choose (**Tag at creation** in the Web UI, `destructive_tag: key=value`), and it counts only when given at creation (`TagSpecifications`, Terraform's `default_tags`): putting it on something that exists is denied. These are the services where IAM tells a tag given at creation from one added later (a `CreateAction` condition key, in AWS's Service Reference, checked for every service in November 2026); elsewhere a tag added later cannot be told from one given at creation, so the guard does not rely on it. A tag of your own that existing resources already carry makes them deletable too.
- **Through its stacks**: a CloudFormation or CDK stack named with the marker can be updated and deleted, by any means (`cdk deploy`, `aws cloudformation deploy`, SAM, Terraform's `aws_cloudformation_stack`), and CloudFormation removes its resources with the session's own credentials, which AWS marks (`aws:CalledVia`). RDS and IAM, which can rename a resource, and KMS keys, Route 53 zones, CloudFront distributions and API Gateway APIs, whose ARNs hold ids, are deleted only this way.

What keeps the agent to its own: changing or deleting a stack not named with the marker is denied; importing existing resources into a stack and moving them between stacks (stack refactoring) are denied; deleting through an S3 access point or a Lambda alias, the two ARNs where the agent's name can sit on someone else's resource, is denied.

**Limits**: overwriting is not deleting (an object overwritten in S3; a stack's bucket, topic or queue policy replacing an existing one, removed with the stack); DynamoDB items can still be deleted with `BatchWriteItem` (denying it would deny its writes too), and with `own` on scoped credentials also with a PartiQL `DELETE` or by shortening an AWS Backup recovery point's lifecycle (see *On a cactus role* below); services not listed are not covered; a service acting with a role of its own (a Lambda function, a stack's service role: `iam:PassRole`, which the escalation guard's `medium` denies) is outside the session's policy. Tested on a real account in November 2026: names (SQS queues, log groups, S3 buckets, a marker in the middle of a name, access points), EC2 security groups, ECS clusters, ELB target groups, and stacks made from change sets. `tagged`, its name in 0.2.0, still works and means `own`.

**On a cactus role** the guard covers more, because there the denies have policy layers of their own (named policies go by ARN, and what permission requests grant goes in AssumeRole's policy). On scoped credentials the same denies would overflow into the layer that holds your grants and take the room permission requests need, so they are left out there:

| | Scoped credentials | A cactus role |
|---|---|---|
| PartiQL `DELETE`, a shortened Backup recovery point lifecycle | `on` only | `on` and `own` |
| Glue, Athena, SageMaker, CodeBuild, CodePipeline, Firehose, OpenSearch (its data's HTTP `DELETE` too), Elastic Beanstalk, Batch, EventBridge Scheduler and Pipes, CloudWatch alarms and dashboards, Glacier, Timestream, DAX, MSK, Amazon MQ, App Runner | Not covered | `on`; `own` by name, like the services above |
| Redshift, CodeCommit (they can rename) | Not covered | `on`; `own` only through the agent's stacks |
| With `on`, about fifty more: the security services (CloudTrail Lake, GuardDuty, Config, Security Hub, Macie), S3 Express (its buckets: objects are deleted through an S3 Express session, which the guard cannot tell from a read) and S3 Tables, Route 53 domains and Resolver, Cognito, AppSync, Amplify, ACM and Private CA, EMR (clusters terminated too) and EMR Serverless, SES, Lightsail, WorkSpaces, FSx, Transfer Family, DataSync, DMS, Bedrock, OpenSearch Serverless, MemoryDB, IoT, AppConfig, Cloud Map, WAF, Network Firewall, Storage Gateway, QuickSight, Lake Formation, Managed Airflow, CodeArtifact, CodeDeploy, Image Builder, Directory Service, Keyspaces, Redshift Serverless, Managed Grafana and Prometheus, Data Lifecycle Manager, X-Ray, CloudWatch Synthetics | Not covered | `on` only (with `own` they would need names the agent gives, which many of them do not carry in their ARNs) |


## Security

- **Broad policies are the risk**: `PowerUserAccess` changes most resources, `AdministratorAccess` also IAM. Start narrow and let the agent [ask for more](permission-requests.md), or raise the guard.
- **Your own permissions are the hard limit**: a grant you approve can reach anything your profile can do, unless a `ceiling` or a [cactus role](aws-setup.md#a-cactus-role) narrows it.
- **Left to your organization**: turning off Config, GuardDuty or Security Hub. Deny it with SCPs.

## Reference

### How permissions are decided

| Layer | Set by | Example |
|---|---|---|
| Your own permissions (the ceiling) | Your permission set or role, SCPs, resource policies | An SSO permission set |
| Guard layers | Cactus: `Allow *` minus role assumption, the guards, `mcp_only`; one or two, as the denies need | `sts:AssumeRo*` |
| Session layer | You: up to 10 named policies and one inline file, copied into one policy | `readonly` (default) |
| Grants | [Requests](permission-requests.md) you approve, in the session layer | `s3:PutObject` on a prefix |

Each layer is a `GetScopedCredentials` call on the credentials of the one before: AWS allows a request only when every layer and your own permissions allow it, and an explicit deny in any of them wins. On a [cactus role](aws-setup.md#a-cactus-role) the role's own permissions are the ceiling, and the guards, your policies and the grants are one `AssumeRole` session policy (the named ones by ARN); guards that do not fit there are scoped onto the role's session.

**Role assumption is always denied** (`sts:AssumeRole*`, `sts:AssumeRoot`): a role's credentials would carry none of the layers.

### Size limits

STS takes three layers of 2,048 characters each. The session layer holds the named policies, the inline file and the grants together. The guards' denies fill the guard layers first, and only what does not fit there goes in the session layer's free room: a deny counts the same in any layer. Only the denies of what the session can do are packed (see *Only what the session can do is denied* above). Every combination of the options in the start form fits: with the escalation guard at `high`, the exfiltration guard, `own` for deleting, `mcp_only` and a remote host's denies, `readonly` leaves about 690 characters for grants, `unrestricted` about 850, `poweruser` about 800. A `ceiling` takes a layer's room of its own: with the largest guards it may not fit, and the start says so. STS also limits the whole session token, which Cactus shows as a percentage, warning above 80%. Short of space, prefer a narrower policy of your own to a broad named one, or a [cactus role](aws-setup.md#a-cactus-role), where named policies cost no characters and guards that do not fit its inline policy are scoped onto its session (the services that refuse scoped credentials are then out of reach).

*How it works and why:* STS enforces every layer on every call: [AWS access](design/overview.md#aws-access).
