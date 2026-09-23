# Setting up AWS

Cactus needs one IAM role in every account the agent works in, and, optionally, an Athena table over your organization's CloudTrail for the activity reports. `cactus setup` deploys both from one YAML **setup file**, and writes the matching client settings.

**Topics**

- [Deploying with cactus setup](#deploying-with-cactus-setup)
- [Examples](#examples)
- [Permissions](#permissions)
- [Setup file reference](#setup-file-reference)
- [The Athena table](#the-athena-table)
- [The role template](#the-role-template)
- [Deploying by hand, and removing](#deploying-by-hand-and-removing)
- [Design notes](#design-notes)

## Deploying with cactus setup

```bash
cactus setup examples/setup/environments.yaml --dry-run           # the plan and the client settings; deploys nothing
cactus setup examples/setup/environments.yaml                     # asks before deploying (--yes skips the question)
cactus setup my-setup.yaml --profile org-management               # --profile overrides the file's `profile`
```

A setup file has one of two targets:

| `target` | Run with | Deploys |
|---|---|---|
| `organization` | The management account's profile, or a delegated CloudFormation administrator (`call_as: DELEGATED_ADMIN`) | One service-managed StackSet per role, with instances in the OUs listed for it. Accounts that join those OUs later get the role automatically |
| `account` | The profile of the account itself | One CloudFormation stack per role in that account |

Setup is idempotent: edit the file and run it again to change a ceiling or a permission set, or to add an OU. OUs you remove from the file are reported and left alone. StackSets never deploy to the management account itself; if an agent must work there, deploy that role with `target: account`.

When the file names `client.org`, the matching client settings (which role and which default session policy each profile gets, and the Athena table) are written to `~/.cactus/orgs/<org>.yaml`. Select that organization in the Web UI's **Settings**, or pass `--org <org>` to `cactus start` and `cactus report`.

## Examples

**One developer, one account** — [examples/setup/developer.yaml](../examples/setup/developer.yaml): one `CactusAgentRole` with `PowerUserAccess` as its ceiling, assumable from your own permission set. Sessions start read-only unless you pass `-p default=poweruser`.

**By environment** — [examples/setup/environments.yaml](../examples/setup/environments.yaml): everyone uses the `Developers` permission set; the OU decides the ceiling.

| OU | Role | Ceiling | Default session policy |
|---|---|---|---|
| dev | `CactusDevPowerUser` | `PowerUserAccess` | `PowerUserAccess` |
| preprod | `CactusPreprodReadOnly` | `ReadOnlyAccess` | `ReadOnlyAccess` |
| prod | `CactusProdViewOnly` | `job-function/ViewOnlyAccess`, source identity required | `job-function/ViewOnlyAccess` |

![One role per environment OU, deployed with StackSets from the management account](images/cactus-environments.png)

```yaml
target: organization
profile: org-management
region: eu-west-1
roles:
  - name: CactusDevPowerUser
    policy: PowerUserAccess
    permission_set: Developers
    ous: [ou-abcd-dev00000]
    profiles: ["dev-*"]
    session_policy: PowerUserAccess
  # ... CactusPreprodReadOnly, CactusProdViewOnly
athena:
  profile: org-logging
  cloudtrail_bucket: my-org-cloudtrail-logs
  organization_id: o-abcdefghij
client:
  org: acme
```

**By team** — [examples/setup/teams.yaml](../examples/setup/teams.yaml): one role per team, only in the accounts where the team works (`accounts` narrows an OU to some of its accounts), and only for that team's permission set.

| Team (permission set) | Role | Ceiling | Where |
|---|---|---|---|
| NetworkTeam | `CactusNetworkAdmin` | `job-function/NetworkAdministrator` | the Network account |
| PlatformTeam | `CactusPlatformEngineer` | `PowerUserAccess` | the Shared Services account |
| SecurityTeam | `CactusSecurityAuditor` | `SecurityAudit`, source identity required | the Security account |

![One role per team, in the foundation accounts where each team works](images/cactus-teams.png)

*The diagrams are pages of [images/cactus-architecture.drawio](images/cactus-architecture.drawio).*

## Permissions

Four identities are involved; none needs more than listed here.

**Who runs `cactus setup` with `target: organization`** (management account or delegated administrator):

- Trusted access for StackSets, once per organization: `aws cloudformation activate-organizations-access --profile <management>`. Setup checks it and tells you if it is off. With a delegated administrator, also register it once: `aws organizations register-delegated-administrator --service-principal member.org.stacksets.cloudformation.amazonaws.com --account-id <id>`.
- The policy in [examples/identity-center/cactus-stacksets-deployer-policy.json](../examples/identity-center/cactus-stacksets-deployer-policy.json): StackSet actions on `stackset/cactus-*` and a few Organizations reads. No IAM permission is needed: the StackSets service creates the roles in the member accounts.

**Who runs `cactus setup` with `target: account`, or deploys the Athena stack**: what the templates create — an IAM role and managed policies (in practice an administrator of that account), and for Athena also S3, Glue and Athena in the log archive account.

**The people who run sessions** — the IAM Identity Center permission set named in each role's `permission_set`:

- It must be assigned to those users (or their group) in every target account: the role trusts only that permission set, from the same account.
- Add the inline policy [examples/identity-center/cactus-user-policy.json](../examples/identity-center/cactus-user-policy.json) to it:

  | Actions | Used for |
  |---|---|
  | `sts:AssumeRole`, `sts:SetSourceIdentity` on `role/Cactus*` | Starting a session, stamped with your user name |
  | `iam:GetRolePolicy`, `iam:PutRolePolicy`, `iam:DeleteRolePolicy` on `role/Cactus*` | Revoking credentials already issued, when you take a permission back or revoke a session. Without them, revocation still applies to new credentials but the old ones stay valid until they expire |
  | `iam:SimulatePrincipalPolicy` on `role/Cactus*`, `iam:GetPolicy`, `iam:GetPolicyVersion` | Detecting sessions that could escalate their own privileges, to raise their escalation guard |
  | `iam:GetPolicy`, `iam:ListPolicies`, `access-analyzer:ValidatePolicy` | Resolving policy names and short forms (`readonly`); checking permission requests |
  | `cloudtrail:LookupEvents` | Activity reports and live monitoring without Athena |

  The policy matches roles named `Cactus*`: keep that prefix, or edit the resources.
- In `~/.aws/config`, one SSO profile per account, named so the globs of the setup file match (`dev-shop`, `prod-shop` for `dev-*`, `prod-*`).

**Reports on the log archive account** (only with `athena:`): the permission set of `logging_account.profile` needs the customer managed policy the Athena stack creates, `<stack name>-reader` (default `cactus-athena-audit-reader`), referenced in a permission set assigned only on that account.

## Setup file reference

| Key | Required | Meaning |
|---|---|---|
| `target` | yes | `organization` or `account` |
| `profile` | yes (or `--profile`) | The host profile that deploys |
| `region` | yes | Where the stacks, or the StackSet instances, live (IAM is global: one region only) |
| `call_as` | no | `SELF` (default) or `DELEGATED_ADMIN` |
| `stack_prefix` | no | Stack and StackSet names are `<prefix>-<role name>` (default `cactus`) |
| `roles[].name` | yes | The IAM role name; start it with `Cactus` |
| `roles[].policy` | yes | The ceiling: an AWS managed policy name (`PowerUserAccess`, `job-function/ViewOnlyAccess`) or a policy ARN |
| `roles[].permission_set` | yes | The IAM Identity Center permission set allowed to assume the role |
| `roles[].ous` | organization | OU ids (`ou-…`) or the root (`r-…`) |
| `roles[].accounts` | no | Only these accounts of the OUs (12-digit ids, quoted) |
| `roles[].require_source_identity` | no | `true` refuses sessions that do not record who started them (default `false`) |
| `roles[].bind_source_identity` | no | `false` only if the callers are not IAM Identity Center sessions (default `true`) |
| `roles[].profiles` | no | Client side: host profile globs that reach these accounts |
| `roles[].session_policy` | no | Client side: the default session policy for those profiles |
| `roles[].stack_name` | no | Needed only when the same role name appears twice |
| `athena` | no | `profile` (log archive account), `cloudtrail_bucket`, `organization_id`; optional `region`, `cloudtrail_prefix`, `kms_key_arn`, `database`, `table`, `workgroup`, `stack_name` |
| `client.org` | no | Write the client settings to `~/.cactus/orgs/<org>.yaml` (never overwritten once it exists) |

## The Athena table

With an `athena:` section, setup also deploys [iam/cactus-athena-audit.yaml](../iam/cactus-athena-audit.yaml) in the log archive account: a Glue database, a CloudTrail table with partition projection over the organization trail, an Athena workgroup, a results bucket whose objects expire after a week, and the `-reader` managed policy. The trail and its bucket must already exist. The same names are written to the client settings. See [Reports and monitoring](reports.md#events-from-athena) for what the report does with it.

## The role template

Every role is [iam/cactus-agent-role.yaml](../iam/cactus-agent-role.yaml); setup fills its parameters from the file.

| Parameter | Default | Meaning |
|---|---|---|
| `RoleName` | `CactusAgentRole` | Must match `role_name` in the client config, or an entry of `roles` |
| `PermissionSetName` | `AdministratorAccess` | Only this permission set may assume the role |
| `RolePolicyArn` | `PowerUserAccess` | The role's managed policy and its permissions boundary: the ceiling of every session |
| `BindSourceIdentityToCaller` | `true` | Refuse a source identity that is not the caller's own user name |
| `RequireSourceIdentity` | `false` | Refuse sessions that do not declare one |

## Deploying by hand, and removing

Without `cactus setup`, the role is one stack per account:

```bash
aws cloudformation deploy \
  --template-file iam/cactus-agent-role.yaml \
  --stack-name cactus-agent \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides PermissionSetName=<PermissionSet>
```

To delete a role stack or StackSet, first delete the role's `CactusRevokedSessions` inline policy if it has one: it appears after a revocation, and CloudFormation cannot delete a role that has a policy it does not manage. Cactus removes it on its own at the first session start after its entries have expired.

## Design notes

- **The ceiling is also the boundary.** The role's managed policy is attached and set as its permissions boundary, and the role's denies are managed policies. So the `iam:PutRolePolicy` your permission set uses for revocation can only take access away.
- **No hopping.** The role always denies `sts:AssumeRole*`: a session cannot leave its session policy behind by assuming another role.
- **Who ran a session.** Each session records the caller's user name as its STS source identity, which the session cannot change and which CloudTrail stamps on every event. By default the trust policy accepts only the caller's own name, so nobody can start a session in a colleague's name. The template grants `sts:SetSourceIdentity` in a statement of its own: a trust-policy condition on the session name would silently disable it.
