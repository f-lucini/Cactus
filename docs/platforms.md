# Platforms and container engines

Cactus runs on Windows (inside WSL), macOS and Linux. Every platform needs a container engine the `docker` command reaches, an editor on the same machine with its command (`code`, `cursor`, `kiro`) on the `PATH` ([Agents and editors](agents-and-editors.md)), the editor set [not to reopen its last windows](#keep-the-editor-from-reopening-a-finished-session), and your projects under your home directory.

## Container engines

Any engine the `docker` command reaches works, Podman included.

| Platform | Recommended (tested, no subscription) | Alternative |
|---|---|---|
| Windows (inside WSL) | Docker Engine inside WSL | Docker Desktop, with its WSL integration |
| macOS | colima (a small Linux VM) with the Docker CLI | Docker Desktop |
| Linux | Docker Engine | Docker Desktop |

Docker Engine and the Docker CLI are Apache-2.0, colima is MIT; **Docker Desktop** needs a paid subscription in larger organizations ([Docker's terms](https://www.docker.com/pricing/)).

### Checking the engine

```bash
docker version                 # both a Client and a Server section
docker run --rm hello-world    # pulls and runs a container
```

Only a client: start the engine (`colima start`, Docker Desktop, `sudo systemctl start docker`; several engines: `docker context ls`). `permission denied` on the socket (Linux, WSL): your user is not in the `docker` group yet.

## Windows

Cactus, Python, the AWS CLI and git run inside WSL 2; the editor and browser on Windows. Keep projects in the WSL file system (`/home/...`), not under `/mnt/c`. Started from PowerShell, Cactus stops with a message pointing here.

Tested on: Windows Server 2025 (build 26100, the code base of Windows 11 24H2), WSL 2 with Ubuntu 24.04, Docker Engine inside WSL, VS Code and Cursor on Windows, attached over SSH (Windows' OpenSSH) and with Dev Containers.

1. **WSL 2**: `wsl --install` from an elevated PowerShell, then restart. In a virtual machine, turn on nested virtualization.
2. **systemd**: `[boot]` and `systemd=true` in `/etc/wsl.conf`, then `wsl --shutdown`.
3. **Docker Engine inside WSL** (`sudo apt-get install docker.io`, join the `docker` group), or Docker Desktop with WSL integration on for your distribution.
4. **The editor on Windows**, opened with its Windows settings. One installed after WSL started is on the `PATH` only in a new WSL terminal. Over SSH it uses Windows' OpenSSH and your Windows `~/.ssh`, whose session entry reaches Docker through `wsl.exe`. VS Code asks once per workspace for the remote platform (**Linux**) unless its settings say so ([how](agents-and-editors.md#over-ssh)).
5. **Cactus inside WSL** ([Getting started](getting-started.md#step-1-install-cactus)): sign in to AWS there (`aws sso login`) and run `cactus` from the WSL shell.

Agent logins made on Windows work in WSL ([Agent sign-in](sign-in.md)). The desktop shortcut is a `.lnk` on your Windows Desktop (OneDrive's too) that starts the server in WSL.

### The Web UI and the extension from Windows

The browser and extension reach the server in WSL at `http://127.0.0.1:8420` through WSL's localhost forwarding (on by default with NAT); mirrored networking (`networkingMode=mirrored`) works too. The extension reads the token through `\\wsl.localhost\<distro>` and runs **Start/Stop API Server** in a terminal of that distribution.

The browser cannot connect while `cactus-ui --status` says the server runs? Forwarding is off: in `%UserProfile%\.wslconfig`, remove `localhostForwarding=false` from `[wsl2]` (or set `true`), or use mirrored networking, then `wsl --shutdown` and start the server again.

## macOS

Tested on: macOS 26.7 on Apple silicon (M1) and 26.6 on an M2, colima 0.10.3 (Docker Engine 29.5.2) with the Docker CLI 29.9.0, VS Code 1.141.0 with Dev Containers 0.469.0, Python 3.13.16, all from Homebrew; on the M2 also Cursor 3.24 and Kiro 1.2.56 with Open Remote - SSH ([experimental](agents-and-editors.md#support-status)).

```bash
brew install colima docker
colima start --vm-type vz --mount-type virtiofs   # again after every restart
```

colima becomes the current Docker context; Docker Desktop works where licensed. Your home directory is shared with the containers. The desktop shortcut is a `Cactus UI` app in `~/Applications`, with an alias on the Desktop. A Claude login in the Keychain is not used: sign in once in a session.

## Linux

Tested on: Ubuntu 24.04 LTS, Docker Engine 29.8.1, VS Code 1.139.1, Dev Containers 0.469.0, Python 3.12; VS Code and Cursor over SSH (Remote - SSH 0.128, Cursor's 1.1.16).

Install Docker Engine (`sudo apt-get install docker.io`, or Docker's packages) and VS Code, then `sudo usermod -aG docker $USER` and sign in again. The desktop shortcut is an application entry, copied to the desktop if there is one (trusted on GNOME).

Not tested, best effort: Fedora, RHEL and its rebuilds (Rocky, Alma, Amazon Linux 2023), Arch and openSUSE. `install.sh` installs git, curl, qrencode, unzip, Python 3.10 or later (3.11 beside an older system Python), Node.js 20 or later, the OpenSSH client and the AWS CLI with `dnf` (or `yum`), `pacman` or `zypper`, and prints the commands for Docker Engine and VS Code:

| Distribution | Docker Engine | VS Code |
|---|---|---|
| Fedora | `moby-engine`, or `docker-ce` from Docker's repository | Microsoft's rpm repository |
| RHEL, Rocky, Alma | `docker-ce` from Docker's repository | Microsoft's rpm repository |
| Amazon Linux 2023 | `docker` | Microsoft's rpm repository |
| Arch | `docker` | `visual-studio-code-bin` from the AUR: Arch's `code` is Code - OSS, without Remote - SSH and Dev Containers |
| openSUSE | `docker` | Microsoft's rpm repository |

Then `sudo systemctl enable --now docker`, `sudo usermod -aG docker $USER` and sign in again. On RHEL and its rebuilds, `qrencode` comes from [EPEL](https://docs.fedoraproject.org/en-US/epel/). Other distributions (Alpine, say): `install.sh --check` lists what is missing.

## On every platform

The editor window closes at stop (asking about unsaved files); outside WSL, Cursor and Kiro may leave it open. The Web UI and extension sign in with the token in `~/.cactus/api-token`, no password ([Web UI](ui.md)).

## Keep the editor from reopening a finished session

VS Code, Cursor and Kiro reopen the windows open when they quit. A session window then fails, its container gone: `network cactus-<hash> not found` (Kiro: *Could not establish connection to cactus-…*). In the editor's **user** settings (**Preferences: Open User Settings (JSON)**; a workspace cannot set it):

```json
{ "window.restoreWindows": "none" }
```

The file is `<folder>/Code/User/settings.json` (`Cursor`, `Kiro` or `Code - Insiders` for those editors):

| Platform | `<folder>` |
|---|---|
| Windows | `%APPDATA%`; from WSL, `/mnt/c/Users/<you>/AppData/Roaming`, not the WSL remote's settings |
| macOS | `~/Library/Application Support` |
| Linux | `~/.config` |

Start sessions again with Cactus (`cactus start`, **Start again**), not from the editor's recent *Dev Container* or *SSH: cactus-…* entries. The setting also covers an editor the system restarts. To stop that restart:

- **Windows**: *Settings › Accounts › Sign-in options › Automatically save my restartable apps…* (WSL starts again empty).
- **macOS**: untick **Reopen windows when logging back in**; run `colima start` before the next session.
- **Linux**: only if you set up desktop session saving.

**"Reopen in Container": do not accept.** With Dev Containers (`attach: dev-container`) the workspace keeps its last `.devcontainer/devcontainer.json`, so opened outside a session it offers a container with no credentials, rules or journal. To silence it (sessions are unaffected): VS Code, **Don't Show Again…** (**Current Folder** or **Any Folder**); Cursor, `"dev.containers.showReopenInContainerPrompt": false`; Kiro does not ask.

A window that reopened anyway leaves a container in the *Created* state (the next session there removes it too):

```bash
docker ps -a --filter status=created --filter label=cactus.workspace --format '{{.ID}} {{.Names}}'
docker rm <id>
```

## Known differences

- **Capabilities**: Docker shows `ALL` dropped, Podman lists what it removed; the set is the same.
- **Resource limits**: an engine with no cgroup controller (Podman without systemd) cannot limit memory, processes or CPU. Cactus warns once and runs its helpers (egress proxy, analysis sandbox) without limits; their isolation (no capabilities, read-only root, own network) is unchanged.
- **colima file ownership**: any container user can write shared files, except read-only mounts.
- **Reaching the host**: on Docker Desktop and colima (`host.lima.internal`, `host.docker.internal`), containers reach your `127.0.0.1`, where the API's [token](design/overview.md#the-web-ui-and-its-tokens) keeps them out.

## How it works

Design: [The same session everywhere](design/container.md#the-same-session-everywhere).
