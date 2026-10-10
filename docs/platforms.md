# Platforms and container engines

Cactus runs on Windows (inside WSL), macOS and Linux. Every platform needs:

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
| Windows (inside WSL) | Docker Engine inside WSL | Docker Desktop, with its WSL integration |
| macOS | colima with the Docker CLI | Docker Desktop |
| Linux | Docker Engine | Docker Desktop |

colima runs containers in a small Linux virtual machine. Other engines reached with the `docker` command, Podman for one, work too. Docker Engine and the Docker CLI are Apache-2.0, colima is MIT; **Docker Desktop** needs a paid subscription in larger organizations ([Docker's licence terms](https://www.docker.com/pricing/)).

### Checking the engine

From the shell you run Cactus in:

```bash
docker version                 # both a Client and a Server section
docker run --rm hello-world    # pulls and runs a container
```

If `docker version` shows only the client, start the engine (`colima start`, Docker Desktop, or `sudo systemctl start docker`); with several engines, check `docker context ls`. `permission denied` on the Docker socket (Linux, WSL): your user is not in the `docker` group yet.

## Windows

On Windows, Cactus runs inside WSL 2 (Windows Subsystem for Linux), and the editor runs on Windows:

| | Where |
|---|---|
| Cactus, Python, the AWS CLI, git | Inside WSL: the Linux ones |
| Container engine | Docker Engine inside WSL, or Docker Desktop with its WSL integration turned on for your distribution |
| Projects | The WSL file system (`/home/...`), not under `/mnt/c` |
| Editor (VS Code, Cursor, Kiro) and browser | Windows |

Cactus does not run in Windows' own Python, from PowerShell: it stops with a message pointing here.

Tested on: Windows Server 2025 (build 26100, the code base of Windows 11 24H2), WSL 2 with Ubuntu 24.04, Docker Engine inside WSL, VS Code on Windows.

- Enable WSL 2: `wsl --install` from an elevated PowerShell, then restart. In a virtual machine, turn on nested virtualization.
- Enable systemd: `[boot]` and `systemd=true` in `/etc/wsl.conf`, then `wsl --shutdown` from PowerShell.
- Install Docker Engine inside WSL (`sudo apt-get install docker.io`, and add yourself to the `docker` group), or use Docker Desktop with its WSL integration.
- Install the editor on Windows. Cactus opens the Windows editor, with its Windows settings. An editor installed after WSL started is on the `PATH` only in a new WSL terminal.
- Install Cactus inside WSL ([Getting started, step 1](getting-started.md#step-1-install-cactus)), sign in to AWS there (`aws sso login`, with IAM Identity Center) and run `cactus` from the WSL shell.
- Agent logins made on Windows also work in WSL ([Agent sign-in](sign-in.md)).
- The desktop shortcut is a `.lnk` on your Windows Desktop (OneDrive's too) that starts the Web UI's server in WSL.

### The Web UI and the extension from Windows

The browser and the VS Code extension run on Windows and reach the Web UI's server in WSL at `http://127.0.0.1:8420`, through WSL's localhost forwarding. It is on by default (NAT networking); WSL's mirrored networking (`networkingMode=mirrored`) works too. The extension reads the server's token through `\\wsl.localhost\<distro>`, and runs **Start API Server** and **Stop API Server** in a terminal of that distribution.

If the browser cannot reach the server while `cactus-ui --status` in WSL says it runs, the forwarding is off. In `%UserProfile%\.wslconfig` on Windows, remove `localhostForwarding=false` from the `[wsl2]` section (or set it to `true`), or switch to mirrored networking, then run `wsl --shutdown` from PowerShell and start the server again.

## macOS

Tested on: macOS 26.7 on Apple silicon (M1) and macOS 26.6 on an M2, colima 0.10.3 (Docker Engine 29.5.2) with the Docker CLI 29.9.0, VS Code 1.141.0 with Dev Containers 0.469.0, Python 3.13.16, all from Homebrew; on the M2 also Cursor 3.24 and Kiro 1.2.56 with Open Remote - SSH (experimental: [Support status](agents-and-editors.md#support-status)).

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

- Windows: `%APPDATA%`. From WSL, that is `/mnt/c/Users/<you>/AppData/Roaming`, not the WSL remote's settings.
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
- **Resource limits**: an engine that hands its containers no cgroup controller (Podman without systemd, for one) cannot limit them in memory, processes or CPU. Cactus warns once and runs its own helpers (the egress proxy, the analysis sandbox) without those limits. Their isolation is unchanged: no capabilities, a read-only root, their own network.
- **File ownership on macOS with colima**: any container user can write shared files, except read-only mounts. Nothing to set up.
- **Reaching the host**: on Docker Desktop and colima (as `host.lima.internal` or `host.docker.internal`), containers can reach your machine's `127.0.0.1`, where the Web UI's API listens. Its token keeps them out ([The Web UI server](design/overview.md#the-web-ui-and-its-tokens)).

## How it works

[The same session everywhere](design/container.md#the-same-session-everywhere), in [Architecture and design](design/overview.md).
