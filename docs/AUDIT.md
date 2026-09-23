# Auditing a session

What the tool can say about a finished session, how firmly it can say it, and
what it costs to know more.

- [Who the session belonged to](#who-the-session-belonged-to)
- [Where the events come from](#where-the-events-come-from)
- [Checking a permission before granting it](#checking-a-permission-before-granting-it)
- [Being told when it matters](#being-told-when-it-matters)
- [Settings per organization](#settings-per-organization)

## Who the session belonged to

A `RoleSessionName` is a free-text parameter chosen by whoever calls
`sts:AssumeRole`. Anyone who can assume the role can put a colleague's name in
it, and CloudTrail will record that name faithfully. So it establishes nothing,
and the tool no longer puts a user name in it:

    claude-<session-id>

The session id is a random token that identifies this session's record on this
host. The `claude-` prefix is kept because deployed roles require
`sts:RoleSessionName` like `claude-*` in their trust policy.

`cactus report` resolves the user from what AWS itself recorded
(`src/cactus/identity.py`), in this order:

1. **`sts:SourceIdentity`** — set on the AssumeRole request and stamped by STS
   on every event of the session. A session cannot set or change its own, and
   it survives further role assumptions. The strongest evidence there is.

   CloudTrail records it in two different places, and both have to be read: the
   events the session goes on to make carry it at
   `userIdentity.sessionContext.sourceIdentity`, while the `AssumeRole` call
   that created the session carries it at `requestParameters.sourceIdentity`.
   The second is only taken as established when that call succeeded — anyone
   may *ask* for any value, but STS applies it only for a principal the trust
   policy allows to set one.
2. **The AssumeRole event that issued the session's access key.** Its
   `userIdentity` is the host principal STS authenticated — the human's
   IAM Identity Center session — and its `responseElements` carry the key the
   session then used. CloudTrail writes both; nothing in the container can
   influence either.
3. **The host's own `meta.json`**, as a cross-check only. It is this tool's
   word, not AWS's, so a disagreement with CloudTrail is reported as an
   *identity conflict* rather than resolved in the host's favour.

The report names the user and how it was established, and says plainly when the
answer is unconfirmed.

### The trust-policy trap that silently disables it

Setting a source identity requires `sts:SetSourceIdentity` in the role's trust
policy. IAM Identity Center does not set one of its own, so it has to be granted
explicitly.

The catch — measured on a real account, not inferred — is **where** it is
granted. This looks correct and does not work:

```yaml
# WRONG: SetSourceIdentity is never actually granted
- Effect: Allow
  Principal: {AWS: 'arn:aws:iam::111122223333:root'}
  Action: [sts:AssumeRole, sts:SetSourceIdentity]
  Condition:
    ArnLike:   {aws:PrincipalArn: 'arn:aws:iam::111122223333:role/aws-reserved/...'}
    StringLike: {sts:RoleSessionName: 'claude-*'}
```

`sts:RoleSessionName` is **not in the request context when AWS authorises
`sts:SetSourceIdentity`** (nor `sts:TagSession`). A `StringLike` on a key that
is not there evaluates to false, so the statement stops granting those two
actions — while it keeps granting `sts:AssumeRole`, for which the key *is*
present. The result is an `AccessDenied` naming `sts:SetSourceIdentity` even
though the action is listed, the principal matches, the identity policy is
`AdministratorAccess` and `SimulatePrincipalPolicy` reports `allowed` (it does
not evaluate trust policies). `SimulateCustomPolicy` with the trust policy as
`--resource-policy` does not help either: it returns `implicitDeny` even for an
unconditional trust policy naming the simulated caller, so only a real
`AssumeRole` can test one.

Measured, on the same role, one condition at a time:

| trust policy condition | `AssumeRole` | `+ SourceIdentity` | `+ session tags` |
|---|---|---|---|
| `sts:RoleSessionName` only | allowed | **denied** | **denied** |
| `aws:PrincipalArn` only | allowed | **allowed** | allowed |

The fix is to split the statement, which is what
[`iam/cactus-agent-role.yaml`](../iam/cactus-agent-role.yaml) does: the session
name stays constrained on `sts:AssumeRole`, and `sts:SetSourceIdentity` gets its
own statement conditioned on the principal (and, by default, on the declared
identity being the caller's own — see
[below](#requiring-one-and-whether-it-can-be-forced-to-be-truthful)).

```yaml
- Sid: AllowAssumeFromSSO
  Action: sts:AssumeRole
  Condition:
    ArnLike:    {aws:PrincipalArn: '...'}
    StringLike: {sts:RoleSessionName: 'claude-*'}
- Sid: AllowSetSourceIdentity
  Action: sts:SetSourceIdentity
  Condition:
    ArnLike: {aws:PrincipalArn: '...'}
```

Where it is still refused, the tool recognises that specific `AccessDenied`,
prints one line, drops the parameter for that profile and carries on; the report
then uses source 2 above, which is just as trustworthy — only less convenient,
since it needs a CloudTrail lookup.

To check where you stand:

```console
$ aws sts assume-role --role-arn arn:aws:iam::<account>:role/CactusAgentRole \
      --role-session-name claude-probe --source-identity "$USER" \
      --query SourceIdentity --output text
```

Note that a trust-policy change takes about **two minutes** to take effect, so a
probe run straight after an edit still measures the old policy.

### Requiring one, and whether it can be forced to be truthful

The trust policy can refuse to create a session that does not declare a source
identity at all — the `RequireSourceIdentity` parameter of the template adds:

```yaml
'Null': {sts:SourceIdentity: 'false'}
```

to the `AssumeRole` statement. With it, a caller that passes no source identity
gets an `AccessDenied`, so no session can exist whose user is known only from
the AssumeRole event. It is off by default: if any principal that needs the role
cannot set one, their sessions stop starting rather than degrading.

Making the declared value *truthful* is a different problem: it needs a trusted
attribute to compare against, and one is there without any extra setup.
`aws:userid` of a role session is `<role unique id>:<session name>`, and for an
IAM Identity Center session the session name is the SSO user name — chosen by
Identity Center, not by the user. `${sts:SourceIdentity}` is an IAM policy
variable, so the `AllowSetSourceIdentity` statement can compare the two. The
`BindSourceIdentityToCaller` parameter of the template (on by default) adds:

```yaml
- Sid: AllowSetSourceIdentity
  Action: sts:SetSourceIdentity
  Condition:
    ArnLike:    {aws:PrincipalArn: '...'}
    StringLike: {aws:userid: '*:${sts:SourceIdentity}'}   # never inside !Sub
```

The value must be a literal string: inside `!Sub`, CloudFormation would try to
resolve `${sts:SourceIdentity}` itself at deploy time.

Measured on a real account (trust policy `AWSReservedSSO_<set>_*` → role, caller
`.../AWSReservedSSO_<set>_<suffix>/jane.doe@example.com`):

| declared `SourceIdentity` | result |
|---|---|
| the caller's own user name (`jane.doe@example.com`) | allowed, stamped on the session |
| a colleague's user name | **denied** (`sts:SetSourceIdentity`) |
| a prefix of the caller's own (`jane.doe`) | **denied** — the match is anchored after the `:` |
| none, with `RequireSourceIdentity` also on | **denied** (`sts:AssumeRole`) |

A refusal names `sts:SetSourceIdentity`, so the tool's usual fallback applies:
the session starts without a source identity and the report uses the AssumeRole
event. Together with `RequireSourceIdentity` there is no fallback — a session
exists only if it declares its user truthfully.

The tool declares the caller's user name only when STS accepts it **unchanged**
(`source_identity_for` in `src/cactus/session.py`). A name longer than 64
characters or with a character STS refuses would have to be rewritten, and a
rewritten name is neither true nor matched by the condition above, so nothing is
declared at all.

Turn `BindSourceIdentityToCaller` off if the role's callers are not Identity
Center sessions (an IAM user's `aws:userid` is just its unique id, with no
`:<user name>`, so every source identity would be refused), or if they arrive
already carrying a source identity from an earlier role assumption.

With attribute-based access control enabled in IAM Identity Center, a directory
attribute could serve the same purpose
(`StringEquals: {sts:SourceIdentity: '${aws:PrincipalTag/userName}'}`), but it
is not needed: on the instance this was tested against, none of
`aws:PrincipalTag/userName`, `Email`, `email` or `UserName` is set.

Even with the binding off, a false declaration is less of a gap than it looks. A
source identity **cannot be changed once set** and propagates through every
further role assumption, and CloudTrail records the real caller on the
AssumeRole event regardless. So a false declaration is both permanent and
contradicted by the record — which is exactly what the report reports as an
*identity conflict*.

## Where the events come from

By default the report calls CloudTrail `LookupEvents` once per member account
and region, for each access key the session was issued. That needs no setup and
works anywhere, but it only reaches back 90 days and cannot filter on anything
but its five indexed attributes.

With a log archive account, the report can instead run **one Athena query**
against the organizational trail's table:

```yaml
logging_account:
  profile: org-logging
  region: eu-west-1
  athena:
    enabled: true
    database: cactus_cloudtrail_db
    table: cloudtrail_logs
    workgroup: cactus-audit
    organization_id: o-abcdefghij
    cloudtrail_bucket: my-org-cloudtrail-logs
```

One query covers every account and region the session touched, and it reaches
as far back as the bucket does. If the query fails, the report falls back to
`LookupEvents` — turning Athena on can never leave you with less than before.

The trail and its bucket are assumed to exist: they belong to the landing zone.
Everything else is deployed by `cactus setup` from the `athena:` section of a
setup file (see [SETUP.md](SETUP.md#the-athena-table)):

```console
$ cactus setup examples/setup/environments.yaml --dry-run   # the plan and the client settings
$ cactus setup examples/setup/environments.yaml
```

which applies `iam/cactus-athena-audit.yaml` with those values as its
parameters and writes the same names into the organization file it creates, so
the deployed names and the queried names cannot drift apart. It creates a Glue database, an external table with **partition projection** (no
crawler, no `ALTER TABLE ADD PARTITION` as days pass), an Athena workgroup and
a results bucket whose objects expire after a week. The table's `useridentity`
struct includes `sourceIdentity`, which is what lets source 1 above work.

`account_id` is an *injected* projected partition, so every query must filter on
it; the tool always does, from the session's own account list. Account ids,
access keys and the session name are checked against strict patterns before they
reach the SQL — some of that comes from a session record an agent could have
influenced.

Per report, either way:

```console
$ cactus report <session-id> --athena true|false
```

### A second opinion

`logging_account.bedrock` runs a small, cheap model over the same evidence on
the same profile and adds a section to the report. It is **off by default** and
never replaces the sandboxed analysis; where the two disagree, that
disagreement is the interesting part.

```yaml
logging_account:
  bedrock:
    enabled: true
    model_id: eu.amazon.nova-micro-v1:0
```

Nova Micro is the least expensive Nova text model and is enough for the bounded
judgement asked of it (a few hundred input tokens per session). Nova text models
are served only through cross-region inference profiles, hence the `eu.` prefix —
use the prefix for your region.

## Checking a permission before granting it

When the agent asks for an AWS permission (`cactus-perm`), the tool prints
deterministic warnings of its own: wildcards, `Resource: *`, sensitive services.
Those are pattern matches on action names.

**IAM Access Analyzer `ValidatePolicy`** now runs on the request first. It knows
the actual IAM grammar and the actual service authorization reference, so it
catches what a pattern cannot — an action that does not exist, an ARN that
cannot match the action it is paired with, a condition that never applies. Its
findings are printed with the request; `ERROR` and `SECURITY_WARNING` are
highlighted. It is free and read-only, so it is on by default.

Where a finding can be fixed by deleting exactly what it points at, you are
offered the corrected statements **before** you are asked to decide:

```
IAM Access Analyzer:
  * ERROR INVALID_ACTION (Statement[0].Action[1]): The action s3:NoSuchAction does not exist.
Proposed fix:
--- requested
+++ edited-by-user
...
IAM Access Analyzer can correct the statements above. Apply the fix before you decide? [y] yes  [N] no:
```

The fix only ever removes something whose removal **cannot change what the
policy grants**: a non-existent action, or an exact duplicate. Access Analyzer
also reports `["arn:aws:s3:::b/*", "*"]` as redundant and points at the *first*
entry — deleting that would widen one bucket to everything, which is the
opposite of what an automatic fix may do — so overlaps are reported and never
fixed. A fix that is applied goes back through the same validation as a request
from the container, so an approved grant can only ever be something a request
could have asked for.

**`CheckAccessNotGranted`** answers one question: would this policy grant any of
these actions? It is billed per call, so it is opt-in:

```yaml
policy_validation:
  check_access_not_granted: true
  # critical_actions: [...]   # defaults to the identity/audit/KMS actions below
```

The default list is the actions that would let a session outlive itself or blind
the account: IAM identity and policy changes, `iam:PassRole`, `sts:AssumeRole`,
CloudTrail/Config/GuardDuty tampering, and KMS key destruction. The API answers
with the *statements* responsible, not the individual actions, and the report
says exactly that rather than claiming more than it knows. Wildcards are not
accepted; at most 100 actions per call.

Both checks are advisory. They add to what you are told and never approve or
deny anything. A check that cannot run — no network, no permission, an
unavailable region — is reported as such and the request is shown anyway:
failing to reach Access Analyzer must not become a way to stall a session.

## Being told when it matters

`analysis.auto` is **off by default**. The analysis sends the session's chat
transcript and its AWS activity to a model, which is a deliberate choice, not
something that should happen because the tool was installed. Run one when you
want it:

```console
$ cactus report <session-id>
```

When the analysis does run, it finishes minutes after the session ended and
nobody is watching that terminal. So it raises a notification — in the Web UI
and in the VS Code extension — **only when it found something worth
interrupting for**:

- high-impact CloudTrail events (destructive, identity, audit-tampering);
- evidence-delimiter copies stripped from the session data (a prompt-injection
  attempt);
- an identity conflict (see above);
- five or more `AccessDenied` responses — a handful is normal exploration, a
  stream is an agent probing the edges of its policy;
- from the analysis itself: an inconsistent verdict, suspected prompt injection,
  a bypass attempt, or a high-severity security finding.

A clean session produces nothing at all. That is the point: a notification that
fires every time is one nobody reads. They are shown by the Web UI (a banner on
every page) and the VS Code extension, and kept in `~/.cactus/notifications.jsonl`.

Turn it off with `analysis.notify: false`, per run with `--no-notify`, or in the
extension with `cactus.showAnalysisNotifications`.

## Settings per organization

One YAML file per organization under `orgs_dir` (default `~/.cactus/orgs`), with
the same schema as `cactus.yaml`. Its top-level keys are laid over the main
config, so what a team shares stays in one file and each organization's file
says only what differs — typically its profiles, its role and its logging
account.

The selector at the top of the Web UI's **Settings** page switches between the
main config and each organization's file, creates a new one, and marks the one in
use for new sessions. The choice is kept in `~/.cactus/active-org` and applies to
sessions started from the UI and to `cactus start` / `cactus report` without
`--org`, so the UI and the CLI cannot disagree about which settings apply. For a
single command:

```console
$ cactus start --org acme ~/project
$ cactus report <id> --org acme
```
 An organization name is validated before it becomes
a path, so it can never point outside the directory.

`orgs_dir` can be moved to a shared, synced folder:

```yaml
orgs_dir: ~/Team/cactus-orgs
```
