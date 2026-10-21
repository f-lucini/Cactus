# Session policies

A session reaches only the AWS accounts you choose, with less access than you have, inside a ceiling no request can pass.

<!-- cards -->
- 🧱 [Only the accounts you choose](#only-the-accounts-you-choose): never the other accounts and roles your SSO sign-in reaches.
- 🪪 [A dedicated role as the ceiling](#the-cactus-role-is-the-ceiling): the most Cactus can ever assume, deployable across the organization.
- 🔐 [A narrower session policy](#choosing-a-session-policy): read-only by default, per session and profile.
- 📦 [Exfiltration guard](#exfiltration-guard): optional denies against copying data out of your accounts through AWS.
- 🚫 [Escalation guard](#escalation-guard): no hopping to another role, ever; denies against privilege escalation, proposed at start for admin-capable sessions.

**In short:** sessions get `ReadOnlyAccess` by default. Pass `-p PROFILE=POLICY` for one session, or add `policies:` rules to your configuration.

![Your SSO access, narrowed to the chosen accounts: the Cactus role is the ceiling, the session policy narrows it, grants add to it, denies always win](images/cactus-permissions.png)

## Only the accounts you choose

A session gets only the profiles you name (`-p`, or `profiles:`), each as a container profile of the same name with its own short-lived credentials. Your `~/.aws` and SSO login stay on your machine: the agent cannot reach your other accounts, nor assume another role ([several accounts](cli.md#working-with-several-accounts)).

## The Cactus role is the ceiling

In each account the session assumes a dedicated role (`CactusAgentRole` by default). Its policy is the **ceiling**: no session policy or grant goes beyond it. Deploy it yourself with `cactus setup`, or an administrator deploys it across the organization, a ceiling per OU or team ([Setting up AWS](aws-setup.md)). IAM Identity Center cannot narrow a permission set's credentials; a role can.

## Choosing a session policy

**For one session**: `-p` ([syntax](cli.md#options)) or the Web UI's start form.

```bash
cactus ~/proj -p default=poweruser                          # a short form, a name or an ARN
cactus ~/proj -p dev=readonly -p dev=AWSLambda_FullAccess    # two policies for one profile
```

**By default** the configuration decides: `-p`, then the first rule matching the profile, then `default` (`null`: an unmatched profile stops the session).

```yaml
policies:
  default:
    managed: [ReadOnlyAccess]
  rules:
    - match: "prod-*"
      managed: [job-function/ViewOnlyAccess]
    - match: ["dev-*", sandbox]
      managed: [ReadOnlyAccess, AWSLambda_FullAccess]
      inline: ~/.cactus/policies/dev-extra.json
```

**Names**: an ARN; an AWS managed policy name (paths included), else a customer managed one in that account; or a short form, `readonly`, `poweruser`, `viewonly`, `admin`, `securityaudit` (`Access` added, case and punctuation ignored). Ambiguous names stop the start. Lookups need `iam:GetPolicy` and `iam:ListPolicies`.

**Inline**: a JSON policy ([example](../examples/policies/dev-extra.json)) from a rule's `inline:` or `--policy-file [PROFILE=]PATH` (which replaces the rule's). Checked locally; Cactus adds its denies. A rule with no `Allow` is an error.

## Keeping data in your accounts

`aws s3 cp s3://yours/data s3://theirs/data` copies inside AWS, unseen by the [network allowlist](egress.md). The [exfiltration guard](#exfiltration-guard) denies the main ways out. For a list of your own (your organization allowed, other services), a data perimeter, [examples/policies/data-perimeter.json](../examples/policies/data-perimeter.json), denies writes to other accounts' resources:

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
- **Not covered**: other keys or presigned URLs (need TLS inspection); exposing your own resources, such as a public bucket policy or a shared snapshot (the exfiltration guard, a narrower policy or SCPs).

## Exfiltration guard

Optional denies against moving data out of the account through AWS's own APIs, added to every profile's inline policy for that profile's account. Off by default.

| Statement | Denies |
|---|---|
| `CactusDenyExfilWrite` | Writing to another account's resources: S3 objects (copies, uploads, exports other services write as the session), SQS messages, SNS publishes, Kinesis records, Lambda invocations, ECR image pushes |
| `CactusDenyExfilShare` | Sharing your own data: S3 bucket and access point policies, ACLs, replication (S3 and ECR); AMI, EBS snapshot and RDS or Aurora snapshot permissions; ECR repository policies; AWS RAM shares |
| `CactusDenyExfilFn` | Lambda permissions (functions and layers) for anything but an AWS service: no public function URL, no other account |

Set it with `exfiltration_guard: true`, `-x true`, or *Launch options › AWS* in the Web UI.

- **About 700 of the 2,048 inline characters**, shown with the escalation guard's in the Web UI.
- **It blocks infrastructure code** that writes bucket, access point or repository policies, ACLs or RAM shares, and copies to your other accounts: a deny always wins.
- **A mitigation, not a perimeter.** Not covered: SQS and SNS policies (set as attributes), KMS grants and key policies, other services' resource policies, backup copies, log subscriptions, a public endpoint the agent deploys, and uploads signed with someone else's keys (presigned URLs), which only the [network allowlist](egress.md) can stop. For an organization, SCPs and resource control policies go further.

## Escalation guard

Denies against privilege escalation, added to the inline policy. A deny always wins: nothing it denies can be granted back.

| Level | Also denies | Use it when |
|---|---|---|
| `off` (default) | Role assumption only | The session policy is already narrow |
| `low` | Users, keys, certificates and identity providers that outlive the session; `cloudtrail:StopLogging`, `DeleteTrail` | Building and deploying (`iam:PassRole` and IAM policy edits stay) |
| `medium` | `iam:PassRole`, creating roles, changing IAM policies, trust policies, boundaries, Identity Center assignments | No IAM changes (blocks code that creates or passes roles) |
| `high` | Running code as an existing role: Lambda, Glue, SSM and ECS exec, EC2 Instance Connect, CodeBuild, CloudFormation, EC2 user data and launch templates, SageMaker presigned URLs | Reviewing or operating, not building |

Set it with `escalation_guard:`, `-g`, or *Launch options › AWS* in the Web UI.

**Automatic `medium`**: when a profile's session policy *and* role both allow IAM escalation (typically `AdministratorAccess`); the terminal asks first (Enter: yes), the Web UI shows a yellow triangle. `PowerUserAccess` and `ReadOnlyAccess` never trigger it. Such a session can never change its own role ([why](design/overview.md#why-a-dedicated-role)).

## Security

- **Broad policies are the risk**: `PowerUserAccess` changes most resources, `AdministratorAccess` also IAM. Start narrow and let the agent [ask for more](permission-requests.md), or raise the guard.
- **Left to your organization**: turning off Config, GuardDuty or Security Hub. Deny it with SCPs.

## Reference

### How permissions are decided

| Layer | Set by | Example |
|---|---|---|
| Role policy (the ceiling) | [`cactus setup`](aws-setup.md), once per account | `PowerUserAccess` |
| Session policies | You: up to 10 managed, one inline | `ReadOnlyAccess` (default) |
| Grants | [Requests](permission-requests.md) you approve, in the inline policy | `s3:PutObject` on a prefix |
| Denies | The role and Cactus: role assumption, changes to the own role, the guards | `sts:AssumeRole*` |

**Role assumption is always denied.** When the role does not deny it itself ([how Cactus checks](design/overview.md#why-a-dedicated-role)), the session policy does; the start's table says which: `(deny sts:AssumeRole* only)` or `(none: the role denies sts:AssumeRole*)`.

### Size limits

The inline policy holds 2,048 characters; the whole session token (all policies, compressed) has a limit Cactus shows as a percentage, warning above 80%. Guard levels reserve at most 256, 576 and 1,024 characters, the exfiltration guard 768, so grants always fit (with `high` and the exfiltration guard, about 390 characters are left). Short of space, prefer managed policies.

## How it works

STS enforces the session policy on every call. Design: [AWS access](design/overview.md#aws-access).
