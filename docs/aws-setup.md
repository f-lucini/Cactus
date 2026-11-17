# Setting up AWS

Cactus needs one IAM role in each account the agent works in; its policy is the **boundary**, the most any session can do there. Without it, [not recommended](cli.md#without-the-cactus-role): an administrator role, or the profile's own credentials, with no session policy. `cactus setup` shows its plan and deploys on `y`; run it again to apply changes (a failed first deployment is deleted and retried).

<!-- cards -->
- 🪪 [One account](#one-account): one stack, for you or your sandbox.
- 🛡️ [An organization](#an-organization): StackSets from the management account, a boundary per OU or team.
- 🔍 [The Athena table](#the-athena-table): reports over the organization trail, every account and region.
- ☁️ [AWS console](#deploying-from-the-aws-console): for an administrator without Cactus: a StackSet, a stack or the role by hand.

## One account

```bash
cactus setup -p my-sandbox=poweruser                          # CactusAgentRole, PowerUserAccess boundary
cactus setup -p my-sandbox=./boundary.json                    # your own JSON policy as the boundary
cactus setup -p my-sandbox:CactusReadOnly=readonly            # a role with another name (or -r CactusReadOnly)
cactus setup -p my-sandbox=poweruser -t Developers            # trusted by another permission set
```

- **The boundary**: a short form (`readonly`, `poweruser`, `viewonly`, `admin`, `securityaudit`), an AWS managed policy name (`job-function/NetworkAdministrator`), an ARN, or a JSON file of at most 4,096 characters (created as `<role>-Ceiling`). It is also set as the role's IAM permissions boundary; sessions pick their [own policy](session-policies.md) inside it.
- **Who may use it**: the deploying profile's **permission set**, or its IAM role or user. `-t 'arn:aws:iam::*:role/Dev*'` trusts IAM roles of the role's own account instead.

## An organization

From the management account, one StackSet per boundary deploys the role to every account of the OUs you name, and to accounts that join later:

```bash
cactus setup -m org-management -o ou-abcd-dev00000=poweruser -o ou-abcd-prod0000=readonly
cactus setup -m org-management -o r-abcd=readonly -a org-logging=my-org-cloudtrail-logs --org acme
```

- **Role names**: one boundary, `CactusAgentRole` (no client setting). Several: named after the policy (`CactusReadOnlyAccess`); OUs with the same policy share it.
- **The management account** never gets a StackSet's role: use `-p` (or `target: account`) there.
- **`-a`** adds [the Athena table](#the-athena-table); **`--org`** writes the [client settings](#client-settings). Team roles, single accounts, source identity and `profiles:` need a setup file.

## Deploying from a setup file

```bash
cactus setup examples/setup/environments.yaml --dry-run    # the plan and the client settings; deploys nothing
cactus setup examples/setup/environments.yaml              # asks first (--yes does not)
cactus setup my-setup.yaml --profile org-management        # overrides the file's `profile`
```

| `target` | Run with | Deploys |
|---|---|---|
| `organization` | The management account, or a delegated CloudFormation administrator (`call_as: DELEGATED_ADMIN`) | One service-managed StackSet per role, on its OUs |
| `account` | The account itself | One stack per role |

Edit the file and run it again; OUs removed from it are reported and left alone. Every key: [Setup file reference](#setup-file-reference).

### Examples

[developer.yaml](../examples/setup/developer.yaml) (one account), [teams.yaml](../examples/setup/teams.yaml) (a role per team, only in its `accounts`), and [environments.yaml](../examples/setup/environments.yaml), where everyone uses `Developers` and the OU decides the boundary:

| OU | Role | Boundary | Profiles (client side) |
|---|---|---|---|
| dev | `CactusDevPowerUser` | `PowerUserAccess` | `dev-*` |
| preprod | `CactusPreprodReadOnly` | `ReadOnlyAccess` | `preprod-*` |
| prod | `CactusProdViewOnly` | `job-function/ViewOnlyAccess`, source identity required | `prod-*` |

![One role per environment OU, deployed with StackSets from the management account](images/cactus-environments.png)

![One role per team, in the foundation accounts where each team works](images/cactus-teams.png)

*The diagrams are pages of [images/cactus-architecture.drawio](images/cactus-architecture.drawio).*

### Client settings

`--org <name>` (or `client.org`) writes `~/.cactus/orgs/<name>.yaml` (never over an existing one): the Athena table, `role_name`, and a `roles:` mapping from `profiles:` (else a comment listing the roles for you to map); no session policies. Use it with `--org <name>` or in **Settings** ([Settings per organization](cli.md#settings-per-organization)). Deployed another way, with another role name? Set it yourself (*Settings › AWS access*):

```yaml
role_name: CactusReadOnly        # one role everywhere
roles: {"prod-*": CactusProdViewOnly}   # or one per profile glob
logging_account:                 # only with the Athena table
  profile: org-logging
  athena: {enabled: true}        # and its database, table and workgroup if you renamed them
```

## Prerequisites and permissions

**Organization StackSets**:

- **Trusted access**, once: `aws cloudformation activate-organizations-access --profile <management>` (setup tells you if it is off).
- **A delegated administrator** (optional), registered once: `aws organizations register-delegated-administrator --service-principal member.org.stacksets.cloudformation.amazonaws.com --account-id <id>`.
- **The deployer's policy**: [cactus-stacksets-deployer-policy.json](../examples/identity-center/cactus-stacksets-deployer-policy.json). StackSets `cactus-*` and a few Organizations reads; no IAM permission, not even `iam:PassRole`, yet service-managed StackSets create IAM resources in every account: **administrators only**.

**A single account's stack, or the Athena stack**: an administrator (IAM roles and policies; for Athena, also S3, Glue, Athena).

**The people who run sessions** get the trusted permission set in every target account, with the inline policy [cactus-user-policy.json](../examples/identity-center/cactus-user-policy.json) (attached, for principals trusted by ARN):

| Actions | Used for |
|---|---|
| `sts:AssumeRole`, `sts:SetSourceIdentity` on `role/Cactus*` | Starting a session under your user name |
| `iam:GetRolePolicy`, `iam:PutRolePolicy`, `iam:DeleteRolePolicy` on `role/Cactus*` | [Revoking credentials](permission-requests.md#taking-permissions-back); without them, issued credentials stay valid until they expire |
| `iam:SimulatePrincipalPolicy`, `iam:ListAttachedRolePolicies`, `iam:ListRolePolicies` on `role/Cactus*`, `iam:GetPolicy`, `iam:GetPolicyVersion` | The [escalation guard](session-policies.md#escalation-guard); without the two lists, a role allowed IAM changes on some resources only is not seen as able to escalate |
| `iam:GetPolicy`, `iam:ListPolicies`, `access-analyzer:ValidatePolicy` | Resolving policy names; checking requests |
| `cloudtrail:LookupEvents` | Reports and live monitoring without Athena |
| `pricing:GetProducts` | Optional: prices for an [AWS budget](budget.md) (else public EC2 prices and the model's estimate) |

Keep the `Cactus` name prefix, or edit the policy. Name profiles so one glob covers each role's accounts (`dev-*`) and map them in `roles:` ([several accounts](cli.md#working-with-several-accounts)).

**Reports from the log archive account**: `logging_account.profile`'s permission set, assigned there only, needs the Athena stack's `<stack name>-reader` policy (default `cactus-athena-audit-reader`).

## Remote sessions, the role way

`--remote PROFILE=ROLE` (in a file, `remote:`) deploys the [remote instances'](remote.md) role (default `CactusRemoteHost`), then cactus roles trusting it for sessions named `session-*` with a source identity. Roles deployed before: `cactus setup remote --remote PROFILE=ROLE --roles-in <deploying profile>` updates their trust, after asking. With a role ARN, nothing is deployed for the instances: the cactus roles only trust that role. No role at all: [not recommended](cli.md#without-the-cactus-role).

## Reference

### Setup options

| Option | Meaning |
|---|---|
| `-p`, `--permission PROFILE[:ROLE]=POLICY` | One stack in that account; `:ROLE` as `-r` |
| `-m`, `--management PROFILE` | StackSets, from the management or delegated administrator account |
| `-o`, `--ou OU=POLICY` | An OU (`ou-…`, or the root `r-…`) and its boundary. Repeatable |
| `-a`, `--athena [PROFILE=]BUCKET` | The Athena table, in the log archive account |
| `-t`, `--trust PERMISSION_SET\|ARN` | Who may assume the role (default: the deploying profile's permission set, role or user) |
| `-r`, `--role NAME` | The role's name (default `CactusAgentRole`, or the config's `role_name`) |
| `--region REGION` | The stacks' region (default: the profile's, or setup asks) |
| `--org NAME` | Write the client settings to `~/.cactus/orgs/NAME.yaml` |
| `--profile PROFILE` | The deploying profile, over a setup file's |
| `-c`, `--config PATH` | The configuration, for `orgs_dir` |
| `--remote PROFILE[=ROLE]\|ROLE_ARN` | [The role way](#remote-sessions-the-role-way) |
| `--dry-run`, `-y`/`--yes` | Plan only; deploy without asking |

`cactus setup remote` options: [Using the terminal](cli.md#setting-up-aws).

### Setup file reference

The last column is the parameter of [templates/cactus-agent-role.yaml](../templates/cactus-agent-role.yaml), with its default.

| Key | Required | Meaning | Template parameter |
|---|---|---|---|
| `target` | yes | `organization` or `account` | |
| `profile` | yes (or `--profile`) | The host profile that deploys | |
| `region` | yes | One region: IAM is global | |
| `call_as` | no | `SELF` (default) or `DELEGATED_ADMIN` | |
| `stack_prefix` | no | Names are `<prefix>-<role name>` (default `cactus`) | |
| `roles[].name` | yes | Starts with `Cactus`; the client's `role_name` or `roles` must match it | `RoleName` (`CactusAgentRole`) |
| `roles[].policy` | this or `policy_file` | The boundary: a managed policy name or ARN | `RolePolicyArn` (`PowerUserAccess`) |
| `roles[].policy_file` | this or `policy` | The boundary as JSON (≤ 4,096 characters), relative to the file; created as `<name>-Ceiling` | `CeilingPolicyDocument` |
| `roles[].trust` | yes | A permission set name, or an IAM role or user ARN (`*` allowed) | `PermissionSetName` (`AdministratorAccess`), or `TrustedPrincipalArn` |
| `roles[].ous` | organization | OU ids (`ou-…`) or the root (`r-…`) | |
| `roles[].accounts` | no | Only these accounts of the OUs (12-digit ids, quoted) | |
| `roles[].require_source_identity` | no | `true` refuses sessions that do not record who started them (default `false`) | `RequireSourceIdentity` |
| `roles[].bind_source_identity` | no | Refuse a source identity other than the caller's user name; `false` only for callers that are not Identity Center sessions (default `true`) | `BindSourceIdentityToCaller` |
| `roles[].profiles` | no | Client side: host profiles or globs, written as `roles:` | |
| `roles[].stack_name` | no | Only when a role name appears twice | |
| `athena` | no | `profile` (log archive account), `cloudtrail_bucket`, `organization_id`; optional `region`, `cloudtrail_prefix`, `kms_key_arn`, `database`, `table`, `workgroup`, `stack_name` | |
| `remote` | no | `PROFILE=ROLE`, as `--remote` | |
| `client.org` | no | Like `--org` | |

### The Athena table

Reports then see every account, region and data event. [templates/cactus-athena-audit.yaml](../templates/cactus-athena-audit.yaml), in the log archive account: a Glue table over the existing organization trail, an Athena workgroup, a results bucket (a week's expiry) and the `-reader` policy ([Reports and monitoring](reports.md)).

Where Lake Formation governs new databases (Control Tower and Security Lake set it up so), IAM alone cannot read a new table: only whoever created it could. `cactus setup` reads the account's Lake Formation settings and then hands this database and table back to IAM access control (`LakeFormationIamAccess`), so the `-reader` policy decides, as elsewhere; nothing else in the catalog changes. Deploying the stack by hand there, pass `LakeFormationIamAccess=true`. A scan that fails with *not authorized to access requested resources* says the same.

## Deploying from the AWS console

**A StackSet**, in the management account (trusted access on): *CloudFormation › StackSets › Create StackSet* with [templates/cactus-agent-role.yaml](../templates/cactus-agent-role.yaml), service-managed permissions, `CAPABILITY_NAMED_IAM`, the parameters of the [Setup file reference](#setup-file-reference), the OUs with automatic deployment, and exactly one region (IAM is global: a second collides on the role name). One StackSet per policy; the same screen updates it.

**A single account, from the CLI:**

```bash
aws cloudformation deploy --template-file templates/cactus-agent-role.yaml --stack-name cactus-agent \
  --capabilities CAPABILITY_NAMED_IAM --parameter-overrides PermissionSetName=<PermissionSet>
  # or: TrustedPrincipalArn='arn:aws:iam::<account>:role/<role>'
```

**Without CloudFormation**, from [examples/manual-role](../examples/manual-role/): replace `<ACCOUNT_ID>` and `<PERMISSION_SET>` in `trust-policy.json` (for an IAM role or user, its ARN in both `aws:PrincipalArn` lines) and `<ACCOUNT_ID>` in `deny-privilege-escalation.json`, then:

```bash
BOUNDARY=arn:aws:iam::aws:policy/PowerUserAccess    # the most a session can do
aws iam create-role --role-name CactusAgentRole --max-session-duration 3600 \
  --assume-role-policy-document file://examples/manual-role/trust-policy.json \
  --permissions-boundary "$BOUNDARY"
aws iam attach-role-policy --role-name CactusAgentRole --policy-arn "$BOUNDARY"
aws iam create-policy --policy-name CactusAgentRole-DenyPrivilegeEscalation \
  --policy-document file://examples/manual-role/deny-privilege-escalation.json
aws iam attach-role-policy --role-name CactusAgentRole \
  --policy-arn arn:aws:iam::<ACCOUNT_ID>:policy/CactusAgentRole-DenyPrivilegeEscalation
```

> **Warning** Keep the boundary and the deny policy: they stop a session from widening or changing the role or its policies, or hopping to another. A role deployed before the current denies (changes to the role or its policies' versions, `sts:AssumeRoot`) gets them at your next `cactus setup`; until then, each session carries the role-assumption deny itself.

### Removing

- **A role**: first delete its `CactusRevokedSessions` inline policy, if any (revocations add it; CloudFormation cannot delete a role with a policy it does not manage). Cactus removes it at the first start after its entries expire.
- **The Athena stack** keeps its results bucket (`cactus-athena-results-<account>-<region>`): empty and delete it yourself.

## How it works

Why it is built this way: [AWS access](design/overview.md#aws-access).
