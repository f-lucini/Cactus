# Platforms

Cactus runs on Windows (from a WSL shell or natively from PowerShell), macOS and Linux. Every platform needs:

- A Docker-compatible container engine that the `docker` command reaches. [Container engines](container-engines.md) compares the engines and their licences.
- VS Code with the Dev Containers extension, on the same machine (Cursor and Kiro work too, as experimental editors: see [Agents and editors](agents-and-editors.md#support-status)).
- Your projects under your home directory.

**Topics**

- [Windows](#windows)
- [macOS](#macos)
- [Linux](#linux)
- [On every platform](#on-every-platform)

## Windows

The sessions are Linux containers, and on Windows every engine (Docker Desktop too) runs them in a Linux virtual machine, WSL 2 being the standard one. So you need WSL 2 whichever way you run Cactus. There are two setups, and they differ in where Cactus and the container engine run:

| | From a WSL shell | Natively from PowerShell |
|---|---|---|
| Cactus, Python, the AWS CLI, git | The Linux ones, inside WSL | The Windows ones |
| Container engine | Docker Engine inside WSL, or Docker Desktop | Podman (its machine runs on WSL 2) with the Docker CLI, or Docker Desktop |
| Projects | The WSL file system (`/home/...`) | Your user profile folder (`C:\Users\<you>`) |

### What both setups need

- Enable WSL 2: `wsl --install` from an elevated PowerShell, then restart. In a virtual machine, nested virtualization must be on.
- Install VS Code on Windows, with the Dev Containers extension. In both setups Cactus opens the Windows VS Code.
- The desktop shortcut is a Windows shortcut on your Windows Desktop.

### From a WSL shell

Tested on: Windows with WSL 2 and Ubuntu, Docker Engine inside WSL, VS Code on Windows.

- Enable systemd in `/etc/wsl.conf` (`[boot]`, `systemd=true`), then run `wsl --shutdown` from PowerShell.
- Install Docker Engine inside WSL (`sudo apt-get install docker.io`, and add yourself to the `docker` group), or use Docker Desktop.
- Keep projects on the WSL file system (`/home/...`), not under `/mnt/c`.
- Run `aws sso login` and `cactus` from the WSL shell. `code` is the Windows VS Code; Cactus opens it on the `\\wsl.localhost\...` path.

### Natively from PowerShell

Python, the AWS CLI, git and VS Code are the Windows ones, and the container engine runs its own Linux virtual machine in WSL 2; you never use a WSL shell yourself.

Tested on: Windows Server 2025 (build 26100, the same code base as Windows 11 24H2), Python 3.13.15, Git for Windows 2.55, Node.js 22, VS Code 1.139.1 with Dev Containers 0.469.0, Podman 6.1.2 with the Docker CLI 29.8.1.

- Install [Podman](https://podman.io) (the Windows installer installs for your user; on Windows Server run it elevated), then create and start its machine:

  ```powershell
  podman machine init --rootful
  podman machine start
  ```

  Run `podman machine start` again after a restart. The machine serves the Docker API on `\\.\pipe\docker_engine`.
- Put the Docker CLI on your `PATH`: the static `docker.exe` from [download.docker.com](https://download.docker.com/win/static/stable/x86_64/) (Apache-2.0) is enough. Cactus and VS Code call `docker`, not `podman`. Check with `docker version`: it must show both a client and a server. Docker Desktop works instead of both, where your organization is licensed for it.
- Install Cactus in a virtual environment ([Getting started, step 1](getting-started.md#step-1-install-cactus)) and run `aws sso login` and `cactus` from PowerShell. `~` in this guide is your user profile folder (`C:\Users\<you>`), so the configuration is in `C:\Users\<you>\.cactus`.
- Keep projects under your user profile folder.
- Files mounted into the container appear with mode `0777` (read-only mounts stay read-only). SSH needs a private key that others cannot read, so `git.ssh_key` does not suit this setup: use HTTPS tokens (`git.credentials`, see [Git security](git.md)).
- The desktop shortcut is a `.lnk` on your Desktop, wherever that folder is (also when it is redirected to OneDrive).

## macOS

Tested on: macOS 26.7 on Apple silicon (M1), colima 0.10.3 (Docker Engine 29.5.2 in its virtual machine) with the Docker CLI 29.8.1, VS Code 1.139.1 with Dev Containers 0.469.0, Python 3.13.15, all from Homebrew.

- Install colima and the Docker CLI with Homebrew, then start the virtual machine:

  ```bash
  brew install colima docker
  colima start --vm-type vz --mount-type virtiofs
  ```

  Run `colima start` again after a restart. colima becomes the Docker CLI's current context (`docker context ls` marks `colima` with `*`), and Cactus opens VS Code on that same context. Docker Desktop works too, where your organization is licensed for it.
- Keep projects under your home directory, which colima and Docker Desktop share with the containers by default.
- With colima, a file shared from your Mac appears in the container as owned by whoever looks at it, and the container user can read and write it whatever its mode (read-only mounts stay read-only). Nothing to set up.
- The desktop shortcut is a `Cactus UI` app in `~/Applications` (Launchpad, Spotlight, the Dock) with an alias on the Desktop; it opens your default browser signed in.
- Claude Code installed on the Mac itself keeps its login in the macOS Keychain, not in `~/.claude`, so Cactus does not pick it up: sign in once in a session, and every later session is signed in.

## Linux

Tested on: Ubuntu 24.04 LTS, Docker Engine 29.8.1, VS Code 1.139.1, Dev Containers 0.469.0, Python 3.12.

- Install Docker Engine (`sudo apt-get install docker.io` on Ubuntu, or Docker's own packages) and VS Code on the same machine.
- Add your user to the `docker` group (`sudo usermod -aG docker $USER`), then sign out and in again: Cactus and VS Code call `docker` without `sudo`.
- The desktop shortcut is an application entry, with a copy on the desktop when it has a folder (on GNOME it is marked as trusted, so it opens on a double-click).

## On every platform

- The session's VS Code window closes by itself when the session stops (an extension baked into the tools image closes it just before the container goes away); a window with unsaved files asks first.
- The Web UI and the VS Code extension need no password: they sign in with the token in `~/.cactus/api-token` ([Web UI and VS Code](ui.md)). `cactus-ui --url` prints a sign-in address for a browser the launcher cannot open, and `cactus-ui --stop` stops the sessions the server runs before it exits.
