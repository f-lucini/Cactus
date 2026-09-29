# Session policies

A session policy decides what a session may do in each AWS account. You choose it per session and per profile; the Cactus role in each account sets the ceiling it can never exceed.

**Topics**

- [How permissions are decided](#how-permissions-are-decided)
- [Choosing a session policy](#choosing-a-session-policy)
- [Inline policies](#inline-policies)
- [Escalation guard](#escalation-guard)
- [Size limits](#size-limits)
- [How it works](#how-it-works)

## How permissions are decided

**the role's policy (the ceiling)** ∩ **the session policies** − **explicit denies**

| Layer | Set by | Example |
|---|---|---|
| Role policy | [`cactus setup`](aws-setup.md), once per account | `PowerUserAccess` |
| Session policies | You, per session and profile: up to 10 managed policies plus one inline document | `ReadOnlyAccess` (the default) |
| Denies | Cactus: role assumption, always; the escalation guard, when on | `sts:AssumeRole*` |

A [permission request](permission-requests.md) you grant is added to the inline session policy, within the same ceiling and denies.

## Choosing a session policy

**For one session**, on the command line or in the Web UI's session form:

```bash
cactus ~/proj -p default=poweruser                          # a short form, a name or an ARN
cactus ~/proj -p dev=readonly -p dev=AWSLambda_FullAccess    # two policies for one profile
```

**By default**, in the configuration: rules matched on the profile name (first match wins), and a default for the rest. `-p PROFILE=POLICY` is checked before the rules; with `default: null`, a profile no rule matches stops the session.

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

**Policy names.** An **ARN** is used as is. A **name** is looked up as an AWS managed policy (paths included, `job-function/ViewOnlyAccess`), then as a customer managed policy in that account. A **short form** is matched against policy names ignoring case and punctuation, with `Access` added when needed: `readonly` is `ReadOnlyAccess`, `poweruser` is `PowerUserAccess`, `viewonly` is `job-function/ViewOnlyAccess`; one that fits several policies is an error that names them. Lookups use `iam:GetPolicy` and `iam:ListPolicies` on your own profile; ARNs need no IAM call.

## Inline policies

An inline policy is a JSON policy document ([example](../examples/policies/dev-extra.json)), from a rule's `inline:` or from `--policy-file [PROFILE=]PATH`, which replaces the rule's document for the matching profiles. Cactus checks it locally before any AWS call and appends its own denies. A rule with no `Allow` anywhere is an error: the session could do nothing.

## Escalation guard

The escalation guard adds graded denies against privilege escalation to the session's inline policy. An explicit deny always wins, so nothing it denies can be granted back during the session.

| Level | Denies, in addition to the lower levels | Use it when |
|---|---|---|
| `off` (default) | Role assumption only | The session policy is narrow already |
| `low` | Identities and credentials that outlive the session (IAM users, access keys, login profiles, service credentials, uploaded keys and certificates, SAML/OIDC providers); `cloudtrail:StopLogging` and `DeleteTrail` | Building and deploying: `iam:PassRole` and IAM policy edits stay available |
| `medium` | `iam:PassRole`; creating roles; changing identity and permission policies, trust policies and boundaries; IAM Identity Center assignments | The session must not change IAM. Blocks infrastructure code that creates or passes roles |
| `high` | Running code as an existing role (Lambda code and configuration, Glue, SSM and ECS exec, EC2 Instance Connect, CodeBuild, CloudFormation stacks, EC2 user data and launch templates, SageMaker presigned URLs) | Reviewing or operating, not building |

Set the default with `escalation_guard:`, and override it per session with `--escalation-guard` or the slider under *Advanced* in the Web UI.

**Automatic `medium`.** When both a profile's session policy *and* its role allow IAM escalation (`iam:PassRole`, `iam:CreateRole`, attaching or putting role policies, new policy versions, trust policy changes), typically `AdministratorAccess` on both, the terminal asks at start whether to raise that profile to `medium` (Enter means yes); the Web UI raises it and marks the session with a yellow triangle. `PowerUserAccess` and `ReadOnlyAccess` never trigger it.

The guard covers privilege escalation only; turning off Config, GuardDuty or Security Hub is left to your organization's SCPs.

## Size limits

AWS STS limits the inline session policy to 2,048 characters, and the whole session token (managed and inline policies together, compressed) to a packed size Cactus reports as a percentage; Cactus warns above 80% of either. Each escalation guard level has a fixed budget (at most 256, 576 and 1,024 characters), so your inline policy and the permissions you grant always have room. When space runs out, prefer a managed policy ARN to a long inline document.

## How it works

Why it is built this way: [AWS access](design/overview.md#aws-access), in [Architecture and design](design/overview.md).
