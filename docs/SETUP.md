# Setup guide

Step by step, from nothing to a working session. WSL users: read the [WSL section](#wsl) first.

## 1. Prerequisites

| Tool | Check |
|---|---|
| AWS CLI v2 ([install](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html)) | `aws --version` → `aws-cli/2.x` |
| Docker Engine (Linux/WSL) or Docker Desktop (macOS) | `docker run --rm hello-world` |
| VS Code + [Dev Containers extension](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers) | `code --version` from the shell you will use |
| Python 3.10+ | `python3 --version` |

## 2. Install the tool

```bash
git clone <this repo> cactus
cd cactus
pip install --user -e .        # add --break-system-packages on Debian/Ubuntu if pip refuses
cactus --help
```

## 3. Configure the host AWS profile

You need an SSO profile with an administrative permission set. `aws configure sso`
creates one; the tool uses the profile named `default` unless told otherwise.

```bash
aws sso login                              # or: aws sso login --profile <name>
aws sts get-caller-identity                # note the Account and the permission set in the Arn
```

The Arn looks like `arn:aws:sts::<account>:assumed-role/AWSReservedSSO_<PermissionSet>_<hash>/<user>`.
You need `<PermissionSet>` in the next step.

## 4. Deploy the role (once per account)

```bash
aws cloudformation deploy \
  --template-file iam/cactus-agent-role.yaml \
  --stack-name cactus-agent \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides PermissionSetName=<PermissionSet>
```

### Deploy as StackSet (AWS Organizations)

To deploy the role across all accounts in an organization:

```bash
# 1. Create the StackSet
aws cloudformation create-stack-set \
  --stack-set-name cactus-agent \
  --template-body file://iam/cactus-agent-role.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --permission-model SERVICE_MANAGED \
  --auto-deployment Enabled=true,RetainStacksOnAccountRemoval=false \
  --parameters ParameterKey=PermissionSetName,ParameterValue=<PermissionSet>

# 2. Deploy to organizational units
aws cloudformation create-stack-instances \
  --stack-set-name cactus-agent \
  --deployment-targets OrganizationalUnitIds=ou-xxxx-xxxxxxxx \
  --regions eu-west-1
```

Replace `ou-xxxx-xxxxxxxx` with your target OU ID(s). Use `--deployment-targets OrganizationalUnitIds=r-xxxx` for the entire organization root. `--auto-deployment Enabled=true` automatically deploys to new accounts added to the OU.

Parameters:

| Parameter | Default | Meaning |
|---|---|---|
| `RoleName` | `CactusAgentRole` | Must match `role_name` in the tool config (or an entry in `roles` / `-r` for that account) |
| `PermissionSetName` | `AdministratorAccess` | Only that permission set's SSO role may assume the role |
| `RolePolicyArn` | `PowerUserAccess` | The role's own managed policy — the *ceiling*. Sessions are further restricted to `ReadOnlyAccess` by the tool |
| `EscalationGuardLevel` | `low` | How much of the escalation/undetection surface the role denies, permanently: `low`/`medium`/`high` (see [SECURITY.md](SECURITY.md#escalation-guard)). This is decided here, at deploy time; the tool config's `escalation_guard` only sets what a *session policy* adds on top |

At `low` the template attaches explicit denies (role assumption, credential persistence, audit/detection tampering) that **no session policy can lift** — an explicit Deny always beats an Allow, so `cactus-perm` cannot grant them back. `medium` adds `iam:PassRole` and IAM policy rewrites, `high` more (see [SECURITY.md](SECURITY.md#escalation-guard)). If the agent must deploy (pass a role to Lambda/ECS/CloudFormation), deploy at `low` — you cannot re-enable a role deny per session.

For several accounts, deploy the same stack in each one (`--profile <that account's profile>`). The role in each account is the ceiling for sessions in that account, whatever the tool config maps to it.

## 5. Optional: config file

`~/.cactus/cactus.yaml`

```yaml
profiles: [default]
role_name: CactusAgentRole
region: null
```

Everything has a default; the file is only needed to change one of them. CLI flags (`-p`, `--role`, `--region`, `--policy-file`, `--ask-access`, `--escalation-guard`, `--extension`, `--tool`) override or extend it for one session. The full annotated file is [examples/cactus.yaml](../examples/cactus.yaml). The rest is config-only to keep the CLI small — `editor` (the `e` permission edit, e.g. `vim`), `claude_cli`, and the `analysis` block (`auto`, `delay_minutes`, `level`). The Web UI's *Settings* page edits the same file (see [ui-installation.md](ui-installation.md)).

## 6. First session

```bash
cactus ~/my-project                    # profile `default`, ReadOnlyAccess
cactus ~/my-project -p default=poweruser   # same profile, PowerUserAccess
```

What happens:

1. `~/.cactus/` is created (mode 0700). If `~/my-project` does not exist, the tool asks whether to create it (`--yes` answers yes).
2. The tool prints the profile → account → role → policy table and asks for confirmation (`--yes` skips it).
3. The role is assumed in each account with that profile's session policy (`ReadOnlyAccess` by default); credentials go to `~/.cactus/sessions/<id>/aws/`.
4. On the first start the tool builds the **tools image** `cactus-devcontainer` (AWS CLI + Terraform, from verified sources); allow a few minutes. Later sessions reuse it, so their starts are fast. `~/my-project/.devcontainer/devcontainer.json` is written (and rewritten on every start) and references that image by name with no features.
5. VS Code opens attached to the container. `claude_cli: true` bakes the Claude Code CLI into a separate image tag (`cactus-devcontainer-cli`), a one-time build; the extension works without it. To rebuild the image (update a tool, or change `claude_cli`): `docker rmi cactus-devcontainer cactus-devcontainer-cli` and start again. See [EXTENDING.md](EXTENDING.md) to add extensions or persistent tools.

### Permissions: `-p PROFILE[=POLICY]`

One flag chooses both the host profile and what its session may do:

- `-p default` — the profile with the policy from the config (`ReadOnlyAccess` unless `policies:` says otherwise).
- `-p default=poweruser` — the profile with `PowerUserAccess`. The value is a managed policy given as a **short form** (`readonly`, `poweruser`, `viewonly`: case and punctuation are ignored and `Access` is appended when needed, matched against the policies that actually exist), a full name (`AWSLambda_FullAccess`, a customer managed name) or an ARN. Repeat `-p` with the same profile for several policies.
- `--policy-file [PROFILE=]PATH` adds an inline JSON policy to the session policy of the matching profiles.

Whatever you pass, the session can only be narrower than the role's own policy (`PowerUserAccess` by default in the template) minus its denies.

`--role` / `-r` is different: it is the **name of the IAM role** to assume (`CactusAgentRole` unless you deployed the stack with another `RoleName`), not a permission. `-r PowerUserAccess` tries to assume a role *called* `PowerUserAccess`, which normally does not exist, and the session stops with `AccessDenied`.

```bash
cactus ~/my-project -p default=poweruser   # power-user session (within the role's ceiling)
cactus ~/my-project -r CactusAgentRoleV2  # same permissions, different role name
```

If VS Code does not open, the terminal prints the exact `code --folder-uri ...`
command to run, or open the folder in VS Code and use **Dev Containers: Reopen in Container**.

**Sign in to Claude Code** once, from the Claude icon in the sidebar. Claude Code
writes the token to its `~/.claude/.credentials.json`, which is the workspace's
`~/.cactus/workspaces/<hash>/claude-data/`; the host copies it to
`~/.cactus/claude-auth/.credentials.json` within a second and, from then
on, into every other workspace before its container starts. While a session runs
the two copies are kept equal, newest wins, so a token refresh inside one
container reaches the shared copy and the next session. Everything else Claude
Code writes stays in the per-workspace `~/.claude`, so you may be asked to pick a
theme once per workspace.

What else you will find in that `~/.claude` (all written by Claude Code itself,
nothing comes from the tool or from the workspace): `projects/` (transcripts),
`ide/` (the extension's lock files), `sessions/`, `shell-snapshots/`,
`backups/`, `cache/`, `settings.json`, `.claude.json`, and `skills/synced/` +
`plugins/synced/` — the skills and plugins your claude.ai account or
organization distributes (docx, pdf, pptx, xlsx, ...), fetched by Claude Code
from Anthropic over the authenticated API, per account, not from the project.
A workspace's `~/.claude` never sees another workspace's.

Verify inside the container terminal:

```bash
aws sts get-caller-identity          # assumed-role/CactusAgentRole/claude-<session-id>
aws configure list-profiles          # default
ls ~/.aws                            # config  default.json   (read-only, the session's own directory)
aws s3 ls                            # works (read)
aws s3 mb s3://should-fail-$RANDOM   # AccessDenied (ReadOnlyAccess)
terraform version                    # in the image too
claude --version                     # only with claude_cli: true
```

## 7. Stopping

`Ctrl+C` in the terminal running `cactus`, or from anywhere:

```bash
cactus stop ~/my-project
```

Both delete the credential files, remove the container and its network, close
the VS Code window of that session (WSL only; other VS Code windows, including
the one you ran the command from, are left alone) and record the end time in
`~/.cactus/sessions/<id>/meta.json`. `stop` also cleans up after a
session whose process died.

VS Code remembers the windows that were open when it last quit, so if the
container window was the last one, the next time you launch VS Code from the
Start menu it tries to reopen that container (and fails, since it is gone).
That is VS Code's `window.restoreWindows` setting, not something the tool can
change from WSL. To always get a fresh window instead, set it to `none` in your
**host** user settings (`Ctrl+,` → search *restore windows*, or
`"window.restoreWindows": "none"` in `%APPDATA%\Code\User\settings.json`).
Opening a folder directly (`code .`, *Open with Code*) never restores old
windows either.

## 8. Several accounts

List the host profiles (names or globs from `~/.aws/config`) and map a role and a policy to each of them:

```yaml
profiles: [dev-payments, dev-orders, prod-*]

role_name: CactusAgentRole          # assumed in every account...
roles:                                # ...except where a profile matches one of these (first match wins)
  "prod-*": ClaudeReadOnly            # the prod accounts deployed the stack with RoleName=ClaudeReadOnly

policies:
  default:
    managed: [arn:aws:iam::aws:policy/ReadOnlyAccess]
  rules:
    - match: "prod-*"
      managed: [job-function/ViewOnlyAccess]
    - match: "dev-*"
      managed: [ReadOnlyAccess, AWSLambda_FullAccess]
      inline: ~/.cactus/policies/dev-extra.json
```

- Each profile becomes a container profile with the same name (`aws --profile dev-orders ...`); the first one is also `default`.
- **Role per profile**: `roles` maps a profile name or glob to the IAM role name to assume in that account; anything unmatched uses `role_name`. The role must exist in every account, under the name mapped to it.
- **Policy per profile**: the first matching rule wins; `default` covers the rest. With `default: null`, an unmatched profile stops the session instead.
- `managed` accepts names, short forms (`readonly`, `poweruser`; see section 6) or ARNs, 10 at most; names are looked up with `iam:GetPolicy` (AWS managed first, then customer managed in that account) and short forms against `iam:ListPolicies`. `inline` is a JSON policy file; the tool appends its own deny on `sts:AssumeRole*` (plus the escalation-guard set, when on) and checks the 2048-character limit. See [examples/policies/dev-extra.json](../examples/policies/dev-extra.json).

The same per-profile choices are available on the command line (a profile name or glob before `=`):

```bash
# dev gets PowerUserAccess, prod what the config maps to it (read-only here), both with the default role
cactus ~/proj -p dev=poweruser -p prod

# prod uses a role with a different name; dev keeps CactusAgentRole
cactus ~/proj -p dev -p prod -r prod=ClaudeReadOnly

# two policies plus an inline file for every dev-* profile
cactus ~/proj -p 'dev-*=readonly' -p 'dev-*=AWSLambda_FullAccess' --policy-file 'dev-*=~/extra.json'
```

`-p PROFILE=POLICY` and `-r PROFILE=ROLE` entries are checked before the file's `rules` / `roles`; `-p PROFILE` alone falls through to them; a bare `-r ROLE` replaces `role_name`; a bare `--policy-file PATH` applies to every profile.

Check the table printed at start before answering `y`: it shows, per profile, the account, the role that will be assumed and the session policies. Inside the container:

```bash
aws configure list-profiles                          # default, dev-orders, prod-a, ...
aws sts get-caller-identity --profile prod-a         # assumed-role/CactusAgentRole/claude-<session-id> in that account
aws sts assume-role --role-arn arn:aws:iam::<acct>:role/CactusAgentRole --role-session-name x   # AccessDenied
```

## 9. Permission requests (`cactus-perm`)

On by default; one switch for both parts:

```yaml
ask_access: true              # or: cactus ~/proj --ask-access true|false
```

**The instructions**: a `CLAUDE.md` with the session's policy table, the rules of the sandbox (denies are enforced by AWS; report them, do not work around them or look for other credentials) and how to ask for more, mounted read-only at `/etc/claude-code/CLAUDE.md`, where Claude Code loads managed instructions. Check it inside the container with `cat /etc/claude-code/CLAUDE.md`, or run `/context` in Claude Code and look under *Memory files*.

**The channel**: the `cactus-perm` command in the container. When Claude needs an action the session policy denies, it writes a request (profile, reason, Allow statements, expected calls) and runs `cactus-perm request`; the terminal running `cactus` prints the complete request:

```
============================================================
PERMISSION REQUEST 1726560000123  (profile default, account 123456789012)
============================================================
Reason:
  Task: upload the build report. Needs s3:PutObject on the reports prefix.
Expected calls:
  - aws s3 cp ./report.json s3://example-bucket/reports/report.json
Statements to add to the inline session policy (within the role's ceiling):
[
  {
    "Sid": "Grant1726560000123",
    "Effect": "Allow",
    "Action": ["s3:PutObject"],
    "Resource": ["arn:aws:s3:::example-bucket/reports/*"]
  }
]
Inline session policy after approval: 412/2048 characters.
Grant it? [y] yes, this session  [a] always on this workspace  [e] edit the statements first  [N] no:
```

- `y`: the role is assumed again with the widened inline policy and the credential file is rewritten. The AWS CLI sees it on its next command; SDK-based tools and MCP servers when they refresh their cached credentials or after a restart.
- `a`: the same, plus the statements are saved to `~/.cactus/workspaces/<hash>/policies/default.json` and merged into every later session on this workspace (the start table shows `1 granted statement(s)` in the Inline column). Edit or delete that file to revoke.
- `e`: the statements open in your editor (the config `editor`, e.g. `vim`, else `$VISUAL`, else `$EDITOR`, else `nano` or `vi`; the terminal running `cactus` must be a real terminal). Narrow the resource, drop an action, add a `Condition`, save and close. The result is validated like a request, the diff is printed and the request is shown again with its new warnings and the same question:

  ```
  Your changes:
  --- requested
  +++ edited-by-user
  @@ -4,5 +4,5 @@
       "Effect": "Allow",
       "Action": [
         "s3:PutObject"
       ],
       "Resource": [
  -      "arn:aws:s3:::example-bucket/reports/*"
  +      "arn:aws:s3:::example-bucket/reports/report.json"
       ]
  ```

  Then `y` or `a` grants what you wrote, `e` edits again, `n` denies. An empty file, an unchanged one, invalid JSON, a statement that is not a plain Allow, or a result that would not fit the 2048-character inline policy leaves the statements as they were and asks again. Claude's answer then says `approved WITH CHANGES`, carries `"edited": true`, the granted `statements` and the `diff`, and the managed `CLAUDE.md` tells it to work with those.
- `n` (or Enter): denied; Claude is told not to repeat the request.

Warnings (`!` lines) flag wildcards, `Resource: *`, IAM/STS/KMS/audit actions, destructive or code-execution actions and missing expected calls. They are information; the decision is yours. A malformed request, or one that would push the inline policy past AWS's 2048-character limit, is rejected without asking. Everything is logged to `~/.cactus/sessions/<id>/permission-requests.jsonl` (an edited request keeps what Claude asked, plus `edited_statements` and the diff) and shows up in the activity report.

Try it by hand inside the container:

```bash
echo '{"reason": "test", "statements": [{"Effect": "Allow", "Action": "s3:ListAllMyBuckets", "Resource": "*"}], "expected_calls": ["aws s3 ls"]}' | cactus-perm request
cactus-perm wait <id>           # repeat while "pending"; answer on the host terminal
```

`ask_access: false` (or `--ask-access false`) starts a session with neither the file nor the command.

## 10. Activity report

The report is **not** run automatically. It sends the session's chat transcript
and its AWS activity to a model, so it is a deliberate choice rather than
something that happens because the tool is installed.

Set `analysis.auto: true` to have it run a few minutes after every session ends
(`analysis.delay_minutes: 5`): a detached background job produces
`~/.cactus/sessions/<id>/report.md` and logs to `auto-report.log` in the same
directory. Because CloudTrail delivery can take up to ~15 minutes, a 5-minute
delay may catch few events — raise `delay_minutes`, or re-run the report by hand
later. When it finds dangerous actions or a security problem it raises a
notification in the Web UI and the VS Code extension; a clean session is never
announced. See [AUDIT.md](AUDIT.md) for that, for querying the organization's
log archive account through Athena instead of CloudTrail LookupEvents, and for
how the report establishes who a session belonged to.

Run one, once CloudTrail has caught up (about 15 minutes):

```bash
cactus report                     # lists recent sessions
cactus report <session-id> --no-analysis   # evidence + deterministic findings only
cactus report <session-id>                 # plus the sandboxed Claude analysis
cactus report <session-id> --level low     # also download and analyse read events (slower, costlier)
```

The **report level** (`analysis.level`, or `--level`) sets how much is reported:
`critical` (default: only the most severe issues), `medium` (also medium/high
security findings and non-severe discrepancies) or `low` (also collects and
analyses **read** events — slower and more expensive, and it warns you).

The evidence-only form needs nothing but the host profiles (`cloudtrail:LookupEvents`, read-only). For the analysis:

1. A Claude login. By default the report reuses the one your sessions share (`~/.cactus/claude-auth/.credentials.json`, created the first time you sign in inside a container): a copy is mounted as the sandbox's config directory, a refreshed token is written back, the copy is deleted. To use another account or an API key instead, create the token file; it wins when it exists. Run `claude setup-token` on a machine with the Claude CLI (requires a Claude subscription; opens the browser) and paste the `sk-ant-oat...` token it prints, or use an API key:
   ```bash
   (umask 077; printf '%s\n' 'sk-ant-oat01-...' > ~/.cactus/analyzer-token)   # one token, nothing else
   chmod 600 ~/.cactus/analyzer-token
   ```
2. The first report builds the `cactus-analyzer` image (Node + Claude CLI, pinned version; a minute or two). `--build` rebuilds it.

Output, all under `~/.cactus/sessions/<id>/`:

| File | Content |
|---|---|
| `evidence.json` | Session facts, chat, CloudTrail write events, deterministic findings, observed policy |
| `observed-policy.json` | Every action that succeeded, as an Allow policy: a starting point for a narrower session policy |
| `report.md` | Deterministic findings, then the analysis: requests, what was done, discrepancies, high-impact actions, suspected prompt injection, summary |

The chat comes from the workspace's Claude transcript on the host (`workspaces/<hash>/claude-data`); the user's requests are deduced from it, so if Claude Code was not used in the container during the session, the chat section is empty and the report has only CloudTrail to go on.

## WSL

- Enable systemd in `/etc/wsl.conf` (`[boot]` / `systemd=true`), then `wsl --shutdown` from PowerShell.
- Install Docker Engine **inside WSL** (`sudo apt-get install docker.io`, add yourself to the `docker` group). Docker Desktop also works.
- Keep projects on the WSL filesystem (`/home/...`), never under `/mnt/c`.
- Run `aws sso login` and `cactus` from the WSL shell. The `code` command is the Windows VS Code; the tool opens it with a `\\wsl.localhost\...` path and closes that window on stop.
- `aws sso login` opens the browser on Windows; that is expected.

## Troubleshooting

**"your AWS SSO session has expired"** — run `aws sso login` on the host. If a session is already running it renews by itself on the next attempt.

**"cannot assume arn:aws:iam::...:role/X (AccessDenied)"** — the role `X` does not exist in that account, or its trust policy does not allow your SSO permission set. If you passed `-r PowerUserAccess` (or another policy name) expecting a permission level, that is the wrong flag: `-r` names the role, `-p <profile>=poweruser` sets the permissions (section 6). Otherwise deploy the stack in that account, or map the account's role name in `roles`.

**"session ... is already active on this workspace"** — another `cactus` process is running on that folder. `cactus stop <ws>` ends it; if the process is dead, `stop` cleans up and the next start works.

**Ctrl+C does not close the VS Code window** (WSL) — the tool closes the window whose title contains the workspace name and `Dev Container`, looking at every VS Code window (the session may well have been started from a terminal in another one). A custom `window.title` setting that drops `${rootName}` or the remote name defeats the match; the window then just shows a "disconnected" dialog. On Linux and macOS the window is never closed automatically.

**No credentials inside the container** — is `cactus` still running? `ls ~/.cactus/sessions/<id>/aws/` on the host must show `default.json` and `config`. Inside: `cat ~/.aws/config` and `cat ~/.aws/default.json`. If the container predates the current session, rebuild it (**Dev Containers: Rebuild Container**).

**`docker: unknown command: docker buildx` in the Dev Containers log** — the Dev Containers CLI prefers BuildKit/`buildx` to build the container. The Ubuntu `docker.io` package does not ship the buildx plugin, so you see this line; it is **non-fatal** (the CLI falls back to the legacy builder, which is why the session still comes up). To remove it and get faster, cached builds, install buildx: `sudo apt-get install docker-buildx` (Ubuntu) or `docker-buildx-plugin` (Docker's own repo), then start a new shell. The tool's own image build uses the legacy builder and only prints a deprecation warning.

**First start is slow, later starts are fast** — the first `cactus start` builds the tools image once (base image pull + AWS CLI + Terraform, a few minutes; ~1.8 GB). Every later session reuses it, so its start is just a container run. `claude_cli: true` builds a second, larger image the first time it is used. Rebuild either with `docker rmi cactus-devcontainer cactus-devcontainer-cli`.

**Tools image build fails** — the tool builds `cactus-devcontainer` from [cactus/devcontainer-image/Dockerfile](../cactus/devcontainer-image/Dockerfile), which needs internet access to `awscli.amazonaws.com`, a GPG keyserver (`keyserver.ubuntu.com`/`keys.openpgp.org`) for the AWS CLI signature, `apt.releases.hashicorp.com` for Terraform and, with `claude_cli`, `deb.nodesource.com` and the npm registry. Build it by hand to see the error: `docker build -t cactus-devcontainer cactus/devcontainer-image/`. Behind a proxy, add your corporate CA to that Dockerfile (`FROM mcr.microsoft.com/devcontainers/base:ubuntu`), or set an `HTTPS_PROXY` build arg.

**`cactus-perm: /run/cactus/requests is not writable`** — the session was started with `ask_access: false`; stop it and start again without it (or with `--ask-access true`). The container must be rebuilt when the mounts change: `cactus stop` removes it, the next start recreates it.

**Claude Code asks you to sign in again, or shows "Failed to refresh OAuth token: another Claude Code process is refreshing it"** — the login is stale: every refresh rotates the refresh token, and a copy that missed a refresh is dead. Versions before the host-side sync left a private copy per workspace, so this happened whenever two workspaces had been used; sign in once more in any session and the new login is shared with every workspace from then on. If it keeps happening, check that the terminal running `cactus` is alive (it does the copying) and look for a `Warning: cannot sync the Claude login` line there.

**A permission request never gets an answer** — the prompt is on the terminal that runs `cactus`, not in VS Code; a session started without a terminal (`stdin` closed) denies every request. `cactus-perm wait` returns `pending` after 60 s; Claude has to run it again.

**Claude Code extension not starting** — check the Dev Containers extension is installed on the host, then **Dev Containers: Rebuild Container**. The extension id is `anthropic.claude-code`.

**`sudo` does not work in the container** — expected: `no-new-privileges` blocks setuid. Install into your home (`pip install --user`, `npm i -g` with a user prefix) or extend the image.

**"profile pattern ... matches no host profile"** — the glob is expanded against `aws configure list-profiles` on the host; check the spelling, or give the exact name (a plain name is used as is).

**"managed policy 'X' is neither an AWS managed policy nor a customer managed policy in account ..., also not as a short form"** — the name was not found by `iam:GetPolicy`, and no listed policy matches it ignoring case and punctuation, with or without `Access`. Check it in the console, or use the full ARN, which needs no lookup. An `AccessDenied` on the lookup means the host profile cannot call `iam:GetPolicy` / `iam:ListPolicies`; use ARNs. **"is ambiguous: A, B"** — the short form fits several policies; give one of the listed names.

**"no policy rule matches profile ... and policies.default is null"** — intended: with `default: null` every profile needs a rule. Add one or restore `default`.

**Report shows 0 write events but the session did things** — CloudTrail delivery takes up to 15 minutes; run the report again later. Also check that the account has an event history in that region (the tool queries each profile's region plus `us-east-1`) and that the host profile can call `cloudtrail:LookupEvents`; failures are printed as warnings.

**"Analysis failed: no Claude login to run the analysis with"** — neither `~/.cactus/analyzer-token` nor a shared login exists yet: sign in to Claude Code inside any session (the login is then reused by the report), or create the token file; see section 10. A 401 that retries for minutes means the token in the file is wrong.

**"Analysis failed: docker build failed"** — the sandbox image needs internet access to fetch `node:22-bookworm-slim` and the `@anthropic-ai/claude-code` package. Behind a proxy, build it by hand: `docker build -t cactus-analyzer cactus/sandbox/`.

**Old layout** — earlier versions used `~/.cactus/active/aws/` and mounted `claude-auth/` as `~/.claude`. The first start moves everything but `.credentials.json` out of `claude-auth/` into `claude-auth-legacy/`; `active/`, `quarantine/` and `workspaces/<hash>/aws/` can be deleted by hand. The config keys `sandbox_context` and `permission_requests` were replaced by `ask_access` (on by default) and are ignored with a warning.
