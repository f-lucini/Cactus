# Getting started

A first session in one AWS account in about 5 minutes, plus the first image build (under 10), with Claude Code in VS Code ([others](agents-and-editors.md)). You need Linux, macOS or WSL, and an AWS profile with temporary credentials whose permissions allow `sts:GetScopedCredentials`: nothing is deployed in AWS.

## Step 1: Install Cactus

On Windows, run every command in WSL (Ubuntu), not PowerShell.

```bash
git clone https://github.com/f-lucini/Cactus.git cactus && cd cactus
./install.sh --check      # optional: lists what is missing, installs nothing
./install.sh              # installs what is missing, asking before each step (--yes: asks nothing);
                          # at the end it asks whether to add the Web UI (--ui: add it, --no-ui: skip)
```

The script checks each prerequisite and installs only what is missing; it is safe to run again. Every prerequisite can also be installed by hand instead: [Installing by hand](#installing-by-hand).

| | |
|---|---|
| **Installs** (apt on Debian and Ubuntu, Homebrew on macOS) | git, curl, `qrencode`, Python 3.10+ with `venv`, the AWS CLI v2, a container engine (Docker Engine; on macOS colima and the Docker CLI), Node.js and the OpenSSH client, the editor (on WSL, on Windows with `winget`) and its extension to attach to the container. Then Cactus itself, in the folder's `venv/`, with `cactus` linked into `~/.local/bin`, added to your `PATH`. The [Web UI](ui.md) only with `--ui`, or if you answer yes at the end: its server, its page (which needs Node.js 20.19 or 22.12 and later: an older one is left to you, with the command) and `cactus-ui`. The VS Code extension stays a step of its own ([The VS Code extension](ui.md#the-vs-code-extension)) |
| **Prints for you to run**, under *Run these yourself* | What needs a permission it lacks (no `sudo`), starting an engine that is installed but does not answer, opening a new terminal once you are in the `docker` group (on WSL, `wsl --shutdown` first), Cursor and Kiro on Linux (from their sites) |

The editor is VS Code unless you pass `--ide cursor` or `--ide kiro`. It attaches to the container [over SSH](agents-and-editors.md#over-ssh) (the default, nothing forwarded), so the script installs its Remote - SSH extension (Kiro: Open Remote - SSH); `--attach dev-container` installs VS Code's or Cursor's [Dev Containers](agents-and-editors.md#with-dev-containers) instead, which forwards your SSH agent and credentials into the container.

On Fedora, RHEL, Arch and openSUSE (not tested) it installs all but Docker and VS Code, whose commands it prints ([Linux](platforms.md#linux)); on other distributions it only checks: install [by hand](#installing-by-hand).

Then add `"window.restoreWindows": "none"` to your editor's **user** settings, so it does not reopen finished sessions ([Platforms](platforms.md#keep-the-editor-from-reopening-a-finished-session)): the script does not change your settings.

## Step 2: Sign in to AWS

```bash
aws sso login --profile <name>                    # if your profile needs a sign-in
aws sts get-caller-identity --profile <name>      # who the agent will be, with less: assumed-role/<permission set>/<you>
```

Nothing is deployed in AWS: Cactus scopes your profile's own temporary credentials down with `sts:GetScopedCredentials`. Your permission set must allow that action, and the profile must give temporary credentials (SSO, a role, a `credential_process`), not access keys ([Setting up AWS](aws-setup.md)).

## Step 3: Start a session

```bash
cactus ~/my-project -p <name>                 # read-only (readonly); -p <name>=poweruser for more
cactus ~/my-project -p 'acme-*'               # every profile of ~/.aws/config whose name matches, each read-only
```

Quote a pattern, so the shell does not expand it. Cactus asks before creating a missing folder, shows the accounts, whose credentials each session is scoped from, and the policies, and waits for `y`:

```
Profile  Account       Scoped from                       Session policies (named)  Inline
default  111122223333  AWSReservedSSO_Dev_.../jane.doe   readonly (cactus)         -
```

It scopes your credentials down with that policy, builds the tools image the first time, and opens the editor on the container. **Leave the terminal open**: it renews the credentials every 15 minutes and shows the agent's requests, and warns half an hour before your SSO sign-in ends: run `aws sso login` again, since the session's credentials never outlive yours. Every option: [Using the terminal](cli.md#starting-a-session).

In the [Web UI](ui.md), **New session** opens the same options as a panel: the workspace, the profiles and their session policy, the guards, and the command it stands for.

![Starting a session in the Web UI: the workspace, a profile picked with its policy, the AWS options with the escalation guard, and the equivalent command (made-up profiles and workspace)](images/ui-start-session.gif)

## Step 4: Sign in to the agent

Click the Claude icon in the sidebar and sign in once, with a claude.ai plan or a Claude Console account; every session reuses it, and a login already on your machine is picked up ([Agent sign-in](sign-in.md)). Then, in the container's terminal:

```bash
aws sts get-caller-identity          # your own identity: scoped credentials keep it
aws s3 ls                            # works: reads are allowed
echo hello | aws s3 cp - s3://<a bucket listed above>/hello.txt   # AccessDenied: the session is read-only
```

When the agent needs more, a request appears in the terminal ([Permission requests](permission-requests.md)).

## Step 5: Stop the session

`Ctrl+C` in Cactus's terminal, or `cactus stop ~/my-project`: credentials and container are deleted, the record kept. About 5 minutes later (up to 15, for CloudTrail):

```bash
cactus scan                    # the recent sessions
cactus scan <session id>       # what the agent asked and did, and anything risky or unasked for
```

## What you have now

<!-- cards -->
- 🔐 **AWS**: read-only in the accounts you named, never more than you can do, renewed every 15 minutes; more only if you approve.
- 🧱 **Your machine**: the agent sees the workspace and its own home, never your `~/.aws`, SSO login or other folders.
- 🌿 **Git**: commits with your name and email; no push until you give it a [token](git.md) for the repository.
- 🌐 **Network**: open, until you turn on the [allowlist](egress.md#turning-on-the-allowlist) of the domains the container may reach.
- 📜 **The record**: prompts and tool calls saved on your host before they run, AWS calls in CloudTrail; no [budget](budget.md) yet.
- 🖥️ **The Web UI**: `cactus-ui` shows the same sessions, requests and reports in [your browser](ui.md#using-the-web-ui), as they happen.

What Cactus promises, whatever the agent does: [Security invariants](design/overview.md#security-invariants).

## Next steps

<!-- cards -->
- ⌨️ [The terminal](cli.md): every command and option, several accounts, scheduling from the shell.
- 🔐 [Oversight](session-policies.md): what a session may do, how it asks for more, and the reports and alerts on what it did.
- 🛡️ [Governance](budget.md): the budget, the network allowlist, git access and the agent's tools, for every session.
- ☁️ [Sessions](remote.md): remote sessions on EC2, usage limits and scheduling, Telegram.

## Installing by hand

For a distribution the script does not support, or to install each part yourself. On Windows, all but the editor go inside WSL.

**1. The prerequisites**, each with a command that checks it:

| What | Check | Notes |
|---|---|---|
| AWS CLI v2 | `aws --version` | [AWS's installer](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) |
| A container engine the `docker` CLI reaches | `docker run --rm hello-world` | Docker Engine, Docker Desktop, colima… ([Platforms](platforms.md#container-engines)) |
| Python 3.10+ with `venv` | `python3 -m venv --help` | `sudo apt install python3-venv` on Debian and Ubuntu |
| git, the OpenSSH client | `git --version`, `ssh -V` | |
| Node.js 20+ (over SSH only) | `npx --version` | Runs the Dev Containers CLI; `npm install -g @devcontainers/cli` installs it once. Building the [Web UI](ui.md) needs 20.19 or 22.12 and later |
| `qrencode` (optional) | `qrencode --version` | The QR codes of the [mobile channel](telegram.md) |

**2. The editor and its extension**, with the editor's command on the `PATH` of the shell you will use (`code --version`, `cursor --version`, `kiro --version`):

| How it attaches | VS Code | Cursor | Kiro |
|---|---|---|---|
| [Over SSH](agents-and-editors.md#over-ssh) (default) | `ms-vscode-remote.remote-ssh` | `anysphere.remote-ssh` | `jeanp413.open-remote-ssh` (0.4.0 or later) |
| [Dev Containers](agents-and-editors.md#with-dev-containers) (`--attach dev-container`) | `ms-vscode-remote.remote-containers` | `anysphere.remote-containers` | not supported |

```bash
code --install-extension ms-vscode-remote.remote-ssh      # cursor or kiro --install-extension … for the others
```

**3. Cactus**, in a virtual environment, its commands linked into `~/.local/bin`:

```bash
git clone https://github.com/f-lucini/Cactus.git cactus && cd cactus
python3 -m venv venv && venv/bin/pip install -e .            # '.[ui]' for the Web UI's server too
mkdir -p ~/.local/bin && ln -sf "$PWD/venv/bin/cactus" ~/.local/bin/   # and venv/bin/cactus-ui with the Web UI
cactus --help                  # not found? open a new terminal; on macOS, add ~/.local/bin to PATH in ~/.zshrc
```

**4.** Add `"window.restoreWindows": "none"` to the editor's user settings, then go on from [Step 2](#step-2-sign-in-to-aws).

To update: `./install.sh --update` ([Updating](updating.md)).
