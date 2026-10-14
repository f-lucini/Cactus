# Setting up AWS

Cactus needs one IAM role in every account the agent works in. The role's policy is the **ceiling**: the most permissions any session can assume in that account, whatever it asks for.

Deploy it in a single account, or as a StackSet on your organization's OUs so every account there gets it. If you can read your organization trail's bucket, also deploy the **Athena table** over it: the reports then see every account and region, and data events.

`cactus setup` deploys both, from flags or a YAML **setup file**, and writes the client settings. You can also deploy the templates [from the AWS console](#deploying-from-the-aws-console).

**Topics**

- [Deploying with flags](#deploying-with-flags)
- [Deploying from a setup file](#deploying-from-a-setup-file)
- [Examples](#examples)
- [Prerequisites and permissions](#prerequisites-and-permissions)
- [Setup file reference](#setup-file-reference)
- [The Athena table](#the-athena-table)
- [Deploying from the AWS console](#deploying-from-the-aws-console)
- [How it works](#how-it-works)

## Deploying with flags

One account, a stack in the profile's account (run one of these):

```bash
cactus setup -p my-sandbox=poweruser                          # CactusAgentRole, PowerUserAccess ceiling
# cactus setup -p my-sandbox=AWSLambda_FullAccess             # another AWS managed policy as the ceiling
# cactus setup -p my-sandbox=./ceiling.json                   # your own JSON policy as the ceiling
# cactus setup -p my-sandbox:CactusReadOnly=readonly          # a role with another name (or -r CactusReadOnly)
# cactus setup -p my-sandbox=poweruser -t Developers          # trusted by another permission set
# cactus setup -p my-sandbox=poweruser -t 'arn:aws:iam::*:role/Dev*'   # trusted by IAM roles, not a permission set
```

An organization, from the management account, a StackSet per policy (run one of these):

```bash
cactus setup -m org-management -o ou-abcd-dev00000=poweruser -o ou-abcd-prod0000=readonly
# cactus setup -m org-management -o r-abcd=readonly -a org-logging=my-org-cloudtrail-logs --org acme   # and the Athena table
```

A **StackSet** deploys one CloudFormation stack to many accounts. An **organizational unit** (OU) is a group of accounts in AWS Organizations.

| Flag | Meaning |
|---|---|
| `-p PROFILE[:ROLE]=POLICY` | One stack in the profile's account, with that policy on the role. POLICY may be a JSON file (`*.json`). `:ROLE` names the role, as `-r` does |
| `-m PROFILE` | Deploy StackSets from the management account or a delegated CloudFormation administrator |
| `-o OU=POLICY` | An OU (`ou-…`, or `r-…` for all) and the role's policy there. Repeatable |
| `-a [PROFILE=]BUCKET` | Also the Athena table, in the log archive account, over the organization trail's bucket |
| `-t PERMISSION_SET\|ARN` | Who may assume the role: a permission set, or an IAM role or user ARN where `*` matches anything (`arn:aws:iam::*:role/Dev*`). Default: the deploying profile's permission set, or its own role or user |
| `-r NAME` | The name of the role deployed in AWS (default `CactusAgentRole`) |
| `--region REGION` | Region of the stacks (default: the profile's, or setup asks) |
| `--org NAME` | Write the client settings to `~/.cactus/orgs/NAME.yaml` |
| `--dry-run`, `--yes` | Show the plan only; deploy without asking |
| `--profile PROFILE`, `-c PATH` | The profile that deploys, instead of a [setup file](#deploying-from-a-setup-file)'s; the configuration file whose `orgs_dir` `--org` writes to |

**You always name the policy**: a short form (`readonly`, `poweruser`, `viewonly`, `admin`, `securityaudit`), an AWS managed policy name (`AWSLambda_FullAccess`, `job-function/NetworkAdministrator`), an ARN, or a JSON policy file of at most 4,096 characters, created as the managed policy `<role>-Ceiling`. It becomes the role's policy and permissions boundary: the ceiling of every session in that account. Sessions pick their own policy inside it ([Session policies](session-policies.md)).

Setup reads the rest from the deploying profile and prints it above the plan: its region, with `-m` the organization, and who the role trusts. By default that is the profile's **permission set** (what IAM Identity Center gives you in an account) or, for a profile that is not an Identity Center session, its own IAM role or user. A trusted ARN matches principals of the role's own account only. Nothing is deployed until you answer `y`.

**Role names.** With one policy, the role is `CactusAgentRole` and the client needs no setting. With several, each role is named after its policy (`CactusPowerUserAccess`, `CactusReadOnlyAccess`). OUs with the same policy share one role and one StackSet.

Only a setup file sets several team roles, single accounts of an OU, source identity, and `profiles:`.

**No role at all.** With administrator access from the management account, a session can assume the role a profile switches to (`OrganizationAccountAccessRole`, `AWSControlTowerExecution`) with `cactus start -n` (or `-p <profile>/n`, or the Web UI's *Each profile's own role* and *The profile's own role*), with no role deployed; or, with only a management profile and Identity Center profiles for the accounts, `-p 'acme-*:OrganizationAccountAccessRole/n@acme-management'`. Not recommended: there is no ceiling but that role. See [Without the cactus role](cli.md#without-the-cactus-role).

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
    trust: Developers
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

[examples/setup/teams.yaml](../examples/setup/teams.yaml), in short:

```yaml
target: organization
profile: org-management
region: eu-west-1
roles:
  - name: CactusNetworkAdmin
    policy: job-function/NetworkAdministrator
    trust: NetworkTeam                    # the team's permission set
    ous: [ou-abcd-infra000]
    accounts: ["111111111111"]            # only the Network account of that OU
    profiles: ["network"]
  # ... CactusPlatformEngineer, CactusSecurityAuditor
client:
  org: acme-teams
```

*The diagrams are pages of [images/cactus-architecture.drawio](images/cactus-architecture.drawio).*

## Prerequisites and permissions

**Who deploys with `target: organization`**:

- Trusted access for StackSets must be on, once per organization: `aws cloudformation activate-organizations-access --profile <management>`. Setup tells you if it is off.
- Optional: to deploy from an account other than the management account, register it once as a delegated administrator: `aws organizations register-delegated-administrator --service-principal member.org.stacksets.cloudformation.amazonaws.com --account-id <id>`.
- The deployer needs [examples/identity-center/cactus-stacksets-deployer-policy.json](../examples/identity-center/cactus-stacksets-deployer-policy.json): StackSet actions on `stackset/cactus-*` and a few Organizations reads. It needs no IAM permission, not even `iam:PassRole`: service-managed StackSets create the roles in each account through their own service-linked roles. The flip side is that creating a StackSet (which IAM cannot limit by name) can create IAM resources in every account of the organization, so give this policy to administrators only.

**Who deploys with `target: account`, or the Athena stack**: an administrator, who can create an IAM role and managed policies, and for Athena also S3, Glue and Athena resources.

**The people who run sessions**: a role trusts only its permission set (or its trusted ARN), from the same account. Assign it to them (or their group) in every target account, with the inline policy [examples/identity-center/cactus-user-policy.json](../examples/identity-center/cactus-user-policy.json):

| Actions | Used for |
|---|---|
| `sts:AssumeRole`, `sts:SetSourceIdentity` on `role/Cactus*` | Starting a session under your user name |
| `iam:GetRolePolicy`, `iam:PutRolePolicy`, `iam:DeleteRolePolicy` on `role/Cactus*` | [Revoking credentials](permission-requests.md#taking-permissions-back); without them, issued credentials stay valid until they expire |
| `iam:SimulatePrincipalPolicy` on `role/Cactus*`, `iam:GetPolicy`, `iam:GetPolicyVersion` | The [escalation guard](session-policies.md#escalation-guard) |
| `iam:GetPolicy`, `iam:ListPolicies`, `access-analyzer:ValidatePolicy` | Resolving policy names; checking permission requests |
| `cloudtrail:LookupEvents` | Reports and live monitoring without Athena |
| `pricing:GetProducts` | Optional: resource prices from the AWS Price List for an [AWS budget](reports.md#costly-commitments-and-the-aws-budget); without it, EC2 instances are priced from the public pricing data and the rest is estimated by the model |

The policy matches roles named `Cactus*`: keep that prefix, or edit it. For IAM roles or users trusted by ARN, attach the same policy to them. In `~/.aws/config`, have one profile per account, named so one glob covers each role's accounts (`dev-shop`, `dev-crm` for `dev-*`), and map the globs in the configuration's `roles:`.

**Reports from the log archive account** (only with `athena:`): the permission set of `logging_account.profile`, assigned only on that account, needs the policy the Athena stack creates: `<stack name>-reader` (default `cactus-athena-audit-reader`).

## Setup file reference

The last column gives the matching parameter of the role template, [templates/cactus-agent-role.yaml](../templates/cactus-agent-role.yaml), and its default.

| Key | Required | Meaning | Template parameter |
|---|---|---|---|
| `target` | yes | `organization` or `account` | |
| `profile` | yes (or `--profile`) | The host profile that deploys | |
| `region` | yes | One region: IAM is global | |
| `call_as` | no | `SELF` (default) or `DELEGATED_ADMIN` | |
| `stack_prefix` | no | Names are `<prefix>-<role name>` (default `cactus`) | |
| `roles[].name` | yes | Start it with `Cactus`. The client's `role_name` or `roles` must match it | `RoleName` (`CactusAgentRole`) |
| `roles[].policy` | this or `policy_file` | The ceiling: a managed policy name (`PowerUserAccess`, `job-function/ViewOnlyAccess`) or an ARN | `RolePolicyArn` (`PowerUserAccess`) |
| `roles[].policy_file` | this or `policy` | The ceiling from a JSON policy (at most 4,096 characters), relative to the setup file; created as `<name>-Ceiling` | `CeilingPolicyDocument` |
| `roles[].trust` | yes | Who may assume the role: a permission set name, or an IAM role or user ARN (`*` allowed). `permission_set`, its earlier name, is still read | `PermissionSetName` (`AdministratorAccess`), or `TrustedPrincipalArn` |
| `roles[].ous` | organization | OU ids (`ou-…`) or the root (`r-…`) | |
| `roles[].accounts` | no | Only these accounts of the OUs (12-digit ids, quoted) | |
| `roles[].require_source_identity` | no | `true` refuses sessions that do not record who started them (default `false`) | `RequireSourceIdentity` |
| `roles[].bind_source_identity` | no | Refuse a source identity other than the caller's user name. `false` only for callers that are not Identity Center sessions (default `true`) | `BindSourceIdentityToCaller` |
| `roles[].profiles` | no | Client side: host profiles or globs (`["dev-*"]`), written as `roles:` | |
| `roles[].stack_name` | no | Only when a role name appears twice | |
| `athena` | no | `profile` (log archive account), `cloudtrail_bucket`, `organization_id`; optional `region`, `cloudtrail_prefix`, `kms_key_arn`, `database`, `table`, `workgroup`, `stack_name` | |
| `client.org` | no | Like `--org`. An existing file is never overwritten | |

## The Athena table

With `athena:` (or `-a`), setup also deploys [templates/cactus-athena-audit.yaml](../templates/cactus-athena-audit.yaml) in the log archive account: a Glue database, a CloudTrail table over the organization trail, an Athena workgroup, a results bucket whose objects expire after a week, and the `-reader` policy. The trail and its bucket must already exist ([Reports and monitoring](reports.md#events-from-athena)).

## Deploying from the AWS console

`cactus setup` deploys two plain CloudFormation templates, which you can also deploy yourself.

**The StackSet, from the console.** In the management account, open CloudFormation > StackSets > Create StackSet:

1. **Prerequisite**: upload [templates/cactus-agent-role.yaml](../templates/cactus-agent-role.yaml).
2. **Permissions**: service-managed. Acknowledge `CAPABILITY_NAMED_IAM`.
3. **Parameters**: see the last column of the [Setup file reference](#setup-file-reference).
4. **Deployment targets**: the OUs, with automatic deployment on.
5. **Regions**: exactly one. IAM is global, so a second region would collide on the role name.

Create one StackSet per policy. The same screen updates an existing one. Trusted access must be on ([Prerequisites and permissions](#prerequisites-and-permissions)).

**A single account, from the CLI**:

```bash
aws cloudformation deploy \
  --template-file templates/cactus-agent-role.yaml \
  --stack-name cactus-agent \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides PermissionSetName=<PermissionSet>
  # or: TrustedPrincipalArn='arn:aws:iam::<account>:role/<role>'
```

**Without CloudFormation.** Create the role with the AWS CLI, from [examples/manual-role](../examples/manual-role/). In `trust-policy.json`, replace `<ACCOUNT_ID>` and `<PERMISSION_SET>` (or, for an IAM role or user, put its ARN in both `aws:PrincipalArn` lines). Then:

```bash
CEILING=arn:aws:iam::aws:policy/PowerUserAccess     # the most a session can do
aws iam create-role --role-name CactusAgentRole --max-session-duration 3600 \
  --assume-role-policy-document file://examples/manual-role/trust-policy.json \
  --permissions-boundary "$CEILING"
aws iam attach-role-policy --role-name CactusAgentRole --policy-arn "$CEILING"
aws iam create-policy --policy-name CactusAgentRole-DenyPrivilegeEscalation \
  --policy-document file://examples/manual-role/deny-privilege-escalation.json
aws iam attach-role-policy --role-name CactusAgentRole \
  --policy-arn arn:aws:iam::<ACCOUNT_ID>:policy/CactusAgentRole-DenyPrivilegeEscalation
```

Replace `<ACCOUNT_ID>` in `deny-privilege-escalation.json` too. Keep the boundary and the deny policy: they are what keeps a session from widening the role, changing it, or hopping to another one. A role deployed before the deny on changing the role was added gets it when you run `cactus setup` again; until then, sessions carry the role-assumption deny themselves.

**Client settings.** Whichever way you deploy, the client needs to know the role when it is not `CactusAgentRole`. In `~/.cactus/cactus.yaml` or an organization file (**Settings → AWS access** in the Web UI):

```yaml
role_name: CactusReadOnly        # one role everywhere
roles:                           # or one per profile glob
  "prod-*": CactusProdViewOnly
logging_account:                 # only with the Athena table
  profile: org-logging
  athena: {enabled: true}        # and its database, table and workgroup if you renamed them
```

See [Configuration](configuration.md).

**Removing.** Before you delete a role stack or StackSet, delete the role's `CactusRevokedSessions` inline policy if it has one. Revocations add it, and CloudFormation cannot delete a role with a policy it does not manage. Cactus removes it at the first session start after its entries expire. Deleting the Athena stack keeps its results bucket (`cactus-athena-results-<account>-<region>`): empty and delete it yourself. If a first deployment fails, running setup again deletes the failed stack and starts over.

## Remote sessions, the role way

[Remote sessions](remote.md) can use the instances' own role instead of your credentials. Add `--remote PROFILE=ROLE` (the instances' account and their role's name, default `CactusRemoteHost`; or `remote:` in a setup file) and setup deploys that role there first, then the cactus roles trusting it. For roles deployed before, `cactus setup remote --remote PROFILE=ROLE --roles-in <deploying profile>` finds their stacks and StackSets and, after asking, updates only their trust. The trust admits sessions named `session-*` that carry a source identity. Without it, remote sessions use your own temporary credentials.

## How it works

Why it is built this way: [AWS access](design/overview.md#aws-access), in [Architecture and design](design/overview.md).
