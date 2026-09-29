# Container engines

Cactus runs every session through the `docker` command, as VS Code's Dev Containers extension does, so any engine the `docker` CLI reaches works.

**Topics**

- [Engines per platform](#engines-per-platform)
- [Checking the engine](#checking-the-engine)
- [Licences](#licences)
- [Known differences](#known-differences)

## Engines per platform

| Platform | Recommended (tested, no subscription) | Alternative |
|---|---|---|
| Windows, from a WSL shell | Docker Engine inside WSL | Docker Desktop |
| Windows, natively from PowerShell | Podman with the Docker CLI (`docker.exe`) on `PATH` | Docker Desktop |
| macOS | colima with the Docker CLI | Docker Desktop |
| Linux | Docker Engine | Docker Desktop |

Install steps and tested versions: [Platforms](platforms.md). With Podman, install the Docker CLI too: Cactus and VS Code call `docker`, not `podman`.

## Checking the engine

From the shell you run Cactus in:

```bash
docker version                 # both a Client and a Server section
docker run --rm hello-world    # pulls and runs a container
```

If `docker version` shows only the client, the engine is not running or the CLI talks to another one: start it (`colima start`, `podman machine start`, Docker Desktop, or `sudo systemctl start docker`), and check `docker context ls` when several engines are installed. On Linux and WSL, `permission denied` on the Docker socket means your user is not in the `docker` group yet.

## Licences

Docker Engine, the Docker CLI and Podman are Apache-2.0; colima is MIT. **Docker Desktop** needs a paid subscription in larger organizations: check [Docker's licence terms](https://www.docker.com/pricing/) before using it at work.

## Known differences

- **Capabilities are reported differently**: Docker reports `ALL` dropped, Podman lists what it removed from its default set. The set the kernel enforces is the same, and it is what the end-to-end tests check.
- **File modes on native Windows**: mounted files appear with mode `0777`. Read-only mounts stay read-only, so the container still cannot change the credentials, the session files or `.git/config` and `.git/hooks`; but SSH refuses such a private key, so use `git.credentials` rather than `git.ssh_key` ([Git security](git.md)).
- **File ownership on macOS with colima**: shared files appear owned by whoever looks at them and are writable by any container user (read-only mounts stay read-only), so no user-id mapping is needed, unlike on Linux.
- **Reaching the host**: containers on Docker Desktop and colima can reach your machine's `127.0.0.1` (on colima as `host.lima.internal` or `host.docker.internal`), where the Web UI's API listens; its token keeps them out ([The Web UI server](design/platforms.md#the-web-ui-server)). With Podman on Windows, a container cannot reach the API at all.
