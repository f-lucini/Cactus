# Getting started

A first session in one AWS account in about 5 minutes, plus the first image build (under 10), with Claude Code in VS Code ([others](agents-and-editors.md)). You need Linux, macOS or WSL, and an AWS profile allowed to deploy a CloudFormation stack with an IAM role (or an administrator who [deploys it for you](aws-setup.md#deploying-from-the-aws-console)).

## Step 1: Install Cactus

```bash
git clone https://github.com/f-lucini/Cactus.git cactus && cd cactus
./install.sh                     # --ide cursor or --ide kiro; --check only lists what is missing; --yes asks nothing
```

It installs what is missing once you agree (on WSL, the editor on Windows with `winget`), then Cactus, with `cactus` and `cactus-ui` on your `PATH`; what it cannot do is printed at the end. Safe to run again. On Windows, run it in WSL, not PowerShell. On Fedora, RHEL, Arch and openSUSE (not tested) it installs the command-line tools, the AWS CLI and Cactus, and prints the commands for Docker and VS Code for you to run ([Linux](platforms.md#linux)); on other distributions it only checks: install [by hand](#installing-by-hand).

Then add `"window.restoreWindows": "none"` to your editor's **user** settings, so it does not reopen finished sessions ([Platforms](platforms.md)).

## Step 2: Sign in to AWS

```bash
aws sso login --profile <name>                    # if your profile needs a sign-in
aws sts get-caller-identity --profile <name>      # the permission set or ARN the role will trust
```

## Step 3: Deploy the Cactus role

```bash
cactus setup -p <name>=poweruser      # =readonly for a read-only ceiling; -t <permission set> to trust another one
```

Answer `y`. This creates `CactusAgentRole`, all Cactus needs in AWS; its policy is the **ceiling**, the most any session can do there. Organizations and other ways: [Setting up AWS](aws-setup.md). In some setups you can [do without the role](cli.md#without-the-cactus-role), with less protection: discouraged.

## Step 4: Start a session

```bash
cactus ~/my-project -p <name>                 # read-only (ReadOnlyAccess); -p <name>=poweruser for more
```

Cactus asks before creating a missing folder, shows the accounts, role and policies, and waits for `y`:

```
Profile  Account       Role             Session policies (managed)  Inline
default  111122223333  CactusAgentRole  ReadOnlyAccess              (deny sts:AssumeRole* only)
```

It assumes the role with that policy, builds the tools image the first time, and opens the editor on the container. **Leave the terminal open**: it renews the credentials and shows the agent's requests, and warns half an hour before your SSO sign-in ends: run `aws sso login` again. Every option: [Using the terminal](cli.md#starting-a-session).

## Step 5: Sign in to the agent

Click the Claude icon in the sidebar and sign in once, with a claude.ai plan or a Claude Console account; every session reuses it, and a login already on your machine is picked up ([Agent sign-in](sign-in.md)). Then, in the container's terminal:

```bash
aws sts get-caller-identity          # assumed-role/CactusAgentRole/session-<session id>
aws s3 ls                            # works: reads are allowed
aws s3 mb s3://cactus-test-$RANDOM   # AccessDenied: the session is read-only
```

When the agent needs more, a request appears in the terminal ([Permission requests](permission-requests.md)).

## Step 6: Stop the session

`Ctrl+C` in Cactus's terminal, or `cactus stop ~/my-project`: credentials and container are deleted, the record kept. About 5 minutes later (up to 15, for CloudTrail):

```bash
cactus scan                    # the recent sessions
cactus scan <session id>       # what the agent asked and did, and anything risky or unasked for
```

## What you have now

<!-- cards -->
- 🔐 **AWS**: read-only in the accounts you named, within the ceiling, rotated hourly; more only if you approve.
- 🧱 **Your machine**: the agent sees the workspace and its own home, never your `~/.aws`, SSO login or other folders.
- 🌿 **Git**: commits with your name and email; no push until you give it a [token](git.md) for the repository.
- 🌐 **Network**: open, until you turn on the [allowlist](egress.md#turning-on-the-allowlist) of the domains the container may reach.
- 📜 **The record**: prompts and tool calls saved on your host before they run, AWS calls in CloudTrail; no [budget](budget.md) yet.
- 🖥️ **The Web UI**: `cactus-ui` shows the same sessions, requests and reports in [your browser](ui.md#using-the-web-ui), as they happen.

What Cactus promises, whatever the agent does: [Security invariants](design/overview.md#security-invariants).

## Next steps

<!-- cards -->
- 🔐 [Permissions and oversight](session-policies.md): what a session may do, how it asks for more, and the reports and alerts on what it did.
- 🛡️ [Governance](budget.md): the budget, the network allowlist, git access and the agent's tools, for every session.
- ☁️ [Sessions](remote.md): remote sessions on EC2, usage limits and the schedule, Telegram and the terminal.

## Installing by hand

You need the AWS CLI v2 (`aws --version`); a container engine the `docker` CLI reaches (`docker run --rm hello-world`; [Platforms](platforms.md)); VS Code with [Remote - SSH](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-ssh), or Cursor or Kiro with theirs ([which](agents-and-editors.md#how-the-editor-attaches)), its command on the `PATH` of the shell you will use (`code --version`); Node.js for the Dev Containers CLI (`npm install -g @devcontainers/cli`); the OpenSSH client; Python 3.10+ with `venv` (`sudo apt install python3-venv` on Debian and Ubuntu); for the [mobile channel](telegram.md)'s QR codes, `qrencode` (`sudo apt install qrencode`, `brew install qrencode`). On Windows, all but the editor go inside WSL.

```bash
git clone https://github.com/f-lucini/Cactus.git cactus && cd cactus
python3 -m venv venv && venv/bin/pip install -e '.[ui]'      # [ui]: the Web UI's server
mkdir -p ~/.local/bin && ln -sf "$PWD/venv/bin/cactus" "$PWD/venv/bin/cactus-ui" ~/.local/bin/
cactus --help                  # not found? open a new terminal; on macOS, add ~/.local/bin to PATH in ~/.zshrc
```

To update: `./install.sh --update` ([Updating](updating.md)).
