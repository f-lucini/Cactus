# Session policies

A session policy decides what a session may do in each AWS account. You choose it per session and profile; the Cactus role in each account is the ceiling.

**In short:** sessions get `ReadOnlyAccess` by default. Pass `-p PROFILE=POLICY` for one session, or add `policies:` rules to your configuration.

## Choosing a session policy

**For one session**, use `-p` ([syntax](cli.md#options)) or the Web UI's start form:

```bash
cactus ~/proj -p default=poweruser                          # a short form, a name or an ARN
cactus ~/proj -p dev=readonly -p dev=AWSLambda_FullAccess    # two policies for one profile
```

**By default**, the configuration decides: `-p` first, then the first rule matching the profile name, then `default`. With `default: null`, a profile no rule matches stops the session.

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

**Policy names:**

- **ARN**: used as is.
- **Name**: an AWS managed policy, paths included, else a customer managed policy in that account.
- **Short form**: `readonly`, `poweruser`, `viewonly`, `admin`, `securityaudit`. Case and punctuation are ignored and `Access` is added. If several policies fit, Cactus names them and stops.

Looking up a name needs `iam:GetPolicy` and `iam:ListPolicies` on your own profile.

## Inline policies

An inline JSON policy ([example](../examples/policies/dev-extra.json)) comes from a rule's `inline:`, or from `--policy-file [PROFILE=]PATH`, which replaces the rule's document. Cactus checks it locally and adds its own denies. A rule with no `Allow` is an error.

## Keeping data in your accounts

The agent could copy your data to someone else's bucket, queue or topic: `aws s3 cp s3://yours/data s3://theirs/data` copies inside AWS, unseen by the [network allowlist](egress.md). A data perimeter denies writes to other accounts' resources:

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

Use [the file](../examples/policies/data-perimeter.json) as a rule's `inline:` policy, next to its managed policies. A rule has one inline file, so merge the statement into an existing one.

- **One file serves every account**: `${aws:PrincipalAccount}` is the session's account.
- **Your other accounts are denied too.** To allow your organization, compare `"aws:ResourceOrgID": "${aws:PrincipalOrgID}"` instead.
- **Add only actions whose service sets `aws:ResourceAccount`** ([Service Authorization Reference](https://docs.aws.amazon.com/service-authorization/latest/reference/reference.html)). Otherwise the action is denied on your own resources too.
- **Size**: about 400 of the 2,048 inline characters.
- **Not covered**: requests signed with other keys or presigned URLs (need a TLS-inspecting network); exposing your own resources, such as a public bucket policy or a shared snapshot (need a narrower policy or SCPs).

## Escalation guard

The guard adds denies against privilege escalation (using access to gain more) to the inline policy. A deny always wins, so nothing it denies can be granted back.

| Level | Also denies | Use it when |
|---|---|---|
| `off` (default) | Role assumption only | The session policy is already narrow |
| `low` | Users, keys, certificates and identity providers that outlive the session; `cloudtrail:StopLogging`, `DeleteTrail` | Building and deploying (`iam:PassRole` and IAM policy edits stay) |
| `medium` | `iam:PassRole`, creating roles, changing IAM policies, trust policies, boundaries, Identity Center assignments | No IAM changes (blocks code that creates or passes roles) |
| `high` | Running code as an existing role: Lambda, Glue, SSM and ECS exec, EC2 Instance Connect, CodeBuild, CloudFormation, EC2 user data and launch templates, SageMaker presigned URLs | Reviewing or operating, not building |

Set it with `escalation_guard:`, `-g`, or the slider under *Launch options › AWS* in the Web UI.

**Automatic `medium`.** When a profile's session policy *and* role both allow IAM escalation (typically `AdministratorAccess`), Cactus raises it to `medium`. The terminal asks first (Enter means yes); the Web UI shows a yellow triangle. `PowerUserAccess` and `ReadOnlyAccess` never trigger it. Whatever the level, such a session cannot change its own role ([why](design/overview.md#why-a-dedicated-role)).

## Security

- **Broad policies are the risk**: `PowerUserAccess` changes most resources, `AdministratorAccess` also IAM. Start narrow and let the agent [ask for more](permission-requests.md), or raise the guard.
- **Left to your organization**: turning off Config, GuardDuty or Security Hub. Deny it with SCPs.

## Reference

### How permissions are decided

| Layer | Set by | Example |
|---|---|---|
| Role policy (the ceiling) | [`cactus setup`](aws-setup.md), once per account | `PowerUserAccess` |
| Session policies | You: up to 10 managed policies, one inline document | `ReadOnlyAccess` (the default) |
| Grants | [Permission requests](permission-requests.md) you approve, added to the inline policy | `s3:PutObject` on a prefix |
| Denies | The role, and Cactus: role assumption, changes to the session's own role, the escalation guard | `sts:AssumeRole*` |

**Role assumption is always denied**, so a session cannot leave its policies behind. When the role does not deny it itself ([how Cactus checks](design/overview.md#why-a-dedicated-role)), the session policy carries the deny. The table before the start shows which: `(deny sts:AssumeRole* only)` or `(none: the role denies sts:AssumeRole*)`.

### Size limits

AWS limits the inline policy to 2,048 characters, and the whole session token (all policies, compressed) to a size Cactus shows as a percentage. Cactus warns above 80% of either. Guard levels have a fixed budget (at most 256, 576 and 1,024 characters), so grants always fit. If space runs out, prefer managed policies.

## How it works

STS enforces the session policy on every call. Design: [AWS access](design/overview.md#aws-access).
