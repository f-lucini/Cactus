# Platforms and container engines

Cactus runs on Windows (from a WSL shell or from PowerShell), macOS and Linux. Every platform needs:

- A container engine that the `docker` command reaches ([Container engines](#container-engines)).
- An editor on the same machine (VS Code with the Dev Containers extension, or experimental Cursor or Kiro), with its command (`code`, `cursor`, `kiro`) on the `PATH` ([Agents and editors](agents-and-editors.md)).
- The editor set not to reopen its last windows ([below](#keep-the-editor-from-reopening-a-finished-session)).
- Your projects under your home directory.

**Topics**

- [Container engines](#container-engines)
- [Windows](#windows)
- [macOS](#macos)
- [Linux](#linux)
- [On every platform](#on-every-platform)
- [Keep the editor from reopening a finished session](#keep-the-editor-from-reopening-a-finished-session)
- [Known differences](#known-differences)
- [How it works](#how-it-works)

## Container engines

Cactus, like VS Code, uses the `docker` command, so any engine it reaches works:

| Platform | Recommended (tested, no subscription) | Alternative |
|---|---|---|
| Windows, from a WSL shell | Docker Engine inside WSL | Docker Desktop |
| Windows, natively from PowerShell | Podman with the Docker CLI (`docker.exe`) on `PATH` | Docker Desktop |
| macOS | colima with the Docker CLI | Docker Desktop |
| Linux | Docker Engine | Docker Desktop |

Podman and colima run containers in a small Linux virtual machine. Docker Engine, the Docker CLI and Podman are Apache-2.0, colima is MIT; **Docker Desktop** needs a paid subscription in larger organizations ([Docker's licence terms](https://www.docker.com/pricing/)).

### Checking the engine

From the shell you run Cactus in:

```bash
docker version                 # both a Client and a Server section
docker run --rm hello-world    # pulls and runs a container
```

If `docker version` shows only the client, start the engine (`colima start`, `podman machine start`, Docker Desktop, or `sudo systemctl start docker`); with several engines, check `docker context ls`. `permission denied` on the Docker socket (Linux, WSL): your user is not in the `docker` group yet.

## Windows

WSL 2 (Windows Subsystem for Linux) runs Linux inside Windows. Every Windows engine runs its containers in it, so you need it in both setups:

| | From a WSL shell | Natively from PowerShell |
|---|---|---|
| Cactus, Python, the AWS CLI, git | The Linux ones, inside WSL | The Windows ones |
| Container engine | Docker Engine inside WSL, or Docker Desktop | Podman with the Docker CLI, or Docker Desktop |
| Projects | The WSL file system (`/home/...`) | Your user profile folder (`C:\Users\<you>`) |

For both setups:

- Enable WSL 2: `wsl --install` from an elevated PowerShell, then restart. In a virtual machine, turn on nested virtualization.
- Install the editor on Windows. Cactus opens the Windows editor, with its Windows settings.
- The desktop shortcut is a `.lnk` on your Desktop (OneDrive's too).

### From a WSL shell

Tested on: WSL 2 with Ubuntu, Docker Engine inside WSL, VS Code on Windows.

- Enable systemd: `[boot]` and `systemd=true` in `/etc/wsl.conf`, then `wsl --shutdown` from PowerShell.
- Install Docker Engine inside WSL (`sudo apt-get install docker.io`, and add yourself to the `docker` group), or use Docker Desktop.
- Keep projects on the WSL file system, not under `/mnt/c`.
- Sign in to AWS (`aws sso login`, with IAM Identity Center) and run `cactus` from the WSL shell. An editor installed after WSL started is on the `PATH` only in a new WSL terminal.
- Agent logins made on Windows also work in WSL ([Agent sign-in](sign-in.md)).

### Natively from PowerShell

Tested on: Windows Server 2025 (build 26100, the code base of Windows 11 24H2), Python 3.13.15, Git for Windows 2.55, Node.js 22, VS Code 1.139.1 with Dev Containers 0.469.0, Podman 6.1.2 with the Docker CLI 29.8.1.

- Install [Podman](https://podman.io) for your user (on Windows Server, run the installer elevated). Create and start its machine, the Linux virtual machine that runs the containers, and start it again after every restart:

  ```powershell
  podman machine init --rootful
  podman machine start
  ```

- Put the Docker CLI on your `PATH`, since Cactus and VS Code call `docker`: the static `docker.exe` from [download.docker.com](https://download.docker.com/win/static/stable/x86_64/) is enough. `docker version` must show a client and a server. Where licensed, Docker Desktop replaces both.
- Install Cactus in a virtual environment ([Getting started, step 1](getting-started.md#step-1-install-cactus)). Sign in to AWS and run `cactus` from PowerShell. `~` in this guide is `C:\Users\<you>`, so the configuration is in `C:\Users\<you>\.cactus`.
- For git, use `git.credentials`, not `git.ssh_key` ([Known differences](#known-differences)).

## macOS

Tested on: macOS 26.7 on Apple silicon (M1), colima 0.10.3 (Docker Engine 29.5.2) with the Docker CLI 29.8.1, VS Code 1.139.1 with Dev Containers 0.469.0, Python 3.13.15, all from Homebrew.

- Install colima and the Docker CLI, and start colima (again after every restart):

  ```bash
  brew install colima docker
  colima start --vm-type vz --mount-type virtiofs
  ```

  colima becomes the current Docker context (`docker context ls`). Docker Desktop works too, where licensed.
- Keep projects under your home directory, which is shared with the containers.
- The desktop shortcut is a `Cactus UI` app in `~/Applications` (Launchpad, Spotlight, the Dock), with an alias on the Desktop.
- Cactus cannot use a Claude Code login kept in the Mac's Keychain: sign in once in a session ([Agent sign-in](sign-in.md)).

## Linux

Tested on: Ubuntu 24.04 LTS, Docker Engine 29.8.1, VS Code 1.139.1, Dev Containers 0.469.0, Python 3.12.

- Install Docker Engine (`sudo apt-get install docker.io`, or Docker's own packages) and VS Code.
- Add your user to the `docker` group (`sudo usermod -aG docker $USER`), then sign out and in again.
- The desktop shortcut is an application entry, copied to the desktop if there is one (trusted on GNOME, so a double-click opens it).

## On every platform

- The editor window closes when the session stops (with unsaved files, it asks first). Outside WSL, Cursor and Kiro may leave it open: close it yourself ([Support status](agents-and-editors.md#support-status)).
- The Web UI and the VS Code extension sign in with the token in `~/.cactus/api-token`, with no password ([Web UI and VS Code](ui.md)).

## Keep the editor from reopening a finished session

VS Code, Cursor and Kiro reopen the windows open when they last quit. A reopened session window fails, since its container and network are gone:

```
docker: Error response from daemon: failed to set up container networking: network cactus-<hash> not found
```

(Kiro: *Could not establish connection to cactus-…*.)

Turn this off in the editor's **user** settings (a workspace or container cannot set it): **Preferences: Open User Settings (JSON)**, then add:

```json
{
  "window.restoreWindows": "none"
}
```

Start sessions again with Cactus (`cactus start`, or **Start again** in the Web UI), not from the editor's recent *Dev Container* or *SSH: cactus-…* entries.

The file is `<folder>/Code/User/settings.json` (`Cursor`, `Kiro` or `Code - Insiders` in place of `Code` for those editors), where `<folder>` is:

- Windows, native and from WSL: `%APPDATA%`. From WSL, that is `/mnt/c/Users/<you>/AppData/Roaming`, not the WSL remote's settings.
- macOS: `~/Library/Application Support`.
- Linux: `~/.config`.

The operating system can also restart the editor. With the setting above, it opens no session window. Where to turn it off:

- **Windows**: **Settings → Accounts → Sign-in options → Automatically save my restartable apps and restart them when I sign back in**. WSL itself starts again empty.
- **macOS**: **Reopen windows when logging back in** (*Log Out* and *Restart* dialogs). Run `colima start` before the next session.
- **Linux**: only if you set up session saving on your desktop.

**The "Reopen in Container" prompt.** A workspace keeps its last session's `.devcontainer/devcontainer.json`, so opening the folder outside a session offers *Folder contains a Dev Container configuration file. Reopen folder to develop in a container*. Do not accept: that container has no credentials, no session rules and no journal. To stop the prompt (Cactus's sessions are not affected):

- **VS Code**: **Don't Show Again…**, then **Current Folder** or **Any Folder**.
- **Cursor**: `"dev.containers.showReopenInContainerPrompt": false` in the user settings (every folder) or the folder's `.vscode/settings.json`.
- **Kiro** does not ask.

If a window reopened anyway, close it and remove the container it created, left in the *Created* state (the next session on that workspace also removes it):

```bash
docker ps -a --filter status=created --filter label=cactus.workspace --format '{{.ID}} {{.Names}}'
docker rm <id>
```

## Known differences

- **Capabilities**: Docker shows `ALL` dropped, Podman lists what it removed. The enforced set is the same.
- **File modes on native Windows**: mounted files show mode `0777`. Read-only mounts stay read-only, so the container still cannot change the credentials, session files, `.git/config` or `.git/hooks`. But SSH refuses such a private key: use `git.credentials`, not `git.ssh_key` ([Git security](git.md)).
- **Resource limits with Podman on Windows**: Podman's machine on WSL hands its containers no cgroup controller, so no container there can be limited in memory, processes or CPU. Cactus warns once and runs its own helpers (the egress proxy, the analysis sandbox) without those limits. Their isolation is unchanged: no capabilities, a read-only root, their own network.
- **File ownership on macOS with colima**: any container user can write shared files, except read-only mounts. Nothing to set up.
- **Reaching the host**: on Docker Desktop and colima (as `host.lima.internal` or `host.docker.internal`), containers can reach your machine's `127.0.0.1`, where the Web UI's API listens. Its token keeps them out ([The Web UI server](design/overview.md#the-web-ui-and-its-tokens)). With Podman on Windows, containers cannot reach the API.

## How it works

[The same session everywhere](design/container.md#the-same-session-everywhere), in [Architecture and design](design/overview.md).
