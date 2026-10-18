# Setting up AWS

Cactus needs one IAM role in every account the agent works in. The role's policy is the **ceiling**: the most any session can do in that account, whatever it asks for. `cactus setup` deploys it, shows the plan first, and deploys nothing until you answer `y`. Running it again applies your changes; after a failed first deployment, it deletes the failed stack and starts over.

## One account

```bash
cactus setup -p my-sandbox=poweruser                          # CactusAgentRole, PowerUserAccess ceiling
cactus setup -p my-sandbox=./ceiling.json                     # your own JSON policy as the ceiling
cactus setup -p my-sandbox:CactusReadOnly=readonly            # a role with another name (or -r CactusReadOnly)
cactus setup -p my-sandbox=poweruser -t Developers            # trusted by another permission set
```

- **The ceiling is always named**: `readonly`, `poweruser`, `viewonly`, `admin`, `securityaudit`, an AWS managed policy name (`AWSLambda_FullAccess`, `job-function/NetworkAdministrator`), an ARN, or a JSON file of at most 4,096 characters (created as the managed policy `<role>-Ceiling`). It is also the role's permissions boundary. Sessions pick their own policy inside it ([Session policies](session-policies.md)).
- **Who may use the role**: by default the deploying profile's **permission set** (what IAM Identity Center gives you in an account), or its own IAM role or user. `-t 'arn:aws:iam::*:role/Dev*'` trusts IAM roles instead, of the role's own account only.

## An organization

From the management account, one StackSet per ceiling deploys the role to every account of the organizational units (OUs) you name, and to accounts that join them later:

```bash
cactus setup -m org-management -o ou-abcd-dev00000=poweruser -o ou-abcd-prod0000=readonly
cactus setup -m org-management -o r-abcd=readonly -a org-logging=my-org-cloudtrail-logs --org acme
```

- **Role names**: with one ceiling, `CactusAgentRole`, and the client needs no setting. With several, each role is named after its policy (`CactusPowerUserAccess`, `CactusReadOnlyAccess`); OUs with the same policy share one role and one StackSet.
- **The management account** never gets a StackSet's role: use `-p` (or `target: account`) there.
- **`-a`** adds [the Athena table](#the-athena-table), if you can read the organization trail's bucket. **`--org`** writes the [client settings](#client-settings). Team roles, single accounts of an OU, source identity and `profiles:` (a `roles:` mapping by profile glob) need a setup file.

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

Edit the file and run setup again to change a role or add an OU; OUs removed from it are reported and left alone. Every key: [Setup file reference](#setup-file-reference).

### Examples

Commented in the files: [developer.yaml](../examples/setup/developer.yaml) (one account, `PowerUserAccess`), [teams.yaml](../examples/setup/teams.yaml) (one role per team's permission set, only in its `accounts`), and [environments.yaml](../examples/setup/environments.yaml), where everyone uses `Developers` and the OU decides the ceiling:

| OU | Role | Ceiling | Profiles (client side) |
|---|---|---|---|
| dev | `CactusDevPowerUser` | `PowerUserAccess` | `dev-*` |
| preprod | `CactusPreprodReadOnly` | `ReadOnlyAccess` | `preprod-*` |
| prod | `CactusProdViewOnly` | `job-function/ViewOnlyAccess`, source identity required | `prod-*` |

![One role per environment OU, deployed with StackSets from the management account](images/cactus-environments.png)

![One role per team, in the foundation accounts where each team works](images/cactus-teams.png)

*The diagrams are pages of [images/cactus-architecture.drawio](images/cactus-architecture.drawio).*

### Client settings

`--org <name>` (or `client.org`) writes `~/.cactus/orgs/<name>.yaml`, never over an existing one. It holds the Athena table and `role_name`. With several roles, it holds a `roles:` mapping from their `profiles:`, or a comment listing them for you to map. It holds no session policies. Use it with `--org <name>` or in **Settings** ([Settings per organization](cli.md#settings-per-organization)). If you deployed another way and the role is not `CactusAgentRole`, set its name yourself (*Settings › AWS access*):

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
- **The deployer's policy**: [cactus-stacksets-deployer-policy.json](../examples/identity-center/cactus-stacksets-deployer-policy.json) (StackSets `cactus-*`, a few Organizations reads). No IAM permission, not even `iam:PassRole`: service-managed StackSets create the roles. So it can create IAM resources in every account: **give it to administrators only**.

**A single account's stack, or the Athena stack**: an administrator (IAM roles and policies; for Athena, also S3, Glue, Athena).

**The people who run sessions** get the trusted permission set in every target account, with the inline policy [cactus-user-policy.json](../examples/identity-center/cactus-user-policy.json) (attached, for principals trusted by ARN):

| Actions | Used for |
|---|---|
| `sts:AssumeRole`, `sts:SetSourceIdentity` on `role/Cactus*` | Starting a session under your user name |
| `iam:GetRolePolicy`, `iam:PutRolePolicy`, `iam:DeleteRolePolicy` on `role/Cactus*` | [Revoking credentials](permission-requests.md); without them, issued credentials stay valid until they expire |
| `iam:SimulatePrincipalPolicy` on `role/Cactus*`, `iam:GetPolicy`, `iam:GetPolicyVersion` | The [escalation guard](session-policies.md) |
| `iam:GetPolicy`, `iam:ListPolicies`, `access-analyzer:ValidatePolicy` | Resolving policy names; checking requests |
| `cloudtrail:LookupEvents` | Reports and live monitoring without Athena |
| `pricing:GetProducts` | Optional: prices for an [AWS budget](reports.md#session-budget) (else public EC2 prices and the model's estimate) |

Keep the `Cactus` name prefix, or edit the policy. Name profiles so one glob covers each role's accounts (`dev-shop`, `dev-crm` for `dev-*`) and map the globs in `roles:` ([several accounts](cli.md#working-with-several-accounts)).

**Reports from the log archive account**: the permission set of `logging_account.profile`, assigned there only, needs the policy the Athena stack creates, `<stack name>-reader` (default `cactus-athena-audit-reader`).

## Remote sessions, the role way

`--remote PROFILE=ROLE` (in a file, `remote:`) first deploys the [remote instances'](remote.md) role (default `CactusRemoteHost`), then cactus roles trusting it for sessions named `session-*` with a source identity. Roles deployed before: `cactus setup remote --remote PROFILE=ROLE --roles-in <deploying profile>` updates their trust, after asking. With a role ARN instead, nothing is deployed for the instances: the cactus roles only trust that existing role. No role at all: [not recommended](cli.md#without-the-cactus-role).

## Reference

### Setup options

| Option | Meaning |
|---|---|
| `-p`, `--permission PROFILE[:ROLE]=POLICY` | One stack in that account; `:ROLE` as `-r` |
| `-m`, `--management PROFILE` | StackSets, from the management or delegated administrator account |
| `-o`, `--ou OU=POLICY` | An OU (`ou-…`, or the root `r-…`) and its ceiling. Repeatable |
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
| `roles[].policy` | this or `policy_file` | The ceiling: a managed policy name or ARN | `RolePolicyArn` (`PowerUserAccess`) |
| `roles[].policy_file` | this or `policy` | The ceiling as JSON (≤ 4,096 characters), relative to the file; created as `<name>-Ceiling` | `CeilingPolicyDocument` |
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

Reports then see every account, region and data event. [templates/cactus-athena-audit.yaml](../templates/cactus-athena-audit.yaml), in the log archive account, holds a Glue database and CloudTrail table over the organization trail, an Athena workgroup, a results bucket whose objects expire after a week, and the `-reader` policy. The trail and its bucket must exist already ([Reports and monitoring](reports.md)).

## Deploying from the AWS console

**A StackSet**, in the management account (trusted access on): *CloudFormation › StackSets › Create StackSet* with [templates/cactus-agent-role.yaml](../templates/cactus-agent-role.yaml), service-managed permissions, `CAPABILITY_NAMED_IAM`, the parameters in the [Setup file reference](#setup-file-reference)'s last column, the OUs with automatic deployment, and exactly one region (IAM is global: a second collides on the role name). One StackSet per policy; the same screen updates it.

**A single account, from the CLI:**

```bash
aws cloudformation deploy --template-file templates/cactus-agent-role.yaml --stack-name cactus-agent \
  --capabilities CAPABILITY_NAMED_IAM --parameter-overrides PermissionSetName=<PermissionSet>
  # or: TrustedPrincipalArn='arn:aws:iam::<account>:role/<role>'
```

**Without CloudFormation**, from [examples/manual-role](../examples/manual-role/): replace `<ACCOUNT_ID>` and `<PERMISSION_SET>` in `trust-policy.json` (for an IAM role or user, its ARN in both `aws:PrincipalArn` lines) and `<ACCOUNT_ID>` in `deny-privilege-escalation.json`, then:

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

**Keep the boundary and the deny policy**: they stop a session from widening or changing the role or its policies, or hopping to another. A role deployed before the current denies (changes to the role or to its policies' versions, `sts:AssumeRoot`) gets them at your next `cactus setup`. Until then, each session carries the role-assumption deny itself.

### Removing

- **A role**: first delete its `CactusRevokedSessions` inline policy, if any. Revocations add it, and CloudFormation cannot delete a role with a policy it does not manage. Cactus removes it at the first start after its entries expire.
- **The Athena stack** keeps its results bucket (`cactus-athena-results-<account>-<region>`): empty and delete it yourself.

## How it works

Why it is built this way: [AWS access](design/overview.md#aws-access).
