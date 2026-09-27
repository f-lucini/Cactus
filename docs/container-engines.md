# Container engines

Cactus runs every session in containers, through the `docker` command. Any engine that the `docker` CLI can reach works; VS Code's Dev Containers extension uses the same command. This page helps you pick one per platform and check it.

**Topics**

- [Engines per platform](#engines-per-platform)
- [Checking the engine](#checking-the-engine)
- [Licences](#licences)
- [Known differences](#known-differences)

## Engines per platform

| Platform | Recommended | Alternative |
|---|---|---|
| Windows, from a WSL shell | Docker Engine inside WSL (`sudo apt-get install docker.io`) | Docker Desktop |
| Windows, natively from PowerShell | Podman (`podman machine init --rootful`, `podman machine start`) with the Docker CLI (the static `docker.exe`) on `PATH` | Docker Desktop |
| macOS | colima with the Docker CLI (`brew install colima docker`, `colima start --vm-type vz --mount-type virtiofs`) | Docker Desktop |
| Linux | Docker Engine (`sudo apt-get install docker.io`, or Docker's own packages) | Docker Desktop |

The recommended engines need no subscription, and they are the ones the tested setups use; the steps for each platform and the versions tested are in [Platforms](platforms.md). With Podman, install the Docker CLI too: Cactus and VS Code call `docker`, not `podman`.

## Checking the engine

From the shell you run Cactus in:

```bash
docker version                 # both a Client and a Server section
docker run --rm hello-world    # pulls and runs a container
```

If `docker version` shows only the client, the engine is not running or the CLI talks to another one: start it (`colima start`, `podman machine start`, Docker Desktop, or `sudo systemctl start docker`), and check `docker context ls` when several engines are installed. On Linux and WSL, a `permission denied` on the Docker socket means your user is not in the `docker` group yet.

## Licences

- **Docker Engine** and the **Docker CLI** are open source (Apache-2.0).
- **colima** is open source (MIT).
- **Podman** is open source (Apache-2.0).
- **Docker Desktop** needs a paid subscription for use in larger organizations. Check [Docker's licence terms](https://www.docker.com/pricing/) before using it at work.

## Known differences

- **Capabilities are reported differently.** Docker and Podman describe a container's dropped capabilities in different terms (Docker reports `ALL` dropped, Podman lists what it removed from its default set). The set the kernel enforces in the container is the same on both, and it is what the end-to-end tests check.
- **File modes on Windows.** On native Windows, files mounted into the container appear with mode `0777`. Read-only mounts stay read-only, so the container still cannot change the credentials, the session files or `.git/config` and `.git/hooks`. A tool that insists on strict permissions refuses such files: SSH does so with private keys, so use HTTPS tokens (`git.credentials`) rather than `git.ssh_key` there ([Git security](git.md)).
- **File ownership on macOS with colima.** Files shared from your Mac appear in the container as owned by the user looking at them, and any user in the container can read and write them (read-only mounts stay read-only). Cactus needs no user-id mapping there, unlike on Linux, where Dev Containers gives the container user your user id.
- **Reaching the host.** Containers on Docker Desktop and colima can reach your machine's `127.0.0.1` (on colima as `host.lima.internal` or `host.docker.internal`), where the Web UI's API listens; its token keeps them out ([Web UI and API](design/web-ui.md#who-may-call-it)). On Windows with Podman, a container cannot reach the API at all.
