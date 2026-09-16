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

## 5. Optional: config file

`~/.claude-session/claude-session.yaml`

```yaml
source_profile: default
role_name: ClaudeCodeSession
region: null
```

Everything has a default; the file is only needed to change one of them. CLI flags (`--profile`, `--role`, `--region`) override it.

## 6. First session

```bash
claude-session ~/my-project
```

What happens:

1. `~/.claude-session/` is created (mode 0700).
2. The role is assumed with the `ReadOnlyAccess` session policy; credentials go to `~/.claude-session/sessions/<id>/aws/`.
3. `~/my-project/.devcontainer/devcontainer.json` is written (and rewritten on every start).
4. VS Code opens attached to the container. The first start pulls the base image and installs the AWS CLI inside the container; allow a minute or two.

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

**Old layout** — earlier versions used `~/.claude-session/active/aws/` and mounted `claude-auth/` as `~/.claude`. The first start moves everything but `.credentials.json` out of `claude-auth/` into `claude-auth-legacy/`; `active/`, `quarantine/` and `workspaces/<hash>/aws/` can be deleted by hand.
