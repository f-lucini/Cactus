# Session policies

A session policy decides what a session may do in each AWS account. You choose it per session and per profile; the Cactus role in each account sets the ceiling it can never exceed.

**Topics**

- [How permissions are decided](#how-permissions-are-decided)
- [Choosing a session policy](#choosing-a-session-policy)
- [Inline policies](#inline-policies)
- [Escalation guard](#escalation-guard)
- [Size limits](#size-limits)
- [Design notes](#design-notes)

## How permissions are decided

A session's effective permissions in an account are:

**the role's policy (the ceiling)** ∩ **the session policies** − **explicit denies**

| Layer | Set by | Example |
|---|---|---|
| Role policy | `cactus setup`, once per account | `PowerUserAccess` |
| Session policies | You, per session and profile: up to 10 managed policies plus one inline document | `ReadOnlyAccess` (the default) |
| Denies | Cactus: role assumption, always; the escalation guard, when on | `sts:AssumeRole*` |

A permission granted through a [permission request](permission-requests.md) is added to the inline session policy, so it is bounded by the same ceiling and denies.

## Choosing a session policy

**For one session**, on the command line or in the Web UI's session form:

```bash
cactus ~/proj -p default=poweruser                      # a short form
cactus ~/proj -p default=AWSLambda_FullAccess            # a policy name
cactus ~/proj -p default=arn:aws:iam::111122223333:policy/TeamAccess
cactus ~/proj -p dev=readonly -p dev=AWSLambda_FullAccess   # two policies for one profile
```

**By default**, in the configuration file: rules matched on the profile name, first match wins, and a default for the rest.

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

`-p PROFILE=POLICY` is checked before the rules. With `default: null`, a profile that matches no rule stops the session instead of getting a default.

**Policy names.** A managed policy can be given as:

- an **ARN**, used as is;
- a **name**, looked up as an AWS managed policy (paths such as `job-function/ViewOnlyAccess` included), then as a customer managed policy in that account;
- a **short form**: compared with the existing policy names ignoring case and punctuation, with `Access` added when needed — `readonly` is `ReadOnlyAccess`, `poweruser` is `PowerUserAccess`, `viewonly` is `job-function/ViewOnlyAccess`. A short form that fits several policies is an error that names them.

Name lookups use `iam:GetPolicy` and `iam:ListPolicies` with your own profile; with ARNs only, no IAM call is made.

## Inline policies

An inline policy is a JSON policy document, from the configuration (`inline:` in a rule) or the command line (`--policy-file [PROFILE=]PATH`, which replaces the file's inline document for the matching profiles). Cactus checks it locally before any AWS call and appends its own denies. See [examples/policies/dev-extra.json](../examples/policies/dev-extra.json).

A rule with no `Allow` anywhere is an error: the session could do nothing.

## Escalation guard

The escalation guard adds graded denies against privilege escalation to the session's inline policy. An explicit deny always wins, so nothing it denies can be granted back during the session.

| Level | Denies, in addition to the level below | Use it when |
|---|---|---|
| `off` (default) | Role assumption only | The session policy is narrow already |
| `low` | Identities and credentials that outlive the session (IAM users, access keys, login profiles, service credentials, uploaded keys and certificates, SAML/OIDC providers); `cloudtrail:StopLogging` and `DeleteTrail` | Building and deploying: `iam:PassRole` and IAM policy edits stay available |
| `medium` | `iam:PassRole`; creating roles; changing identity and permission policies, trust policies and boundaries; IAM Identity Center assignments | The session must not change IAM. Blocks infrastructure code that creates or passes roles |
| `high` | Running code as an existing role (Lambda code and configuration, Glue, SSM and ECS exec, EC2 Instance Connect, CodeBuild, CloudFormation stacks, EC2 user data and launch templates, SageMaker presigned URLs) | Reviewing or operating, not building |

Set the default with `escalation_guard:` in the configuration, and override it per session with `--escalation-guard` or the slider under *Advanced* in the Web UI.

**Automatic `medium`.** At start, Cactus checks whether a profile's session policy *and* its role both allow IAM escalation (`iam:PassRole`, `iam:CreateRole`, attaching or putting role policies, new policy versions, trust policy changes) — typically an `AdministratorAccess` session on an `AdministratorAccess` role. The terminal then asks whether to raise that profile to `medium` (Enter means yes); the Web UI raises it and marks the session with a yellow triangle. `PowerUserAccess` and `ReadOnlyAccess` never trigger it.

The guard focuses on privilege escalation. Turning off Config, GuardDuty or Security Hub is left to your organization's SCPs.

## Size limits

AWS STS limits the inline session policy to 2,048 characters, and the whole session token (managed and inline policies together, compressed) to a packed size Cactus reports as a percentage. Cactus warns above 80% of either. Each escalation guard level has a fixed budget (at most 256, 576 and 1,024 characters) so your inline policy and the permissions you grant always have room. When space runs out, prefer a managed policy ARN to a long inline document.

## Design notes

- **Fail-closed.** A profile without a policy it can resolve gets no credentials, and the table you confirm at start shows, per profile, the account, the role and the policies before anything is assumed.
- **The role denies only role assumption.** Every other deny is per session, so a session that legitimately needs `iam:PassRole` can have it.
- **Checks use your credentials.** Policy lookups and the escalation check run on the host with your own profile, never with the session's credentials.
