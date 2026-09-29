# Setting up AWS

Cactus needs one IAM role in every account the agent works in and, optionally, an Athena table over your organization's CloudTrail for the activity reports. `cactus setup` deploys both, from flags or from a YAML **setup file**, and writes the matching client settings. You can also deploy the same templates [from the AWS console, or by hand](#deploying-from-the-aws-console-or-by-hand).

**Topics**

- [Deploying with flags](#deploying-with-flags)
- [Deploying from a setup file](#deploying-from-a-setup-file)
- [Examples](#examples)
- [Permissions](#permissions)
- [Setup file reference](#setup-file-reference)
- [The Athena table](#the-athena-table)
- [The role template](#the-role-template)
- [Deploying from the AWS console, or by hand](#deploying-from-the-aws-console-or-by-hand)
- [How it works](#how-it-works)

## Deploying with flags

```bash
# One account: a stack in the account that profile signs in to.
cactus setup -p my-sandbox=poweruser

# An organization, from the management account: a StackSet per policy on those OUs.
cactus setup -m org-management -o ou-abcd-dev00000=poweruser -o ou-abcd-prod0000=readonly

# ... and, optional, the Athena table the reports query, in the log archive account.
cactus setup -m org-management -o r-abcd=readonly \
  -a org-logging=my-org-cloudtrail-logs --org acme
```

| Flag | Meaning |
|---|---|
| `-p PROFILE=POLICY` | Deploy one stack in the profile's own account, with that policy on the role |
| `-m PROFILE` | Deploy StackSets from this profile: the management account, or a delegated CloudFormation administrator |
| `-o OU=POLICY` | An organizational unit (`ou-…`, or `r-…` for the whole organization) and the policy the role gets there; repeatable |
| `-a [PROFILE=]BUCKET` | Also deploy the Athena table in the log archive account, over the bucket the organization trail delivers to |
| `--permission-set NAME` | The permission set allowed to assume the role (default: the one the deploying profile is signed in with) |
| `-r NAME` | The role's name (default `CactusAgentRole`; with several policies each role is named after its own) |
| `--region REGION` | Where the stacks, or the StackSet instances, live (default: the deploying profile's region; without one, setup asks) |
| `--org NAME` | Write the matching client settings to `~/.cactus/orgs/NAME.yaml` |
| `--dry-run`, `--yes` | Show the plan and deploy nothing; deploy without the confirmation |

**The policy is never guessed**: every `-p` and `-o` names one, as a short form (`readonly`, `poweruser`, `viewonly`, `admin`, `securityaudit`), an AWS managed policy name (`AWSLambda_FullAccess`, `job-function/NetworkAdministrator`) or an ARN. It is the **role's** policy and permissions boundary: the ceiling of every session in that account, until you deploy again. In `cactus start -p prod=readonly` the same form sets the **session's** policy, inside that ceiling ([Session policies](session-policies.md)).

The rest is read from the deploying profile and printed above the plan: the IAM Identity Center **permission set** it is signed in with (the only one the role will trust), its **region**, and with `-m` the **organization** (management account or delegated administrator). Nothing is deployed until you answer `y`.

**Role names.** With one policy everywhere the role keeps the default name `CactusAgentRole`, and the client needs no setting. With several, each role is named after its policy (`CactusPowerUserAccess`, `CactusReadOnlyAccess`); OUs sharing a policy share one role and one StackSet.

Only a setup file can say: a role per team, single accounts of an OU, `require_source_identity`, chosen role or stack names, other Athena names, and which host profiles reach which role (`profiles:`).

## Deploying from a setup file

```bash
cactus setup examples/setup/environments.yaml --dry-run    # the plan and the client settings; deploys nothing
cactus setup examples/setup/environments.yaml              # asks before deploying (--yes skips the question)
cactus setup my-setup.yaml --profile org-management        # --profile overrides the file's `profile`
```

| `target` | Run with | Deploys |
|---|---|---|
| `organization` | The management account's profile, or a delegated CloudFormation administrator (`call_as: DELEGATED_ADMIN`) | One service-managed StackSet per role, with instances in its OUs. Accounts that join those OUs later get the role automatically |
| `account` | The profile of the account itself | One CloudFormation stack per role in that account |

Setup is idempotent: edit the file and run it again to change a role's policy or permission set, or to add an OU. OUs removed from the file are reported and left alone. StackSets never deploy to the management account itself; for an agent there, deploy that role with `target: account`.

**Client settings.** With `--org <name>` (or `client.org`), setup writes `~/.cactus/orgs/<name>.yaml`: the Athena table and the role to assume, `role_name`, or with several roles the `roles:` mapping built from their `profiles:` (without them, a comment listing the roles for you to map). The name is yours (`acme`, `work`), not an AWS identifier; use it with `--org` or in the Web UI's **Settings** ([Settings per organization](cli.md#settings-per-organization)). Session policies are never written there.

## Examples

**One developer, one account**: [examples/setup/developer.yaml](../examples/setup/developer.yaml): one `CactusAgentRole` with `PowerUserAccess` as its ceiling, assumable from your own permission set. Sessions start read-only unless you pass `-p default=poweruser`.

**By environment**: [examples/setup/environments.yaml](../examples/setup/environments.yaml): everyone uses the `Developers` permission set; the OU decides the ceiling.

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

With flags (`-m org-management --permission-set Developers -o <ou>=poweruser …`) you get the same roles, but not the chosen names, the source identity on prod or the profile globs.

**By team**: [examples/setup/teams.yaml](../examples/setup/teams.yaml): one role per team, only in the accounts where the team works (`accounts` narrows an OU to some of its accounts), and only for that team's permission set.

| Team (permission set) | Role | Ceiling | Where |
|---|---|---|---|
| NetworkTeam | `CactusNetworkAdmin` | `job-function/NetworkAdministrator` | the Network account |
| PlatformTeam | `CactusPlatformEngineer` | `PowerUserAccess` | the Shared Services account |
| SecurityTeam | `CactusSecurityAuditor` | `SecurityAudit`, source identity required | the Security account |

![One role per team, in the foundation accounts where each team works](images/cactus-teams.png)

*The diagrams are pages of [images/cactus-architecture.drawio](images/cactus-architecture.drawio).*

## Permissions

**Who deploys with `target: organization`** (management account or delegated administrator):

- Trusted access for StackSets, once per organization: `aws cloudformation activate-organizations-access --profile <management>` (setup tells you if it is off). A delegated administrator is also registered once: `aws organizations register-delegated-administrator --service-principal member.org.stacksets.cloudformation.amazonaws.com --account-id <id>`.
- The policy [examples/identity-center/cactus-stacksets-deployer-policy.json](../examples/identity-center/cactus-stacksets-deployer-policy.json): StackSet actions on `stackset/cactus-*` and a few Organizations reads (`organizations:DescribeOrganization` for `-a` and the delegated-administrator check). No IAM permission: the StackSets service creates the roles.

**Who deploys with `target: account`, or the Athena stack**: what the templates create, an IAM role and managed policies (in practice an administrator of that account), plus S3, Glue and Athena in the log archive account for Athena.

**The people who run sessions**: the IAM Identity Center permission set named in each role's `permission_set`, assigned to them (or their group) in every target account, since the role trusts only that permission set from the same account. Add to it the inline policy [examples/identity-center/cactus-user-policy.json](../examples/identity-center/cactus-user-policy.json):

| Actions | Used for |
|---|---|
| `sts:AssumeRole`, `sts:SetSourceIdentity` on `role/Cactus*` | Starting a session, stamped with your user name |
| `iam:GetRolePolicy`, `iam:PutRolePolicy`, `iam:DeleteRolePolicy` on `role/Cactus*` | [Revoking credentials](permission-requests.md#taking-permissions-back) already issued; without them they stay valid until they expire |
| `iam:SimulatePrincipalPolicy` on `role/Cactus*`, `iam:GetPolicy`, `iam:GetPolicyVersion` | Detecting sessions that could escalate their privileges, to raise their [escalation guard](session-policies.md#escalation-guard) |
| `iam:GetPolicy`, `iam:ListPolicies`, `access-analyzer:ValidatePolicy` | Resolving policy names and short forms; checking permission requests |
| `cloudtrail:LookupEvents` | Activity reports and live monitoring without Athena |

It matches roles named `Cactus*`: keep that prefix, or edit the resources. In `~/.aws/config`, have one SSO profile per account, named so one glob covers each role's accounts (`dev-shop`, `dev-crm` for `dev-*`), and map the globs in the configuration's `roles:`.

**Reports from the log archive account** (only with `athena:`): the permission set of `logging_account.profile` needs the customer managed policy the Athena stack creates, `<stack name>-reader` (default `cactus-athena-audit-reader`), in a permission set assigned only on that account.

## Setup file reference

| Key | Required | Meaning |
|---|---|---|
| `target` | yes | `organization` or `account` |
| `profile` | yes (or `--profile`) | The host profile that deploys |
| `region` | yes | Where the stacks, or the StackSet instances, live (IAM is global: one region only) |
| `call_as` | no | `SELF` (default) or `DELEGATED_ADMIN` |
| `stack_prefix` | no | Stack and StackSet names are `<prefix>-<role name>` (default `cactus`) |
| `roles[].name` | yes | The IAM role name; start it with `Cactus` |
| `roles[].policy` | yes | The role's policy, the ceiling of its sessions: an AWS managed policy name (`PowerUserAccess`, `job-function/ViewOnlyAccess`) or a policy ARN |
| `roles[].permission_set` | yes | The IAM Identity Center permission set allowed to assume the role |
| `roles[].ous` | organization | OU ids (`ou-…`) or the root (`r-…`) |
| `roles[].accounts` | no | Only these accounts of the OUs (12-digit ids, quoted) |
| `roles[].require_source_identity` | no | `true` refuses sessions that do not record who started them (default `false`) |
| `roles[].bind_source_identity` | no | `false` only if the callers are not IAM Identity Center sessions (default `true`) |
| `roles[].profiles` | no | Client side: the host profiles that reach these accounts, names or globs (`["dev-*"]`), written to the organization file as `roles:` |
| `roles[].stack_name` | no | Needed only when the same role name appears twice |
| `athena` | no | `profile` (log archive account), `cloudtrail_bucket`, `organization_id`; optional `region`, `cloudtrail_prefix`, `kms_key_arn`, `database`, `table`, `workgroup`, `stack_name` |
| `client.org` | no | Write the client settings to `~/.cactus/orgs/<org>.yaml` (never overwritten once it exists), as `--org` does |

## The Athena table

With an `athena:` section (or `-a`), setup also deploys [iam/cactus-athena-audit.yaml](../iam/cactus-athena-audit.yaml) in the log archive account: a Glue database, a CloudTrail table with partition projection over the organization trail, an Athena workgroup, a results bucket whose objects expire after a week, and the `-reader` managed policy. The trail and its bucket must already exist. The same names are written to the client settings; see [Reports and monitoring](reports.md#events-from-athena) for how the report uses them.

## The role template

Every role is [iam/cactus-agent-role.yaml](../iam/cactus-agent-role.yaml); setup fills its parameters.

| Parameter | Default | Meaning |
|---|---|---|
| `RoleName` | `CactusAgentRole` | Must match `role_name` in the client config, or an entry of `roles` |
| `PermissionSetName` | `AdministratorAccess` | Only this permission set may assume the role |
| `RolePolicyArn` | `PowerUserAccess` | The role's managed policy and its permissions boundary: the ceiling of every session |
| `BindSourceIdentityToCaller` | `true` | Refuse a source identity that is not the caller's own user name |
| `RequireSourceIdentity` | `false` | Refuse sessions that do not declare one |

## Deploying from the AWS console, or by hand

`cactus setup` only deploys two plain CloudFormation templates, so you can deploy them yourself, for instance when other people deploy or StackSets go through your own pipeline.

**The StackSet, from the console** (CloudFormation > StackSets > Create StackSet, signed in to the management account):

1. **Prerequisite**: upload the template [iam/cactus-agent-role.yaml](../iam/cactus-agent-role.yaml).
2. **Permissions**: service-managed. Acknowledge `CAPABILITY_NAMED_IAM` (the template names the role).
3. **Parameters**: see [The role template](#the-role-template).
4. **Deployment targets**: the organizational units, with automatic deployment enabled so accounts that join them later get the role.
5. **Regions**: exactly one. IAM is global, and a second region would collide on the role name.

Create one StackSet per policy, as `-o OU=POLICY` does; the same screen updates an existing one. Trusted access must be enabled once either way ([Permissions](#permissions)).

**A single account, from the CLI**:

```bash
aws cloudformation deploy \
  --template-file iam/cactus-agent-role.yaml \
  --stack-name cactus-agent \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides PermissionSetName=<PermissionSet>
```

Then write the client settings yourself: `role_name` (or `roles`) and, with Athena, `logging_account`, in `~/.cactus/cactus.yaml` or an organization file ([Configuration](configuration.md)).

**Removing.** Before deleting a role stack or StackSet, delete the role's `CactusRevokedSessions` inline policy if it has one: a revocation adds it, and CloudFormation cannot delete a role with a policy it does not manage. Cactus removes it on its own at the first session start after its entries have expired.

## How it works

Why it is built this way: [AWS access](design/overview.md#aws-access), in [Architecture and design](design/overview.md).
