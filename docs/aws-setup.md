# Setting up AWS

Cactus needs one IAM role in every account the agent works in ([why](../README.md#how)), and optionally an Athena table over your organization's CloudTrail for the reports. `cactus setup` deploys both, from flags or a YAML **setup file**, and writes the client settings. You can also deploy the templates [from the AWS console, or by hand](#deploying-from-the-aws-console-or-by-hand).

**Topics**

- [Deploying with flags](#deploying-with-flags)
- [Deploying from a setup file](#deploying-from-a-setup-file)
- [Examples](#examples)
- [Permissions](#permissions)
- [Setup file reference](#setup-file-reference)
- [The Athena table](#the-athena-table)
- [Deploying from the AWS console, or by hand](#deploying-from-the-aws-console-or-by-hand)
- [How it works](#how-it-works)

## Deploying with flags

```bash
# One account: a stack in the profile's account.
cactus setup -p my-sandbox=poweruser

# An organization, from the management account: a StackSet per policy.
cactus setup -m org-management -o ou-abcd-dev00000=poweruser -o ou-abcd-prod0000=readonly

# ... and the Athena table, in the log archive account.
cactus setup -m org-management -o r-abcd=readonly \
  -a org-logging=my-org-cloudtrail-logs --org acme
```

A **StackSet** deploys one CloudFormation stack to many accounts. An **organizational unit** (OU) is a group of accounts in AWS Organizations.

| Flag | Meaning |
|---|---|
| `-p PROFILE=POLICY` | One stack in the profile's account, with that policy on the role |
| `-m PROFILE` | Deploy StackSets from the management account or a delegated CloudFormation administrator |
| `-o OU=POLICY` | An OU (`ou-…`, or `r-…` for all) and the role's policy there. Repeatable |
| `-a [PROFILE=]BUCKET` | Also the Athena table, in the log archive account, over the organization trail's bucket |
| `--permission-set NAME` | Who may assume the role (default: the deploying profile's) |
| `-r NAME` | The role's name, with one policy (default `CactusAgentRole`) |
| `--region REGION` | Region of the stacks (default: the profile's, or setup asks) |
| `--org NAME` | Write the client settings to `~/.cactus/orgs/NAME.yaml` |
| `--dry-run`, `--yes` | Show the plan only; deploy without asking |

**You always name the policy**: a short form (`readonly`, `poweruser`, `viewonly`, `admin`, `securityaudit`), an AWS managed policy name (`AWSLambda_FullAccess`, `job-function/NetworkAdministrator`) or an ARN. It becomes the role's policy and permissions boundary: the ceiling of every session in that account. Sessions pick their own policy inside it ([Session policies](session-policies.md)).

Setup reads the rest from the deploying profile and prints it above the plan: its region, with `-m` the organization, and its **permission set** (what IAM Identity Center gives you in an account), the only one the role trusts. Nothing is deployed until you answer `y`.

**Role names.** With one policy, the role is `CactusAgentRole` and the client needs no setting. With several, each role is named after its policy (`CactusPowerUserAccess`, `CactusReadOnlyAccess`). OUs with the same policy share one role and one StackSet.

Only a setup file sets team roles, single accounts of an OU, source identity, names, and `profiles:`.

## Deploying from a setup file

```bash
cactus setup examples/setup/environments.yaml --dry-run    # the plan and the client settings; deploys nothing
cactus setup examples/setup/environments.yaml              # asks before deploying (--yes skips the question)
cactus setup my-setup.yaml --profile org-management        # --profile overrides the file's `profile`
```

| `target` | Run with | Deploys |
|---|---|---|
| `organization` | The management account, or a delegated CloudFormation administrator (`call_as: DELEGATED_ADMIN`) | One service-managed StackSet per role, on its OUs. Accounts that join them later get the role |
| `account` | The account itself | One stack per role |

To change a role or add an OU, edit the file and run setup again. OUs removed from the file are reported and left alone. StackSets never deploy to the management account: for an agent there, use `target: account`.

**Client settings.** With `--org <name>` (or `client.org`), setup writes `~/.cactus/orgs/<name>.yaml`: the Athena table and `role_name`. With several roles, it writes a `roles:` mapping from their `profiles:`, or lists the roles in a comment for you to map. It holds no session policies. Use the name you chose (`acme`) with `--org` or in the Web UI's **Settings** ([Settings per organization](cli.md#settings-per-organization)).

## Examples

- [examples/setup/developer.yaml](../examples/setup/developer.yaml): one account, one `CactusAgentRole` with a `PowerUserAccess` ceiling.
- [examples/setup/teams.yaml](../examples/setup/teams.yaml): one role per team, for that team's permission set, only in the accounts where it works (`accounts`).
- [examples/setup/environments.yaml](../examples/setup/environments.yaml): everyone uses the `Developers` permission set, and the OU decides the ceiling:

| OU | Role | Ceiling | Profiles (client side) |
|---|---|---|---|
| dev | `CactusDevPowerUser` | `PowerUserAccess` | `dev-*` |
| preprod | `CactusPreprodReadOnly` | `ReadOnlyAccess` | `preprod-*` |
| prod | `CactusProdViewOnly` | `job-function/ViewOnlyAccess`, source identity required | `prod-*` |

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
    profiles: ["dev-*"]          # optional: written to the org file as roles: {"dev-*": CactusDevPowerUser}
  # ... CactusPreprodReadOnly, CactusProdViewOnly
athena:
  profile: org-logging
  cloudtrail_bucket: my-org-cloudtrail-logs
  organization_id: o-abcdefghij
client:
  org: acme
```

![One role per team, in the foundation accounts where each team works](images/cactus-teams.png)

*The diagrams are pages of [images/cactus-architecture.drawio](images/cactus-architecture.drawio).*

## Permissions

**Who deploys with `target: organization`**:

- Turn on trusted access for StackSets, once per organization: `aws cloudformation activate-organizations-access --profile <management>`. Setup tells you if it is off.
- Register a delegated administrator once: `aws organizations register-delegated-administrator --service-principal member.org.stacksets.cloudformation.amazonaws.com --account-id <id>`.
- Give the deployer [examples/identity-center/cactus-stacksets-deployer-policy.json](../examples/identity-center/cactus-stacksets-deployer-policy.json): StackSet actions on `stackset/cactus-*` and a few Organizations reads. No IAM permission is needed: the StackSets service creates the roles.

**Who deploys with `target: account`, or the Athena stack**: an administrator, who can create an IAM role and managed policies, and for Athena also S3, Glue and Athena resources.

**The people who run sessions**: a role trusts only its `permission_set`, from the same account. Assign it to them (or their group) in every target account, with the inline policy [examples/identity-center/cactus-user-policy.json](../examples/identity-center/cactus-user-policy.json):

| Actions | Used for |
|---|---|
| `sts:AssumeRole`, `sts:SetSourceIdentity` on `role/Cactus*` | Starting a session under your user name |
| `iam:GetRolePolicy`, `iam:PutRolePolicy`, `iam:DeleteRolePolicy` on `role/Cactus*` | [Revoking credentials](permission-requests.md#taking-permissions-back); without them, issued credentials stay valid until they expire |
| `iam:SimulatePrincipalPolicy` on `role/Cactus*`, `iam:GetPolicy`, `iam:GetPolicyVersion` | The [escalation guard](session-policies.md#escalation-guard) |
| `iam:GetPolicy`, `iam:ListPolicies`, `access-analyzer:ValidatePolicy` | Resolving policy names; checking permission requests |
| `cloudtrail:LookupEvents` | Reports and live monitoring without Athena |
| `pricing:GetProducts` | Optional: resource prices from the AWS Price List for an [AWS budget](budget.md#how-the-aws-spend-is-estimated); without it, EC2 instances are priced from the public pricing data and the rest is estimated by the model |

The policy matches roles named `Cactus*`: keep that prefix, or edit it. In `~/.aws/config`, have one SSO profile per account, named so one glob covers each role's accounts (`dev-shop`, `dev-crm` for `dev-*`), and map the globs in the configuration's `roles:`.

**Reports from the log archive account** (only with `athena:`): the permission set of `logging_account.profile`, assigned only on that account, needs the policy the Athena stack creates: `<stack name>-reader` (default `cactus-athena-audit-reader`).

## Setup file reference

The last column gives the matching parameter of the role template, [iam/cactus-agent-role.yaml](../iam/cactus-agent-role.yaml), and its default.

| Key | Required | Meaning | Template parameter |
|---|---|---|---|
| `target` | yes | `organization` or `account` | |
| `profile` | yes (or `--profile`) | The host profile that deploys | |
| `region` | yes | One region: IAM is global | |
| `call_as` | no | `SELF` (default) or `DELEGATED_ADMIN` | |
| `stack_prefix` | no | Names are `<prefix>-<role name>` (default `cactus`) | |
| `roles[].name` | yes | Start it with `Cactus`. The client's `role_name` or `roles` must match it | `RoleName` (`CactusAgentRole`) |
| `roles[].policy` | yes | The ceiling: a managed policy name (`PowerUserAccess`, `job-function/ViewOnlyAccess`) or an ARN | `RolePolicyArn` (`PowerUserAccess`) |
| `roles[].permission_set` | yes | The only permission set that may assume the role | `PermissionSetName` (`AdministratorAccess`) |
| `roles[].ous` | organization | OU ids (`ou-…`) or the root (`r-…`) | |
| `roles[].accounts` | no | Only these accounts of the OUs (12-digit ids, quoted) | |
| `roles[].require_source_identity` | no | `true` refuses sessions that do not record who started them (default `false`) | `RequireSourceIdentity` |
| `roles[].bind_source_identity` | no | Refuse a source identity other than the caller's user name. `false` only for callers that are not Identity Center sessions (default `true`) | `BindSourceIdentityToCaller` |
| `roles[].profiles` | no | Client side: host profiles or globs (`["dev-*"]`), written as `roles:` | |
| `roles[].stack_name` | no | Only when a role name appears twice | |
| `athena` | no | `profile` (log archive account), `cloudtrail_bucket`, `organization_id`; optional `region`, `cloudtrail_prefix`, `kms_key_arn`, `database`, `table`, `workgroup`, `stack_name` | |
| `client.org` | no | Like `--org`. An existing file is never overwritten | |

## The Athena table

With `athena:` (or `-a`), setup also deploys [iam/cactus-athena-audit.yaml](../iam/cactus-athena-audit.yaml) in the log archive account: a Glue database, a CloudTrail table over the organization trail, an Athena workgroup, a results bucket whose objects expire after a week, and the `-reader` policy. The trail and its bucket must already exist ([Reports and monitoring](reports.md#events-from-athena)).

## Deploying from the AWS console, or by hand

`cactus setup` deploys two plain CloudFormation templates, which you can also deploy yourself.

**The StackSet, from the console.** In the management account, open CloudFormation > StackSets > Create StackSet:

1. **Prerequisite**: upload [iam/cactus-agent-role.yaml](../iam/cactus-agent-role.yaml).
2. **Permissions**: service-managed. Acknowledge `CAPABILITY_NAMED_IAM`.
3. **Parameters**: see the last column of the [Setup file reference](#setup-file-reference).
4. **Deployment targets**: the OUs, with automatic deployment on.
5. **Regions**: exactly one. IAM is global, so a second region would collide on the role name.

Create one StackSet per policy. The same screen updates an existing one. Trusted access must be on ([Permissions](#permissions)).

**A single account, from the CLI**:

```bash
aws cloudformation deploy \
  --template-file iam/cactus-agent-role.yaml \
  --stack-name cactus-agent \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides PermissionSetName=<PermissionSet>
```

Then write the client settings yourself, in `~/.cactus/cactus.yaml` or an organization file: `role_name` (or `roles`) and, with Athena, `logging_account` ([Configuration](configuration.md)).

**Removing.** Before you delete a role stack or StackSet, delete the role's `CactusRevokedSessions` inline policy if it has one. Revocations add it, and CloudFormation cannot delete a role with a policy it does not manage. Cactus removes it at the first session start after its entries expire.

## How it works

Why it is built this way: [AWS access](design/overview.md#aws-access), in [Architecture and design](design/overview.md).
