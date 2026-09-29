# Platforms

Cactus runs on Windows (from a WSL shell or natively from PowerShell), macOS and Linux. Every platform needs:

- A Docker-compatible engine that the `docker` command reaches ([Container engines](container-engines.md)).
- An editor on the same machine: VS Code with the Dev Containers extension, or (experimental) Cursor or Kiro, with its command (`code`, `cursor`, `kiro`) on the `PATH` of the shell you run Cactus in ([Agents and editors](agents-and-editors.md)).
- The editor set not to reopen its last windows ([below](#keep-the-editor-from-reopening-a-finished-session)).
- Your projects under your home directory.

**Topics**

- [Windows](#windows)
- [macOS](#macos)
- [Linux](#linux)
- [On every platform](#on-every-platform)
- [Keep the editor from reopening a finished session](#keep-the-editor-from-reopening-a-finished-session)
- [How it works](#how-it-works)

## Windows

Every Windows engine (Docker Desktop too) runs the session's Linux containers in WSL 2, so you need WSL 2 either way. The two setups differ in where Cactus and the engine run:

| | From a WSL shell | Natively from PowerShell |
|---|---|---|
| Cactus, Python, the AWS CLI, git | The Linux ones, inside WSL | The Windows ones |
| Container engine | Docker Engine inside WSL, or Docker Desktop | Podman (its machine runs on WSL 2) with the Docker CLI, or Docker Desktop |
| Projects | The WSL file system (`/home/...`) | Your user profile folder (`C:\Users\<you>`) |

Both setups:

- Enable WSL 2: `wsl --install` from an elevated PowerShell, then restart. In a virtual machine, turn on nested virtualization.
- Install VS Code (or Cursor, or Kiro) on Windows. Cactus opens the Windows editor, with its Windows settings.
- The desktop shortcut is a Windows shortcut on your Desktop (a `.lnk`, also when the Desktop is redirected to OneDrive).

### From a WSL shell

Tested on: Windows with WSL 2 and Ubuntu, Docker Engine inside WSL, VS Code on Windows.

- Enable systemd in `/etc/wsl.conf` (`[boot]`, `systemd=true`), then `wsl --shutdown` from PowerShell.
- Install Docker Engine inside WSL (`sudo apt-get install docker.io`, and add yourself to the `docker` group), or use Docker Desktop.
- Keep projects on the WSL file system, not under `/mnt/c`.
- Run `aws sso login` and `cactus` from the WSL shell. `code`, `cursor` and `kiro` are the Windows editors, opened on the `\\wsl.localhost\...` path; an editor installed after WSL started is on the `PATH` only in a new WSL terminal.
- Agent logins made on Windows sign in your WSL sessions too ([Agent sign-in](sign-in.md)).

### Natively from PowerShell

Tested on: Windows Server 2025 (build 26100, the code base of Windows 11 24H2), Python 3.13.15, Git for Windows 2.55, Node.js 22, VS Code 1.139.1 with Dev Containers 0.469.0, Podman 6.1.2 with the Docker CLI 29.8.1.

- Install [Podman](https://podman.io) (for your user; on Windows Server run the installer elevated), then create and start its machine; run `podman machine start` again after every restart. The machine serves the Docker API on `\\.\pipe\docker_engine`.

  ```powershell
  podman machine init --rootful
  podman machine start
  ```

- Put the Docker CLI on your `PATH` (Cactus and VS Code call `docker`, not `podman`): the static `docker.exe` from [download.docker.com](https://download.docker.com/win/static/stable/x86_64/) is enough. `docker version` must show a client and a server. Docker Desktop replaces both, where licensed.
- Install Cactus in a virtual environment ([Getting started, step 1](getting-started.md#step-1-install-cactus)) and run `aws sso login` and `cactus` from PowerShell. `~` in this guide is `C:\Users\<you>`, so the configuration is in `C:\Users\<you>\.cactus`.
- Keep projects under your user profile folder.
- Files mounted into the container appear with mode `0777` (read-only mounts stay read-only), and SSH refuses such a private key: use HTTPS tokens (`git.credentials`) rather than `git.ssh_key` ([Git security](git.md)).

## macOS

Tested on: macOS 26.7 on Apple silicon (M1), colima 0.10.3 (Docker Engine 29.5.2) with the Docker CLI 29.8.1, VS Code 1.139.1 with Dev Containers 0.469.0, Python 3.13.15, all from Homebrew.

- Install colima and the Docker CLI, then start the virtual machine (again after every restart):

  ```bash
  brew install colima docker
  colima start --vm-type vz --mount-type virtiofs
  ```

  colima becomes the Docker CLI's current context (`docker context ls`), and Cactus opens VS Code on it. Docker Desktop works too, where licensed.
- Keep projects under your home directory, which colima and Docker Desktop share with the containers.
- With colima, files shared from your Mac are readable and writable by the container user whatever their mode (read-only mounts stay read-only). Nothing to set up.
- The desktop shortcut is a `Cactus UI` app in `~/Applications` (Launchpad, Spotlight, the Dock) with an alias on the Desktop.
- A Claude Code login made on the Mac is in the Keychain and is not picked up: sign in once in a session ([Agent sign-in](sign-in.md)).

## Linux

Tested on: Ubuntu 24.04 LTS, Docker Engine 29.8.1, VS Code 1.139.1, Dev Containers 0.469.0, Python 3.12.

- Install Docker Engine (`sudo apt-get install docker.io`, or Docker's own packages) and VS Code.
- Add your user to the `docker` group (`sudo usermod -aG docker $USER`), then sign out and in again: Cactus and VS Code call `docker` without `sudo`.
- The desktop shortcut is an application entry, with a copy on the desktop when there is one (marked as trusted on GNOME, so it opens on a double-click).

## On every platform

- The session's editor window closes when the session stops (a window with unsaved files asks first). Cursor and Kiro may leave it open outside WSL: close it yourself ([Agents and editors](agents-and-editors.md#support-status)).
- The Web UI and the VS Code extension sign in with the token in `~/.cactus/api-token`, no password. `cactus-ui --url` prints a sign-in address for a browser the launcher cannot open; `cactus-ui --stop` stops the server's sessions before it exits ([Web UI and VS Code](ui.md)).

## Keep the editor from reopening a finished session

VS Code, Cursor and Kiro reopen at start the windows open when they last quit. A reopened session window fails, since its container and network went away with the session:

```
docker: Error response from daemon: failed to set up container networking: network cactus-<hash> not found
```

Kiro says *Could not establish connection to cactus-…* instead. Turn the restore off in the editor's **user** settings (a workspace or a container cannot set it): **Preferences: Open User Settings (JSON)** from the command palette, and add:

```json
{
  "window.restoreWindows": "none"
}
```

Start sessions again with Cactus (`cactus start`, or **Start again** in the Web UI), not from the editor's recent *Dev Container* or *SSH: cactus-…* entries.

The file, if you prefer to edit it directly:

| Platform | VS Code | Cursor | Kiro |
|---|---|---|---|
| Windows (native and from WSL) | `%APPDATA%\Code\User\settings.json` | `%APPDATA%\Cursor\User\settings.json` | `%APPDATA%\Kiro\User\settings.json` |
| macOS | `~/Library/Application Support/Code/User/settings.json` | `~/Library/Application Support/Cursor/User/settings.json` | `~/Library/Application Support/Kiro/User/settings.json` |
| Linux | `~/.config/Code/User/settings.json` | `~/.config/Cursor/User/settings.json` | `~/.config/Kiro/User/settings.json` |

From WSL the editor runs on Windows, so it is the Windows file (`%APPDATA%` is `/mnt/c/Users/<you>/AppData/Roaming`), not the WSL remote's settings. For VS Code Insiders the folder is `Code - Insiders`.

The operating system can start the editor again by itself; with the setting above it then opens no session window:

- **Windows**: **Settings → Accounts → Sign-in options → Automatically save my restartable apps and restart them when I sign back in**. WSL itself starts again empty.
- **macOS**: **Reopen windows when logging back in**, in the *Log Out* and *Restart* dialogs. Run `colima start` before the next session.
- **Linux**: only with session saving set up on your desktop.

**The "Reopen in Container" prompt.** A workspace keeps the `.devcontainer/devcontainer.json` of its last session, so opening the folder outside a session shows *Folder contains a Dev Container configuration file. Reopen folder to develop in a container*. Reopening there starts a container with no credentials, no session rules and no journal: always start sessions with Cactus. To stop the prompt (Cactus's own sessions are not affected):

- **VS Code**: **Don't Show Again…** in the prompt, then **Current Folder** or **Any Folder** (kept in VS Code's own state, not in a settings file).
- **Cursor**: `"dev.containers.showReopenInContainerPrompt": false` in the user settings (every folder) or in the folder's `.vscode/settings.json`.
- **Kiro** does not ask.

If a window was reopened anyway, close it and remove the container it tried to create (left in the *Created* state; the next session on that workspace removes it too):

```bash
docker ps -a --filter status=created --filter label=cactus.workspace --format '{{.ID}} {{.Names}}'
docker rm <id>
```

## How it works

[Platforms and engines](design/platforms.md), in [Architecture and design](design/overview.md).
