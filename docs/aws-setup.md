# Setting up AWS

Nothing has to be deployed for a session. The agent gets **your own credentials, scoped down** on your computer with [`sts:GetScopedCredentials`](https://docs.aws.amazon.com/STS/latest/APIReference/API_GetScopedCredentials.html): the same identity as your AWS sign-in, narrowed by the session's [policy](session-policies.md) and Cactus's guards, for half an hour at a time. Your own permissions in each account are the ceiling: a session can never do more than you can.

<!-- cards -->
- 🪪 [Your permissions](#your-permissions): what your permission set needs.
- 🔍 [The Athena table](#the-athena-table): reports over the organization trail, every account and region.
- 🧭 [Limits to know](#limits-to-know): what scoped credentials cannot do.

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

What scoped credentials give, and what they do not, so nothing surprises you:

- **Your identity, not one of the agent's own.** In CloudTrail the agent's calls carry your principal (your Identity Center session), as your own work does. Cactus records every key it issues and finds the session's events by key, and the `GetScopedCredentials` event that issued them names you ([Reports](reports.md)). An alert keyed on a principal cannot tell the agent from you.
- **No revocation before expiry.** STS cannot cancel scoped credentials apart from your own session. Taking a grant back or revoking the session removes the credentials from the container at once, but a copy someone took keeps working until it expires: at most 30 minutes, which Cactus says each time.
- **Your permissions are the ceiling.** There is no boundary below them: with an administrator permission set, the session policy and the [guards](session-policies.md#escalation-guard) are the only limit.
- **2,048 characters of session policy, inline only.** A managed policy is read and copied in; AWS's `ReadOnlyAccess` (about 100,000 characters), `ViewOnlyAccess` and `SecurityAudit` can never fit: `readonly` is Cactus's compact read-only policy instead ([Session policies](session-policies.md)).
- **A few services refuse scoped credentials**, per AWS: Amazon MemoryDB, AWS Quick, Amazon CloudSearch, Neptune before 1.2.0.0 and some OpenSearch versions.

## How it works

Why it is built this way: [AWS access](design/overview.md#aws-access).
