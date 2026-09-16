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
git clone <this repo> claude-session
cd claude-session
pip install --user -e .        # add --break-system-packages on Debian/Ubuntu if pip refuses
claude-session --help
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
  --template-file iam/claude-code-agent-role.yaml \
  --stack-name claude-code-agent \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides PermissionSetName=<PermissionSet>
```

Parameters:

| Parameter | Default | Meaning |
|---|---|---|
| `RoleName` | `ClaudeCodeSession` | Must match `role_name` in the tool config |
| `PermissionSetName` | `AdministratorAccess` | Only that permission set's SSO role may assume the role |
| `RolePolicyArn` | `PowerUserAccess` | The role's own managed policy — the *ceiling*. Sessions are further restricted to `ReadOnlyAccess` by the tool |

The template also attaches explicit denies (role assumption, credential persistence, `iam:PassRole`, audit tampering) that no session policy can lift.

For several accounts, deploy the same stack in each one (`--profile <that account's profile>`). The role in each account is the ceiling for sessions in that account, whatever the tool config maps to it.

## 5. Optional: config file

`~/.claude-session/claude-session.yaml`

```yaml
profiles: [default]
role_name: ClaudeCodeSession
region: null
```

Everything has a default; the file is only needed to change one of them. CLI flags (`--profile`, `--role`, `--region`, `--policy`, `--policy-file`) override it. The full annotated file is [examples/claude-session.yaml](../examples/claude-session.yaml).

## 6. First session

```bash
claude-session ~/my-project
```

What happens:

1. `~/.claude-session/` is created (mode 0700).
2. The tool prints the profile → account → policy table and asks for confirmation (`--yes` skips it).
3. The role is assumed in each account with that profile's session policy (`ReadOnlyAccess` by default); credentials go to `~/.claude-session/sessions/<id>/aws/`.
4. `~/my-project/.devcontainer/devcontainer.json` is written (and rewritten on every start).
5. VS Code opens attached to the container. The first start pulls the base image and installs the AWS CLI inside the container; allow a minute or two.

Give the session a task description with `--task "..."`: it is recorded in `meta.json` and is what the activity report compares the session against.

If VS Code does not open, the terminal prints the exact `code --folder-uri ...`
command to run, or open the folder in VS Code and use **Dev Containers: Reopen in Container**.

**Sign in to Claude Code** once, from the Claude icon in the sidebar. The token is
saved to `~/.claude-session/claude-auth/.credentials.json` and shared by every
later session on any workspace. Everything else Claude Code writes stays in the
per-workspace `~/.claude`, so you may be asked to pick a theme once per workspace.

Verify inside the container terminal:

```bash
aws sts get-caller-identity          # assumed-role/ClaudeCodeSession/claude-<user>-<session-id>
aws configure list-profiles          # default
aws s3 ls                            # works (read)
aws s3 mb s3://should-fail-$RANDOM   # AccessDenied (ReadOnlyAccess)
```

## 7. Stopping

`Ctrl+C` in the terminal running `claude-session`, or from anywhere:

```bash
claude-session stop ~/my-project
```

Both delete the credential files, remove the container and its network, and
record the end time in `~/.claude-session/sessions/<id>/meta.json`. `stop` also
cleans up after a session whose process died.

## 8. Several accounts

List the host profiles (names or globs from `~/.aws/config`) and map policies to them:

```yaml
profiles: [dev-payments, dev-orders, prod-*]

policies:
  default:
    managed: [arn:aws:iam::aws:policy/ReadOnlyAccess]
  rules:
    - match: "prod-*"
      managed: [job-function/ViewOnlyAccess]
    - match: "dev-*"
      managed: [ReadOnlyAccess, AWSLambda_FullAccess]
      inline: ~/.claude-session/policies/dev-extra.json
```

- Each profile becomes a container profile with the same name (`aws --profile dev-orders ...`); the first one is also `default`. The role must exist in every account.
- The first matching rule wins; `default` covers the rest. With `default: null`, an unmatched profile stops the session instead.
- `managed` accepts names (looked up with `iam:GetPolicy`, AWS managed first, then customer managed in that account) or ARNs, 10 at most. `inline` is a JSON policy file; the tool appends its own deny on `sts:AssumeRole*` / `sts:GetFederationToken` and checks the 2048-character limit. See [examples/policies/dev-extra.json](../examples/policies/dev-extra.json).
- `--policy X --policy Y --policy-file f.json` forces one policy on every profile for that session, ignoring the rules.

Check the table printed at start before answering `y`. Inside the container:

```bash
aws configure list-profiles                          # default, dev-orders, prod-a, ...
aws sts get-caller-identity --profile prod-a         # assumed-role/ClaudeCodeSession/claude-<user>-<id> in that account
aws sts assume-role --role-arn arn:aws:iam::<acct>:role/ClaudeCodeSession --role-session-name x   # AccessDenied
```

## 9. Activity report

After a session, once CloudTrail has caught up (about 15 minutes):

```bash
claude-session report                     # lists recent sessions
claude-session report <session-id> --no-analysis   # evidence + deterministic findings only
claude-session report <session-id>                 # plus the sandboxed Claude analysis
```

The evidence-only form needs nothing but the host profiles (`cloudtrail:LookupEvents`, read-only). For the analysis:

1. Create the token file once. Either run `claude setup-token` on the host (requires a Claude subscription; opens the browser) and paste the `sk-ant-oat...` token it prints, or use an API key:
   ```bash
   (umask 077; printf '%s\n' 'sk-ant-oat01-...' > ~/.claude-session/analyzer-token)   # one token, nothing else
   chmod 600 ~/.claude-session/analyzer-token
   ```
2. The first report builds the `claude-session-analyzer` image (Node + Claude CLI, pinned version; a minute or two). `--build` rebuilds it.

Output, all under `~/.claude-session/sessions/<id>/`:

| File | Content |
|---|---|
| `evidence.json` | Session facts, chat, CloudTrail write events, deterministic findings, observed policy |
| `observed-policy.json` | Every action that succeeded, as an Allow policy: a starting point for a narrower session policy |
| `report.md` | Deterministic findings, then the analysis: requests, what was done, discrepancies, high-impact actions, suspected prompt injection, summary |

The chat comes from the workspace's Claude transcript on the host (`workspaces/<hash>/claude-data`); if Claude Code was not used in the container during the session, the chat section is empty and the report relies on `--task` and CloudTrail.

## WSL

- Enable systemd in `/etc/wsl.conf` (`[boot]` / `systemd=true`), then `wsl --shutdown` from PowerShell.
- Install Docker Engine **inside WSL** (`sudo apt-get install docker.io`, add yourself to the `docker` group). Docker Desktop also works.
- Keep projects on the WSL filesystem (`/home/...`), never under `/mnt/c`.
- Run `aws sso login` and `claude-session` from the WSL shell. The `code` command is the Windows VS Code; the tool opens it with a `\\wsl.localhost\...` path and closes that window on stop.
- `aws sso login` opens the browser on Windows; that is expected.

## Troubleshooting

**"your AWS SSO session has expired"** — run `aws sso login` on the host. If a session is already running it renews by itself on the next attempt.

**"session ... is already active on this workspace"** — another `claude-session` process is running on that folder. `claude-session stop <ws>` ends it; if the process is dead, `stop` cleans up and the next start works.

**No credentials inside the container** — is `claude-session` still running? `ls ~/.claude-session/sessions/<id>/aws/` on the host must show `default.json` and `config`. Inside: `cat $AWS_CONFIG_FILE` and `cat /run/claude-session/aws/default.json`. If the container predates the current session, rebuild it (**Dev Containers: Rebuild Container**).

**AWS CLI missing inside the container** — the download at container start failed (proxy, TLS interception). Inside: `curl -I https://awscli.amazonaws.com`. Add your corporate CA to WSL (`/usr/local/share/ca-certificates/` + `sudo update-ca-certificates`) or bake the CLI into a custom image.

**Claude Code extension not starting** — check the Dev Containers extension is installed on the host, then **Dev Containers: Rebuild Container**. The extension id is `anthropic.claude-code`.

**`sudo` does not work in the container** — expected: `no-new-privileges` blocks setuid. Install into your home (`pip install --user`, `npm i -g` with a user prefix) or extend the image.

**"profile pattern ... matches no host profile"** — the glob is expanded against `aws configure list-profiles` on the host; check the spelling, or give the exact name (a plain name is used as is).

**"managed policy 'X' is neither an AWS managed policy nor a customer managed policy in account ..."** — the name was not found by `iam:GetPolicy`. Check it in the console, or use the full ARN, which needs no lookup. An `AccessDenied` on the lookup means the host profile cannot call `iam:GetPolicy`; use ARNs.

**"no policy rule matches profile ... and policies.default is null"** — intended: with `default: null` every profile needs a rule. Add one or restore `default`.

**Report shows 0 write events but the session did things** — CloudTrail delivery takes up to 15 minutes; run the report again later. Also check that the account has an event history in that region (the tool queries each profile's region plus `us-east-1`) and that the host profile can call `cloudtrail:LookupEvents`; failures are printed as warnings.

**"Analysis failed: token file ... not found"** or a 401 that retries for minutes — create `~/.claude-session/analyzer-token` (mode 0600) with a valid `claude setup-token` output or API key; see section 9.

**"Analysis failed: docker build failed"** — the sandbox image needs internet access to fetch `node:22-bookworm-slim` and the `@anthropic-ai/claude-code` package. Behind a proxy, build it by hand: `docker build -t claude-session-analyzer claude_session/sandbox/`.

**Old layout** — earlier versions used `~/.claude-session/active/aws/` and mounted `claude-auth/` as `~/.claude`. The first start moves everything but `.credentials.json` out of `claude-auth/` into `claude-auth-legacy/`; `active/`, `quarantine/` and `workspaces/<hash>/aws/` can be deleted by hand.
