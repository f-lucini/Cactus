# Setting up AWS

Nothing has to be deployed for a session. The agent gets **your own credentials, scoped down** on your computer with [`sts:GetScopedCredentials`](https://docs.aws.amazon.com/STS/latest/APIReference/API_GetScopedCredentials.html): the same identity as your AWS sign-in, narrowed by the session's [policy](session-policies.md) and Cactus's guards, for half an hour at a time. Your own permissions in each account are the ceiling: a session can never do more than you can.

Where that is not enough, an optional **cactus role** can be deployed and named for some profiles or all: the agent then works as that role instead ([A cactus role](#a-cactus-role)).

<!-- cards -->
- 🪪 [Your permissions](#your-permissions): what your permission set needs.
- 🔍 [The Athena table](#the-athena-table): reports over the organization trail, every account and region.
- 🧭 [Limits to know](#limits-to-know): what scoped credentials cannot do, what to do instead, and when a role is the answer.
- 🎭 [A cactus role](#a-cactus-role): deploying it and naming it in the configuration.

## Your permissions

The profiles you start sessions with are your usual ones: an IAM Identity Center permission set (`aws sso login`), or a profile with a `role_arn`, or any profile whose credentials expire. An IAM user's access keys never reach the container: Cactus scopes a session token of them instead (`sts:GetSessionToken`, 12 hours, renewed), and a session token obtained without MFA cannot call IAM, so in such a session neither can the agent (a [remote session](remote.md)'s named policies are read on your computer, with the keys).

Your permission set needs, in every account a session works in, the actions of [cactus-user-policy.json](../examples/identity-center/cactus-user-policy.json). An `AdministratorAccess` permission set has them all; `PowerUserAccess` has no IAM actions, so with it only `readonly` and inline files work as session policies (a named policy needs the IAM reads below):

| Actions | Used for |
|---|---|
| `sts:GetScopedCredentials` | Every session: the agent's credentials. Without it a start stops with *sts:GetScopedCredentials was refused* |
| `iam:GetPolicy`, `iam:GetPolicyVersion`, `iam:ListPolicies` | A [named policy](session-policies.md) other than `readonly`: its document is read and copied into the session's |
| `access-analyzer:ValidatePolicy` | Checking [permission requests](permission-requests.md), when enabled |
| `cloudtrail:LookupEvents` | Reports and live monitoring without Athena |
| `pricing:GetProducts` | Optional: prices for an [AWS budget](budget.md) (else public EC2 prices and the model's estimate) |

An SCP or a resource policy can deny `sts:GetScopedCredentials` (its only condition key is `sts:DurationSeconds`): Cactus asks for at most 1,800 seconds, so an SCP capping it lower stops every session.

GetScopedCredentials is called on STS's **regional** endpoint of each profile's region (`us-east-1` for a profile with none): the global endpoint refuses it.

## The Athena table

Optional. Reports then see every account, region and data event in one query over the organization trail, instead of CloudTrail's LookupEvents in each account. [templates/cactus-athena-audit.yaml](../templates/cactus-athena-audit.yaml), in the log archive account: a Glue table over the existing organization trail, an Athena workgroup, a results bucket (a week's expiry) and the `-reader` policy ([Reports and monitoring](reports.md)).

```bash
cactus setup -a org-logging=my-org-cloudtrail-logs --org acme   # the organization id is read from the profile
cactus setup examples/setup/athena.yaml --dry-run                  # the same from a file: the plan, nothing deployed
```

`cactus setup` shows its plan and deploys on `y`; run it again to apply changes (a failed first deployment is deleted and retried). `--org <name>` (or `client.org` in the file) writes `~/.cactus/orgs/<name>.yaml`, never over an existing one: the logging account, to select in **Settings** ([Settings per organization](cli.md#settings-per-organization)). Deployed another way? Set it yourself:

```yaml
logging_account:
  profile: org-logging
  athena: {enabled: true}        # and its database, table and workgroup if you renamed them
```

Deploying it needs an administrator of the log archive account (S3, Glue, Athena). Reading it: `logging_account.profile`'s permission set, assigned there only, needs the stack's `<stack name>-reader` policy (default `cactus-athena-audit-reader`).

Where Lake Formation governs new databases (Control Tower and Security Lake set it up so), IAM alone cannot read a new table: only whoever created it could. `cactus setup` reads the account's Lake Formation settings and then hands this database and table back to IAM access control (`LakeFormationIamAccess`), so the `-reader` policy decides, as elsewhere; nothing else in the catalog changes. Deploying the stack by hand there, pass `LakeFormationIamAccess=true`. A scan that fails with *not authorized to access requested resources* says the same.

The stack keeps its results bucket (`cactus-athena-results-<account>-<region>`) when deleted: empty and delete it yourself.

### Setup options

| Option | Meaning |
|---|---|
| `-a`, `--athena PROFILE=BUCKET` | The Athena table, in the log archive account of PROFILE |
| `--region REGION` | The stack's region (default: the profile's, or setup asks) |
| `--org NAME` | Write the client settings to `~/.cactus/orgs/NAME.yaml` |
| `--profile PROFILE` | The deploying profile, over a setup file's |
| `-c`, `--config PATH` | The configuration, for `orgs_dir` |
| `--dry-run`, `-y`/`--yes` | Plan only; deploy without asking |

A setup file has `profile`, `region`, `athena` (`profile`, `cloudtrail_bucket`, `organization_id`; optional `region`, `cloudtrail_prefix`, `kms_key_arn`, `database`, `table`, `workgroup`, `stack_name`) and `client.org`: [examples/setup/athena.yaml](../examples/setup/athena.yaml). `cactus setup remote` options: [Using the terminal](cli.md#setting-up-aws).

## Limits to know

What scoped credentials give with nothing deployed, and what only a [cactus role](#a-cactus-role) gives. Facts about AWS here come from AWS's [GetScopedCredentials reference](https://docs.aws.amazon.com/STS/latest/APIReference/API_GetScopedCredentials.html), its [IAM guide](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_credentials_temp_control-access_getscopedcredentials.html) and [launch post](https://aws.amazon.com/blogs/security/scope-down-permissions-of-existing-sessions-using-aws-sts-getscopedcredentials/) (November 2026): check them there before relying on them.

| | Scoped credentials (default, nothing to set up) | A cactus role (deployed per account) |
|---|---|---|
| **Ceiling** | Yes, set by you: `ceiling:` (a named policy or a JSON file) is a layer of its own, and layers intersect, so no session policy or grant goes past it. Under it, your own permissions | Yes, set by whoever deploys the role (its policy and boundary), whatever your own permissions or configuration |
| **Revocation of one session** | **No.** Scoped credentials share your session's issue time (`aws:TokenIssueTime`), so nothing revokes them apart from your own session. Taking access back withdraws them from the container at once; a copy someone took works until it expires: 30 minutes at most, which Cactus says | Yes: revoked in IAM at once (Revoke in the Web UI, a grant taken back, the budget's `enforce`, `/revoke` on the phone), your own session and other sessions untouched |
| **Telling the agent from you in CloudTrail** | **By access key only.** The credentials keep your principal ARN, role session name, session tags and source identity, and none can be added or changed (no session id, tag or name of their own); the issuing event's description, `cactus <session id>`, is written by the caller. Cactus records every key it issues, and the report follows each key from the `GetScopedCredentials` event that issued it (`responseElements.credentials.accessKeyId`) to the calls made with it (`userIdentity.accessKeyId`), as AWS's post describes ([Reports](reports.md)). The agent cannot mint a key of its own to step outside that: its credentials are denied `sts:GetScopedCredentials`, `AssumeRole` and, with the escalation guard, IAM access keys. An alert keyed on a principal cannot tell them apart | By principal: each session is its own role session, `assumed-role/<role>/session-<id>`, with you as source identity |
| **Policy size** | Three layers of 2,048 characters, inline only: a named policy is read and copied in, so AWS's `ReadOnlyAccess`, `ViewOnlyAccess` and `SecurityAudit` never fit. `readonly` and `viewonly`, Cactus's compact policies, and tight statements ([iam-policy-autopilot](session-policies.md) with `--max-policy-size 2048`) fit; the guards' denies fit beside them in every combination ([Size limits](session-policies.md#size-limits)) | Named policies by ARN, up to ten, of any size (`readonly` and `viewonly` are AWS's `ReadOnlyAccess` and `ViewOnlyAccess` there); your file and the grants share the inline 2,048 characters with the guards, which are scoped onto the role's session when they do not fit (the services in the next row then refuse it) |
| **Services** | All but a few: Amazon MemoryDB, AWS Quick, Amazon CloudSearch, Neptune before 1.2.0.0 and some OpenSearch software releases refuse them (a newer Neptune engine or OpenSearch release works) | All |
| **Your sign-in** | Renewed every 15 minutes, never past your own credentials. Half an hour before your SSO login ends, the terminal, the Web UI and the VS Code extension say so, with **Sign in**: `aws sso login` runs on your computer and the session renews as soon as you approve it. Unsigned, the credentials lapse with yours | The same: AssumeRole needs your sign-in; each issue lasts 30 minutes |
| **IAM user profiles** | Scoped from a session token of the keys: without MFA it cannot call IAM, so neither can the agent | The role is assumed with the keys: the role's permissions apply, IAM included |
| **Deleting resources** | `destructive_guard` ([Session policies](session-policies.md#deleting-resources)) | The same |

## A cactus role

Optional, per profile. The agent works as an IAM role of the profile's account, assumed on your computer with your credentials (`sts:AssumeRole`), with the session policy and with you as source identity. Use it where the [table above](#limits-to-know) says a role is the answer; everything else (requests, guards, reports, the Web UI) works the same.

**Deploy** [templates/cactus-agent-role.yaml](../templates/cactus-agent-role.yaml) in each account where sessions should use it. IAM is global: one region is enough. In one account:

```bash
aws cloudformation deploy --profile acme-dev --region eu-west-1 \
  --template-file templates/cactus-agent-role.yaml --stack-name cactus-agent-role \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides PermissionSetName=Developer RolePolicyArn=arn:aws:iam::aws:policy/PowerUserAccess
```

In many accounts, from the management (or a delegated administrator) account, as a service-managed StackSet on organizational units:

```bash
aws cloudformation create-stack-set --stack-set-name cactus-agent-role \
  --template-body file://templates/cactus-agent-role.yaml --capabilities CAPABILITY_NAMED_IAM \
  --permission-model SERVICE_MANAGED --auto-deployment Enabled=true,RetainStacksOnAccountRemoval=false \
  --parameters ParameterKey=PermissionSetName,ParameterValue=Developer
aws cloudformation create-stack-instances --stack-set-name cactus-agent-role \
  --deployment-targets OrganizationalUnitIds=ou-abcd-11111111 --regions eu-west-1
```

| Parameter | Meaning |
|---|---|
| `RoleName` | The role's name (default `CactusAgentRole`): what `role_name` names |
| `PermissionSetName` | The Identity Center permission set whose users may assume it (`AWSReservedSSO_<name>_*`) |
| `TrustedPrincipalArn` | Instead: an IAM role or user ARN (`*` allowed) of the account, for callers that are not Identity Center sessions |
| `RolePolicyArn` | The ceiling: an AWS managed policy (default `PowerUserAccess`) or a customer managed one of that account; also the role's permissions boundary |
| `BindSourceIdentityToCaller`, `RequireSourceIdentity` | The source identity must be the caller's own user name (default on); and a session cannot exist without one (default off) |

**Name it** in the configuration, for every profile or per profile glob (the first match wins; `null` keeps a profile on scoped credentials), or for one session with `-s`:

```yaml
role_name: CactusAgentRole
roles:
  "prod-*": CactusProdRole
  sandbox: null
```

```bash
cactus start -r CactusAgentRole .        # or -s role_name=CactusAgentRole
```

In the Web UI: **Settings › AWS access › Cactus role**, or the start panel's **Cactus role** for one session.

**Your permissions**, besides the [usual ones](#your-permissions): [cactus-role-user-policy.json](../examples/identity-center/cactus-role-user-policy.json), `sts:AssumeRole` and `sts:SetSourceIdentity` on the role, and `iam:GetRolePolicy`, `iam:PutRolePolicy`, `iam:DeleteRolePolicy` on it for revocation. A revocation writes a deny for that one session into the role's inline policy `CactusRevokedSessions`; each start tidies away the entries that can no longer match. Without the IAM actions a revocation still withdraws the files, and says that a copy stays valid until it expires (30 minutes at most).

If AWS refuses `sts:SetSourceIdentity` (a trust policy of your own that grants it in a statement conditioned on `sts:RoleSessionName`, which is absent when AWS checks that action), the session starts without a source identity and the report names you from the `AssumeRole` event instead.

### Other roles (not recommended)

For information: two ways from earlier versions still work, for a role that is not a cactus role. Neither has the template's boundary, its denies or its trust on session names and source identity: the role's own permissions are the only ceiling. Prefer scoped credentials or a cactus role.

```yaml
roles:
  "admin-*": own                       # the role_arn the profile itself switches to, assumed from its
                                       # source_profile with the session policy (no mfa_serial)
  "acme-*": {role: OrganizationAccountAccessRole, source: acme-management}
                                       # a role of the profile's account (its role_arn's or
                                       # sso_account_id), assumed from another profile
```

For one session, as earlier versions wrote it: `-n` (every profile with a `role_arn` its own role, the others scoped), `-p PROFILE/n` (that profile's own role), `-p PROFILE:ROLE/n@SOURCE` (`ROLE` of the profile's account, from `SOURCE`); `-p PROFILE:ROLE` alone names a cactus role for that profile. Named policies are best given by ARN there (a name is looked up with the source profile's IAM). Revocation works when the role may change its own inline policies (as `OrganizationAccountAccessRole` can): Cactus assumes it without the session policy, under another session name, to write the deny.

## How it works

Why it is built this way: [AWS access](design/overview.md#aws-access).
