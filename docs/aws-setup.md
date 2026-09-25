# Setting up AWS

Cactus needs one IAM role in every account the agent works in, and, optionally, an Athena table over your organization's CloudTrail for the activity reports. `cactus setup` deploys both, from flags for the common cases or from a YAML **setup file** for everything else, and writes the matching client settings.

**Topics**

- [Deploying with flags](#deploying-with-flags)
- [Deploying from a setup file](#deploying-from-a-setup-file)
- [Examples](#examples)
- [Permissions](#permissions)
- [Setup file reference](#setup-file-reference)
- [The Athena table](#the-athena-table)
- [The role template](#the-role-template)
- [Deploying from the AWS console, or by hand](#deploying-from-the-aws-console-or-by-hand)
- [Design notes](#design-notes)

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
| `-m PROFILE` | Deploy StackSets from this profile: the management account, or an account registered as a delegated CloudFormation administrator |
| `-o OU=POLICY` | An organizational unit to deploy to (`ou-…`, or `r-…` for the whole organization), with the policy the role gets there; repeatable |
| `-a [PROFILE=]BUCKET` | Also deploy the Athena table in the log archive account, over the bucket the organization trail delivers to |
| `--permission-set NAME` | The permission set allowed to assume the role (default: the one the deploying profile is signed in with) |
| `-r NAME` | The role's name (default `CactusAgentRole`; with several policies each role is named after its own) |
| `--region REGION` | Where the stacks, or the StackSet instances, live (default: the deploying profile's own region; without one, setup asks) |
| `--org NAME` | Write the matching client settings to `~/.cactus/orgs/NAME.yaml` |
| `--dry-run`, `--yes` | Show the plan and deploy nothing; deploy without the confirmation |

**The policy is never guessed.** Every `-p` and every `-o` says one, after `=`. It is a short form (`readonly`, `poweruser`, `viewonly`, `admin`, `securityaudit`), an AWS managed policy name (`AWSLambda_FullAccess`, `job-function/NetworkAdministrator`) or a policy ARN.

The same word means two different things in the two commands, and it is worth being clear about which:

| Where | What `=POLICY` sets |
|---|---|
| `cactus setup -p prod=readonly` | The **role's** policy, attached and set as its permissions boundary. It is the ceiling: the most any session in that account will ever be able to do, and it changes only when you deploy again |
| `cactus start -p prod=readonly` | The **session's** policy, for that one session, inside the ceiling above. It can be narrower, never wider, and each session chooses its own |

What is *read* rather than asked for comes from the deploying profile: the IAM Identity Center **permission set** it is signed in with (the only one the role will trust), its **region**, and, with `-m`, the **organization** it belongs to. The organization also says whether the profile is the management account or a delegated administrator, which is the one difference StackSets have to be told about. All of it is printed above the plan, and nothing is deployed until you answer `y`. A profile with no region configured is asked about, not given one.

**How the roles are named.** One policy for everything keeps the default name `CactusAgentRole`, and the client then needs no setting at all. With several, each role is named after its own (`CactusPowerUserAccess`, `CactusReadOnlyAccess`), and OUs sharing a policy share one role and one StackSet.

What the flags cannot say, a file can: a role per team, single accounts of an OU, `require_source_identity`, chosen role or stack names, other Athena names, and which of your host profiles reaches which role (`profiles:`).

## Deploying from a setup file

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

Setup is idempotent: edit the file and run it again to change a role's policy or permission set, or to add an OU. OUs you remove from the file are reported and left alone. StackSets never deploy to the management account itself; if an agent must work there, deploy that role with `target: account`.

With `--org <name>` (or `client.org` in the file), the matching client settings are written to `~/.cactus/orgs/<name>.yaml`. The name is only the file's: it is what you then select in the Web UI's **Settings**, or pass as `--org <name>` to `cactus start` and `cactus report`. It is no AWS identifier, so `acme`, `work` or `prod-org` all do.

What goes in it is what the deployment establishes: the role to assume, and the Athena table. With one role everywhere that is `role_name`; with several, it is the `roles:` mapping built from each role's `profiles:`, the host profiles (names or globs, `dev-*`) that reach those accounts and the one client-side key a setup file may carry. Without them the file lists the deployed roles in a comment instead, for you to map yourself. The policy a session starts with is never written there: sessions start with the client config's (read-only) and ask for more.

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

The same deployment in one command, giving up what only the file can say (the chosen role names, the source identity on prod, the profile globs; the org file then lists the three roles in a comment for you to map):

```bash
cactus setup -m org-management --permission-set Developers \
  -o ou-abcd-dev00000=poweruser -o ou-abcd-preprod0=readonly -o ou-abcd-prod0000=viewonly \
  -a org-logging=my-org-cloudtrail-logs --org acme
```

**By team**: [examples/setup/teams.yaml](../examples/setup/teams.yaml): one role per team, only in the accounts where the team works (`accounts` narrows an OU to some of its accounts), and only for that team's permission set.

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
- The policy in [examples/identity-center/cactus-stacksets-deployer-policy.json](../examples/identity-center/cactus-stacksets-deployer-policy.json): StackSet actions on `stackset/cactus-*` and a few Organizations reads, `organizations:DescribeOrganization` among them, which is where `-a` and the delegated-administrator check read it. No IAM permission is needed: the StackSets service creates the roles in the member accounts.

**Who runs `cactus setup` with `target: account`, or deploys the Athena stack**: what the templates create: an IAM role and managed policies (in practice an administrator of that account), and for Athena also S3, Glue and Athena in the log archive account.

**The people who run sessions**: the IAM Identity Center permission set named in each role's `permission_set`:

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
- In `~/.aws/config`, one SSO profile per account. With more than one role, name them so one glob covers each group (`dev-shop`, `dev-crm` for `dev-*`) and map the globs to the roles in the configuration's `roles:`.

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
| `roles[].policy` | yes | The role's policy, and so the ceiling of its sessions: an AWS managed policy name (`PowerUserAccess`, `job-function/ViewOnlyAccess`) or a policy ARN |
| `roles[].permission_set` | yes | The IAM Identity Center permission set allowed to assume the role |
| `roles[].ous` | organization | OU ids (`ou-…`) or the root (`r-…`) |
| `roles[].accounts` | no | Only these accounts of the OUs (12-digit ids, quoted) |
| `roles[].require_source_identity` | no | `true` refuses sessions that do not record who started them (default `false`) |
| `roles[].bind_source_identity` | no | `false` only if the callers are not IAM Identity Center sessions (default `true`) |
| `roles[].profiles` | no | Client side: the host profiles that reach these accounts, names or globs (`["dev-*"]`), written to the organization file as the `roles:` mapping |
| `roles[].stack_name` | no | Needed only when the same role name appears twice |
| `athena` | no | `profile` (log archive account), `cloudtrail_bucket`, `organization_id`; optional `region`, `cloudtrail_prefix`, `kms_key_arn`, `database`, `table`, `workgroup`, `stack_name` |
| `client.org` | no | Write the client settings to `~/.cactus/orgs/<org>.yaml` (never overwritten once it exists), as `--org` does |

A setup file says what to deploy, and at most which profiles reach it. What a session may do on a given day is never in it: that is the client configuration's `policies:`, and the requests the agent makes while it runs.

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

## Deploying from the AWS console, or by hand

`cactus setup` deploys two plain CloudFormation templates and nothing else, so the same deployment can be done without it, when the people allowed to deploy are not the people who run sessions, or when StackSets go through your own pipeline.

**The StackSet, from the console** (CloudFormation > StackSets > Create StackSet, signed in to the management account):

1. **Prerequisite**: the template, uploaded from [iam/cactus-agent-role.yaml](../iam/cactus-agent-role.yaml).
2. **Permissions**: service-managed. Acknowledge `CAPABILITY_NAMED_IAM` (the template names the role).
3. **Parameters**: `RoleName`, `PermissionSetName`, `RolePolicyArn` (the ceiling), `RequireSourceIdentity`, `BindSourceIdentityToCaller`, described in [The role template](#the-role-template) below.
4. **Deployment targets**: the organizational units, with automatic deployment enabled so accounts that join them later get the role.
5. **Regions**: one, and one only. IAM is global, and a second region would collide on the role name.

One StackSet per policy, exactly as `-o OU=POLICY` does; the same screen updates an existing one. Trusted access has to be enabled once either way ([Permissions](#permissions)).

**A single account, from the CLI**:

```bash
aws cloudformation deploy \
  --template-file iam/cactus-agent-role.yaml \
  --stack-name cactus-agent \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides PermissionSetName=<PermissionSet>
```

Deployed by hand, the client settings are yours to write too: `role_name` (or `roles`) and, with Athena, `logging_account` in `~/.cactus/cactus.yaml` or an organization file ([Configuration](configuration.md)).

**Removing.** To delete a role stack or StackSet, first delete the role's `CactusRevokedSessions` inline policy if it has one: it appears after a revocation, and CloudFormation cannot delete a role that has a policy it does not manage. Cactus removes it on its own at the first session start after its entries have expired.

## Design notes

- **The ceiling is also the boundary.** The role's managed policy is attached and set as its permissions boundary, and the role's denies are managed policies. So the `iam:PutRolePolicy` your permission set uses for revocation can only take access away.
- **No hopping.** The role always denies `sts:AssumeRole*`: a session cannot leave its session policy behind by assuming another role.
- **Who ran a session.** Each session records the caller's user name as its STS source identity, which the session cannot change and which CloudTrail stamps on every event. By default the trust policy accepts only the caller's own name, so nobody can start a session in a colleague's name. The template grants `sts:SetSourceIdentity` in a statement of its own: a trust-policy condition on the session name would silently disable it.
