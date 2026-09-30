# Container engines

Cactus, like VS Code, uses the `docker` command, so any engine it reaches works.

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

Podman and colima run containers in a small Linux virtual machine. With Podman, install the Docker CLI too. Install steps and tested versions: [Platforms](platforms.md).

## Checking the engine

From the shell you run Cactus in:

```bash
docker version                 # both a Client and a Server section
docker run --rm hello-world    # pulls and runs a container
```

If `docker version` shows only the client:

- Start the engine: `colima start`, `podman machine start`, Docker Desktop, or `sudo systemctl start docker`.
- With several engines, check `docker context ls`.

`permission denied` on the Docker socket (Linux, WSL): your user is not in the `docker` group yet.

## Licences

Docker Engine, the Docker CLI and Podman are Apache-2.0, colima is MIT. **Docker Desktop** needs a paid subscription in larger organizations ([Docker's licence terms](https://www.docker.com/pricing/)).

## Known differences

- **Capabilities**: Docker shows `ALL` dropped, Podman lists what it removed. The enforced set is the same.
- **File modes on native Windows**: mounted files show mode `0777`. Read-only mounts stay read-only, so the container still cannot change the credentials, session files, `.git/config` or `.git/hooks`. But SSH refuses such a private key: use `git.credentials`, not `git.ssh_key` ([Git security](git.md)).
- **File ownership on macOS with colima**: any container user can write shared files, except read-only mounts. Nothing to set up.
- **Reaching the host**: on Docker Desktop and colima (as `host.lima.internal` or `host.docker.internal`), containers can reach your machine's `127.0.0.1`, where the Web UI's API listens. Its token keeps them out ([The Web UI server](design/platforms.md#the-web-ui-server)). With Podman on Windows, containers cannot reach the API.
