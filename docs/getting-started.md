# Getting started

From nothing to a first session in one AWS account: about 5 minutes, plus the first image build (under 10). The example uses Claude Code in VS Code; for the others, see [Agents and editors](agents-and-editors.md).

You need Linux, macOS or WSL, and an AWS profile allowed to deploy a CloudFormation stack that creates an IAM role (or an administrator who [deploys it for you](aws-setup.md#deploying-from-the-aws-console)).

## Step 1: Install Cactus

```bash
git clone https://github.com/f-lucini/Cactus.git cactus && cd cactus
./install.sh                     # --ide cursor or --ide kiro; --check only lists what is missing; --yes asks nothing
```

The script installs the missing prerequisites once you agree (apt, Homebrew, AWS's installer; on WSL, the editor on Windows with `winget`), then Cactus, and puts `cactus` and `cactus-ui` on your `PATH` (adding `~/.local/bin` to your shell's startup file if needed). What it cannot do (no `sudo`, a step on Windows) is printed at the end. It is safe to run again. On Windows, run it in a WSL shell: Cactus does not run from PowerShell. Another distribution, or by hand: [below](#installing-by-hand).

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

Answer `y` to the plan. This creates `CactusAgentRole`, the only thing Cactus needs in AWS. Its policy is the **ceiling**: the most any session can do in that account. IAM Identity Center cannot narrow a permission set's credentials; a role can. Organizations and other ways: [Setting up AWS](aws-setup.md). No role at all: [not recommended](cli.md#without-the-cactus-role).

## Step 4: Start a session

```bash
cactus ~/my-project -p <name>                 # read-only (ReadOnlyAccess); -p <name>=poweruser for more
```

Cactus asks before creating a missing folder, shows the accounts, role and policies, and waits for `y`:

```
Profile  Account       Role             Session policies (managed)  Inline
default  111122223333  CactusAgentRole  ReadOnlyAccess              (deny sts:AssumeRole* only)
```

It assumes the role with that session policy, builds the tools image the first time (a few minutes), and opens the editor on the container.

**Leave the terminal open.** It renews the credentials (an hour at most) and shows the agent's requests. With IAM Identity Center it warns you half an hour before your sign-in ends: run `aws sso login` again. Every option: [Using the terminal](cli.md#starting-a-session).

## Step 5: Sign in to the agent

Click the Claude icon in the sidebar and sign in with a claude.ai plan or a Claude Console account, once: every session reuses it, and a login already on your machine is picked up. Other ways: [Agent sign-in](sign-in.md). Then, in the container's terminal:

```bash
aws sts get-caller-identity          # assumed-role/CactusAgentRole/session-<session id>
aws s3 ls                            # works: reads are allowed
aws s3 mb s3://cactus-test-$RANDOM   # AccessDenied: the session is read-only
```

When the agent needs more, a request appears in the terminal ([Permission requests](permission-requests.md)).

## Step 6: Stop the session

`Ctrl+C` in Cactus's terminal, or `cactus stop ~/my-project`. Cactus deletes the credentials and the container, and keeps the session's record. About 5 minutes later (up to 15, for CloudTrail):

```bash
cactus scan                    # the recent sessions
cactus scan <session id>       # what the agent asked and did, and anything risky or unasked for
```

## What you have now

By default the agent gets:

- **In AWS**: read-only access in the accounts you named, within the ceiling, rotated hourly. It can ask for more; only you approve.
- **On your machine**: the workspace and its own agent home. Never your `~/.aws`, SSO login, SSH agent or git credentials, unless you [attach with Dev Containers](agents-and-editors.md#with-dev-containers).
- **Git**: your git name and email; no push until you give it a [token](git.md).
- **The network**: open, until you turn on the [allowlist](egress.md#turning-on-the-allowlist).
- **The record**: every prompt and tool call on your machine before it runs; AWS calls in CloudTrail. No budget until you [set one](reports.md#session-budget).

What this protects and what it does not: [Security at a glance](security.md).

## Next steps

[Using the terminal](cli.md) or the [Web UI](ui.md) · [Session policies](session-policies.md) · [Reports and monitoring](reports.md) · [Network access](egress.md) · [Git security](git.md) · [Configuration](configuration.md) · [Troubleshooting](troubleshooting.md) · [Architecture and design](design/overview.md)

## Installing by hand

You need the AWS CLI v2 (`aws --version`), a container engine reached with the `docker` CLI (`docker run --rm hello-world`; see [Platforms](platforms.md)), VS Code with the [Remote - SSH extension](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-ssh), Cursor or Kiro with theirs ([which](agents-and-editors.md#how-the-editor-attaches); `code --version`, `cursor --version` or `kiro --version` from the shell you will use), Node.js for the Dev Containers CLI (`npm install -g @devcontainers/cli`), the OpenSSH client, and Python 3.10+ with `venv` (`sudo apt install python3-venv` on Debian and Ubuntu). On Windows, all but the editor go inside WSL.

```bash
git clone https://github.com/f-lucini/Cactus.git cactus && cd cactus
python3 -m venv venv && venv/bin/pip install -e '.[ui]'      # [ui]: the Web UI's server
mkdir -p ~/.local/bin && ln -sf "$PWD/venv/bin/cactus" "$PWD/venv/bin/cactus-ui" ~/.local/bin/
cactus --help                  # not found? open a new terminal; on macOS, add ~/.local/bin to PATH in ~/.zshrc
```

A virtual environment because most systems refuse `pip install` outside one. To update: `cactus update` ([Updating](updating.md)).
