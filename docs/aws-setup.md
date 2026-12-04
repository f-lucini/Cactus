# Setting up AWS

Nothing has to be deployed for a session. The agent gets **your own credentials, scoped down** on your computer with [`sts:GetScopedCredentials`](https://docs.aws.amazon.com/STS/latest/APIReference/API_GetScopedCredentials.html): your AWS sign-in's identity, narrowed by the session's [policy](session-policies.md) and Cactus's guards, for half an hour at a time. Your own permissions in each account are the ceiling: a session can never do more than you can.

**Instead, you can set up a role** for some profiles or all: deploy the **cactus role** in their accounts and name it in the configuration, and the agent works as that role, with the same policies and guards ([A cactus role](#a-cactus-role)). It gives what scoped credentials cannot: a ceiling set by whoever deploys it, revocation of one session, and an identity of the agent's own in CloudTrail ([the differences](#scoped-or-a-role)).

<!-- cards -->
- 🪪 [Your permissions](#your-permissions): what your permission set needs.
- 🔍 [The Athena table](#the-athena-table): reports over the organization trail, every account and region.
- 🧭 [Scoped or a role](#scoped-or-a-role): where they differ, and when a role is the answer.
- 🎭 [A cactus role](#a-cactus-role): deploying it and naming it in the configuration.
- 🔐 [AWS Credential Daemon](#aws-credential-daemon): your profiles' credentials sealed by credsd, served to Cactus.

## Your permissions

Use your usual profiles: an IAM Identity Center permission set (`aws sso login`), a profile with a `role_arn`, one served by [AWS Credential Daemon](#aws-credential-daemon), or any profile whose credentials expire. An IAM user's access keys never reach the container: Cactus scopes a session token of them instead (`sts:GetSessionToken`, 12 hours, renewed). A session token obtained without MFA cannot call IAM, so neither can the agent (a [remote session](remote.md)'s named policies are read on your computer, with the keys).

Your permission set needs, in every account a session works in, the actions of [cactus-user-policy.json](../examples/identity-center/cactus-user-policy.json). `AdministratorAccess` has them all; `PowerUserAccess` has no IAM actions, so with it only `readonly` and inline files work as session policies (a named policy needs the IAM reads below):

| Actions | Used for |
|---|---|
| `sts:GetScopedCredentials` | Every session: the agent's credentials. Without it a start stops with *sts:GetScopedCredentials was refused* |
| `iam:GetPolicy`, `iam:GetPolicyVersion`, `iam:ListPolicies` | A [named policy](session-policies.md) other than `readonly`: its document is read and copied into the session's |
| `access-analyzer:ValidatePolicy` | Checking [permission requests](permission-requests.md), when enabled |
| `cloudtrail:LookupEvents` | Reports and live monitoring without Athena |
| `pricing:GetProducts` | Optional: prices for an [AWS budget](budget.md) (else public EC2 prices and the model's estimate) |

An SCP or a resource policy can deny `sts:GetScopedCredentials` (its only condition key is `sts:DurationSeconds`): Cactus asks for at most 1,800 seconds, so an SCP capping it lower stops every session.

GetScopedCredentials is called on STS's **regional** endpoint of each profile's region (for a profile with none, its SSO sign-in's region, else `us-east-1`): the global endpoint refuses it.

## The Athena table

Optional. Reports then see every account, region and data event in one query over the organization trail, instead of CloudTrail's LookupEvents in each account. [templates/cactus-athena-audit.yaml](../templates/cactus-athena-audit.yaml), in the log archive account, creates a Glue table over the existing organization trail, an Athena workgroup, a results bucket (a week's expiry) and the `-reader` policy ([Reports and monitoring](reports.md)).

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

Where Lake Formation governs new databases (Control Tower and Security Lake set it up so), IAM alone cannot read a new table. `cactus setup` detects it and hands this database and table back to IAM access control (`LakeFormationIamAccess`), so the `-reader` policy decides; nothing else in the catalog changes. Deploying the stack by hand there, pass `LakeFormationIamAccess=true`. A scan that fails with *not authorized to access requested resources* means the same.

The stack keeps its results bucket (`cactus-athena-results-<account>-<region>`) when deleted: empty and delete it yourself.

The table reads the regions listed in it (every commercial one at your version's release). An update never changes the table: when a release does, the update says so, and `cactus setup` again brings it up to date; until then a scan names the regions the table reads none of. Each query reads the logs of the session's accounts for the days it covers, every region; live monitoring repeats it each window.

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

## Scoped or a role

Only where they differ; everything else (requests, guards, sign-in, reports, the Web UI) works the same, but for the guards' room.

| | Scoped credentials (default) | A cactus role |
|---|---|---|
| **Setup** | None | The role deployed in each account |
| **Ceiling** | Your permissions, or a narrower `ceiling:` you set | The role's policy, set by whoever deploys it |
| **Revoking one session** | Not in AWS: the files are withdrawn at once, a copy works until it expires (30 minutes at most) | Revoked in IAM at once, your other sessions untouched |
| **The agent in CloudTrail** | Your identity: told apart by the access keys Cactus issued, which the report follows | A role session of its own, `session-<id>`, with you as source identity |
| **Named policies** | Copied into 2,048 characters: AWS's `ReadOnlyAccess` never fits, hence [Cactus's own](session-policies.md#cactuss-own-policies) | Up to ten by ARN, any size |
| **Services** | All but a few (MemoryDB, AWS Quick, CloudSearch, older Neptune and some OpenSearch releases) | All |
| **Room for the guards** | Two layers of their own, then the session layer's room: the [deletion guard](session-policies.md#deletion-guard)'s extra services only as far as those two layers have room | The inline policy, shared with your grants, then extra layers: the deletion guard always covers [its extra services](session-policies.md#deletion-guard). Guards moved to extra layers bring the scoped credentials' service limits |
| **IAM user profiles** | No IAM calls without MFA | IAM as the role allows |

AWS facts here come from the [GetScopedCredentials guide](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_credentials_temp_control-access_getscopedcredentials.html): check them there before relying on them.

## A cactus role

Optional, per profile. The agent works as an IAM role of the profile's account, assumed on your computer with your credentials (`sts:AssumeRole`), with the session policy and with you as source identity. Use it where the [table above](#scoped-or-a-role) says a role is the answer.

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

In the Web UI: **Settings › AWS access › Cactus role**, or for one session the start panel's **Credentials** (*Role*), per profile or for all.

**One profile per role** in a session: two profiles that resolve to the same role (two regions of one account, say) are refused at start and in a change while running, since they would be one role session and revoking one would revoke the other. Keep one, or put the other on scoped credentials (`roles: {name: null}`); the agent can still name any region with `--region`.

**Your permissions**, besides the [usual ones](#your-permissions): [cactus-role-user-policy.json](../examples/identity-center/cactus-role-user-policy.json), `sts:AssumeRole` and `sts:SetSourceIdentity` on the role, and `iam:GetRolePolicy`, `iam:PutRolePolicy`, `iam:DeleteRolePolicy` on it for revocation. A revocation writes a deny for that one session into the role's inline policy `RevokedSessions`; each start removes the entries that can no longer match. Without the IAM actions a revocation still withdraws the files, and says that a copy stays valid until it expires (30 minutes at most).

If AWS refuses `sts:SetSourceIdentity` (a trust policy of your own grants it in a statement conditioned on `sts:RoleSessionName`, which is absent when AWS checks that action), the session starts without a source identity and the report names you from the `AssumeRole` event.

### Other roles (not recommended)

A session can also work as a role you already have, with no template deployed: the role a profile switches to (`role_arn`), or a role of the profile's account assumed from another profile. The session policy and the guards apply as usual. Not recommended, because such a role lacks what the template adds: no permissions boundary, so its own permissions are the only ceiling; no trust tied to the session's name and your identity, so CloudTrail cannot name you as surely; and revocation works only if the role may change its own policies.

```yaml
roles:
  "admin-*": own                       # the role_arn the profile itself switches to, assumed from its
                                       # source_profile with the session policy (no mfa_serial)
  "acme-*": {role: OrganizationAccountAccessRole, source: acme-management}
                                       # a role of the profile's account (its role_arn's or
                                       # sso_account_id), assumed from another profile
```

For one session: `-n` (every profile with a `role_arn` its own role, the others scoped), `-p PROFILE/n` (that profile's own role), `-p PROFILE:ROLE/n@SOURCE` (`ROLE` of the profile's account, from `SOURCE`); `-p PROFILE:ROLE` alone names a cactus role for that profile. Named policies are best given by ARN there (a name is looked up with the source profile's IAM). Revocation works when the role may change its own inline policies (as `OrganizationAccountAccessRole` can): Cactus assumes it without the session policy, under another session name, to write the deny.

## AWS Credential Daemon

[AWS Credential Daemon](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-credsd-install.html) (credsd, in preview) keeps your sign-in sealed on your computer and serves short sessions to whatever asks. Cactus supports it but does not install it, and without it nothing changes: install it with its guide if you want it. A profile whose `credential_process` runs `creds get` works with Cactus like any other:

```ini
[profile work]
credential_process = /usr/local/bin/creds get --credential work --format credential-process
region = eu-west-1
```

At the start Cactus reads the credential's boundary (`creds boundary show`) and says how many layers it uses:

```
[work] AWS Credential Daemon credential work (a boundary): 1 + 1 of 3 scoped layers
```

- **Sources.** Any of its AWS ones: IAM Identity Center (`aws-idc-sso`), `aws login`, an IAM user's keys (`aws-iam-user`, served as `sts:GetSessionToken` sessions), IAM Roles Anywhere, web identity. It helps most where a secret would otherwise sit in a file in clear: an IAM user's keys in `~/.aws/credentials`, a Roles Anywhere private key on disk, an IAM Identity Center refresh token in `~/.aws/sso/cache`. Only `creds import aws-profiles` is limited to access-key profiles; the others are created with `creds bootstrap`.
- **Layers.** STS takes three scoped layers per session. A credsd boundary is one, a `--policy` in the command another; Cactus keeps its guards to what is left, and the start stops if they cannot fit (lower a guard, or drop the `--policy`). On a [cactus role](#a-cactus-role) none of the daemon's layers count: the role's session is a new one.
- **The boundary and a `--policy` must allow what Cactus calls**: `sts:GetScopedCredentials`, or `sts:AssumeRole` for a cactus role. Otherwise the start stops and says which refuses it: add the action with `creds boundary set`, or to the command's `--policy`.
- **Short sessions.** An `aws login` credential is served 15 minutes at a time: the session's credentials end with it and are renewed halfway through their life, not every few seconds.
- **The sign-in.** While a session runs, Cactus asks the daemon how each sign-in stands (`creds list`, every five minutes) and tells you, in the terminal and as a notification, when it has ended or is about to, with the command to run: `creds login --credential work`. The Web UI's *Sign in* button is for IAM Identity Center profiles only.

The daemon's socket gives whoever reaches it every credential it holds, so no workspace or [read-only folder](container.md) may be, hold or sit in its directories (`/run/credsd`, `/var/lib/credsd`, `~/.local/share/credsd`, `~/.credsd`, macOS's `Application Support/credsd`, `CREDSD_DATA_DIR`, `CREDSD_CONFIG_DIR`), or hold the socket that `CREDSD_SOCKET` names: the start stops. The container never gets `creds` or a credsd profile: its AWS config is the session's own.

On Linux, install the daemon as the system service its guide describes (`sudo credsd install`): it then runs as an account of its own, and the key that seals your credentials is not readable by your user. WSL gives Linux no TPM, so there the backend is `file`: the key is protected by file permissions only, which makes the system service's own account all the more worth having.

*How it works and why:* [AWS access](design/overview.md#aws-access).
