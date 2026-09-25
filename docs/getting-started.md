# Getting started

This guide takes you from nothing to a working session in one AWS account: you install Cactus, deploy the IAM role the agent assumes, start a session, and stop it. About 5 minutes of work, plus the first image build (usually under 10).

**Topics**

- [Prerequisites](#prerequisites)
- [Step 1: Install Cactus](#step-1-install-cactus)
- [Step 2: Sign in to AWS](#step-2-sign-in-to-aws)
- [Step 3: Deploy the Cactus role](#step-3-deploy-the-cactus-role)
- [Step 4: Start a session](#step-4-start-a-session)
- [Step 5: Sign in to Claude Code](#step-5-sign-in-to-claude-code)
- [Step 6: Stop the session](#step-6-stop-the-session)
- [Platform notes](#platform-notes)
- [Next steps](#next-steps)

## Prerequisites

| Tool | Check |
|---|---|
| AWS CLI v2 | `aws --version` shows `aws-cli/2.x` |
| A Docker-compatible container engine, reached with the `docker` CLI: Docker Engine, colima, Podman or Docker Desktop ([Container engines](container-engines.md)) | `docker run --rm hello-world` |
| VS Code with the [Dev Containers extension](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers) | `code --version`, from the shell you will use |
| Python 3.10 or later | `python3 --version` (on Windows, `python --version`) |

Which engine to install, and what else your platform needs, is in [Platform notes](#platform-notes).

You also need an IAM Identity Center (SSO) profile in `~/.aws/config` for the account the agent will work in, with a permission set that can deploy a CloudFormation stack there (an administrator, for this guide). `aws configure sso` creates one.

## Step 1: Install Cactus

```bash
git clone <this repository> cactus
cd cactus
pip install --user -e .        # on Debian/Ubuntu, add --break-system-packages if pip refuses
cactus --help
```

On Windows, from PowerShell, install into a virtual environment instead:

```powershell
git clone <this repository> cactus
cd cactus
python -m venv venv
venv\Scripts\activate
pip install -e ".[ui]"
cactus --help
```

To also get the Web UI, install with `pip install --user -e '.[ui]'` and see [Web UI and VS Code](ui.md).

## Step 2: Sign in to AWS

```bash
aws sso login                     # or: aws sso login --profile <name>
aws sts get-caller-identity       # note the account and the permission set
```

The `Arn` looks like `arn:aws:sts::<account>:assumed-role/AWSReservedSSO_<PermissionSet>_<suffix>/<you>`. The next step reads that `<PermissionSet>` by itself: only the permission set you are signed in with will be allowed to assume the Cactus role. To have the role trust another one instead, see [Setting up AWS](aws-setup.md#deploying-with-flags).

## Step 3: Deploy the Cactus role

The role is the only thing Cactus needs in AWS. The policy you give it here is the role's own, so it is the **ceiling** of every session in that account: the most one will ever be able to do, whatever policy it is started with (step 4 picks that one). It deploys with a single command, no file to write:

```bash
# One account: a CloudFormation stack in the account your profile signs in to.
cactus setup -p <your profile>=poweruser

# A whole organization, from the management account: one CloudFormation StackSet
# per policy, on the organizational units you name (r-<root id> is all of them).
cactus setup -m <management profile> -o <ou-id>=poweruser -o <ou-id>=readonly

# ... and, optional, the Athena table the activity reports query, over the bucket
# the organization trail delivers to, in the log archive account.
cactus setup -m <management profile> -o <ou-id>=poweruser \
  -a <log archive profile>=<trail bucket>
```

Cactus works out the permission set you are signed in with, the region and the organization from your profile, shows what it will deploy, and asks before it touches anything. Answer `y`: the stack creates a role named `CactusAgentRole`, which is what a session assumes. Sessions still start read-only; you choose more per session.

Only the permission set you signed in with in step 2 may assume the role. To trust another one, to name the role, or for the setup file that covers the cases the flags do not, see [Setting up AWS](aws-setup.md#deploying-with-flags).

## Step 4: Start a session

```bash
cactus start ~/my-project                       # a session on that workspace: the `default` profile, read-only
cactus ~/my-project                             # the same thing: `start` is implied
cactus ~/my-project -p default=poweruser        # PowerUserAccess this session, within the role's ceiling
cactus ~/my-project -p 'dev-*=poweruser'        # every profile whose name matches, in the one session
cactus ~/my-project -p dev=poweruser -p prod    # two accounts at once; prod keeps the configured policy
```

Cactus then:

1. Asks before creating `~/my-project` if it does not exist.
2. Shows the session's profiles, accounts, role and policies, and asks you to confirm:

   ```
   Profile  Account       Role             Session policies (managed)  Inline
   ------------------------------------------------------------------------------------------
   default  111122223333  CactusAgentRole  ReadOnlyAccess              (deny sts:AssumeRole* only)
   ```

3. Assumes the role with that session policy and writes the credentials for the container.
4. The first time only, builds the tools image (AWS CLI, Terraform, git; a few minutes).
5. Opens VS Code attached to the container.

Leave the terminal open: it renews the credentials, and it is where you answer the agent's permission requests.

Profiles are the ones in your `~/.aws/config`; `-p` takes a name or a glob, and repeats. Whatever you ask for stays within the role's ceiling from step 3: it narrows, never widens. See [Session policies](session-policies.md).

## Step 5: Sign in to Claude Code

The first time, click the Claude icon in the VS Code sidebar and sign in with your claude.ai plan (Pro, Max, Team, Enterprise) or a Claude Console account. The login is kept on your machine and reused by every later session, in any workspace. To use Amazon Bedrock instead, see [Claude sign-in](sign-in.md).

Check the session from the container's terminal:

```bash
aws sts get-caller-identity          # assumed-role/CactusAgentRole/claude-<session id>
aws s3 ls                            # works: reads are allowed
aws s3 mb s3://cactus-test-$RANDOM   # AccessDenied: the session is read-only
```

Now ask Claude to do something in AWS. If it needs a permission the session does not have, a request appears on the terminal that started the session; see [Permission requests](permission-requests.md).

## Step 6: Stop the session

Press `Ctrl+C` in the terminal that runs Cactus, or from any other terminal:

```bash
cactus stop ~/my-project
```

The credential files are deleted, the container and its network are removed, and the session record is kept. Once CloudTrail has caught up, usually within a few minutes, you can see what the session did:

```bash
cactus report                  # lists recent sessions
cactus report <session id>     # the activity report
```

See [Reports and monitoring](reports.md).

## Platform notes

Cactus runs on four platforms. Each needs a container engine that the `docker` command reaches, VS Code with the Dev Containers extension on the same machine, and projects under your home directory. [Container engines](container-engines.md) compares the engines and their licences.

### Windows with WSL 2

Tested on: Windows with WSL 2 and Ubuntu, Docker Engine inside WSL, VS Code on Windows.

- Enable systemd in `/etc/wsl.conf` (`[boot]`, `systemd=true`), then run `wsl --shutdown` from PowerShell.
- Install Docker Engine inside WSL (`sudo apt-get install docker.io`, and add yourself to the `docker` group), or use Docker Desktop.
- Keep projects on the WSL file system (`/home/...`), not under `/mnt/c`.
- Run `aws sso login` and `cactus` from the WSL shell. `code` is the Windows VS Code; Cactus opens it on the `\\wsl.localhost\...` path.
- The desktop shortcut is a Windows shortcut on your Windows Desktop.

### Linux

Tested on: Ubuntu 24.04 LTS, Docker Engine 29.8.1, VS Code 1.139.1, Dev Containers 0.469.0, Python 3.12.

- Install Docker Engine (`sudo apt-get install docker.io` on Ubuntu, or Docker's own packages) and VS Code on the same machine.
- Add your user to the `docker` group (`sudo usermod -aG docker $USER`), then sign out and in again: Cactus and VS Code call `docker` without `sudo`.
- The desktop shortcut is an application entry, with a copy on the desktop when it has a folder (on GNOME it is marked as trusted, so it opens on a double-click).

### macOS

Tested on: macOS TODO(mac): versions, colima TODO(mac): versions, VS Code TODO(mac): versions, Python TODO(mac): versions.

- Install colima and the Docker CLI with Homebrew, then start the virtual machine:

  ```bash
  brew install colima docker
  colima start --vm-type vz --mount-type virtiofs
  ```

  Run `colima start` again after a restart. Docker Desktop works too, where your organization is licensed for it.
- Keep projects under your home directory, which colima and Docker Desktop share with the containers by default.
- The desktop shortcut is a `Cactus UI` app in `~/Applications` (Launchpad, Spotlight, the Dock) with an alias on the Desktop.

### Windows (native)

Cactus also runs on Windows itself, from PowerShell, with no WSL shell to use: Python, the AWS CLI, git and VS Code are the Windows ones, and the container engine runs its own Linux virtual machine in WSL 2.

Tested on: Windows Server 2025 (build 26100, the same code base as Windows 11 24H2), Python 3.13.15, Git for Windows 2.55, Node.js 22, VS Code 1.139.1 with Dev Containers 0.469.0, Podman 6.1.2 with the Docker CLI 29.8.1.

- Enable WSL 2: `wsl --install` from an elevated PowerShell, then restart. The sessions are Linux containers, and on Windows every engine (Docker Desktop too) runs them in a Linux virtual machine, WSL 2 being the standard one; you never use a WSL shell yourself. In a virtual machine, nested virtualization must be on.
- Install [Podman](https://podman.io) (the Windows installer installs for your user; on Windows Server run it elevated), then create and start its machine:

  ```powershell
  podman machine init --rootful
  podman machine start
  ```

  Run `podman machine start` again after a restart. The machine serves the Docker API on `\\.\pipe\docker_engine`.
- Put the Docker CLI on your `PATH`: the static `docker.exe` from [download.docker.com](https://download.docker.com/win/static/stable/x86_64/) (Apache-2.0) is enough. Cactus and VS Code call `docker`, not `podman`. Check with `docker version`: it must show both a client and a server. Docker Desktop works instead of both, where your organization is licensed for it.
- Install Cactus in a virtual environment ([Step 1](#step-1-install-cactus)) and run `aws sso login` and `cactus` from PowerShell. `~` in this guide is your user profile folder (`C:\Users\<you>`), so the configuration is in `C:\Users\<you>\.cactus`.
- Keep projects under your user profile folder.
- Files mounted into the container appear with mode `0777` (read-only mounts stay read-only). SSH needs a private key that others cannot read, so `git.ssh_key` does not suit Windows: use HTTPS tokens (`git.credentials`, see [Git security](git.md)).
- The desktop shortcut is a `.lnk` on your Desktop, wherever that folder is (also when it is redirected to OneDrive).

### On every platform

- The session's VS Code window closes by itself when the session stops (an extension baked into the tools image closes it just before the container goes away); a window with unsaved files asks first.
- The Web UI and the VS Code extension need no password: they sign in with the token in `~/.cactus/api-token` ([Web UI and VS Code](ui.md)). `cactus-ui --url` prints a sign-in address for a browser the launcher cannot open, and `cactus-ui --stop` stops the sessions the server runs before it exits.

## Next steps

- [Using the terminal](cli.md): every option, several accounts, the configuration file.
- [Session policies](session-policies.md): choose what each session may do.
- [Permission requests](permission-requests.md): how the agent asks for more, and how you answer.
- [Network access](egress.md) and [Git security](git.md): what the container can reach, and what stays on your machine.
- [Troubleshooting](troubleshooting.md), if something did not work.
