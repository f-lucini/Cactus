# The container, agents and editors

What the container is kept from, and how agents and editors fit in. User guide: [Container tools](../container.md), [Network access](../egress.md), [Git security](../git.md) and [Agents and editors](../agents-and-editors.md). Part of [Architecture and design](overview.md).

## The container

- **Configured by the host.** Cactus writes `.devcontainer/devcontainer.json` at every start, and the container sees it read-only, so it cannot change its own mounts or capabilities. A `.devcontainer` that is a symbolic link is refused.
- **Built once.** The tools image is built on your machine and fingerprinted with its source files, so an update rebuilds it and a session downloads nothing.
- **Refused workspaces.** Your home, any directory above it, and anything inside a private directory such as `~/.aws`, `~/.ssh` or `~/.cactus`. The Cactus checkout is allowed, with a risk: [Contributing with Cactus](../contributing.md).

### Hardening

- All capabilities are dropped except the few the start needs. No new privileges, no `sudo`.
- The editor's gpg-agent and X11 forwarding are covered by empty read-only files.
- Each session has its own network, so sessions cannot reach each other.
- `.git/hooks` and `.git/config` are read-only. At stop, Cactus lists hooks, risky settings and repositories the session added, before your machine's git runs them.

### Git

The Dev Containers extension copies your `~/.gitconfig`, forwards your git credentials and answers git prompts with your editor account. In a session, git reads only the session's read-only config, and a small credential helper serves only the tokens and repositories you listed. With no token for a remote, a push fails and says so, instead of using your account.

### The network allowlist

With `egress: allowlist`, the container sits on an internal network with no route out. The only other container there is the session's proxy, which can reach outside.

- **No route but the proxy**, so the limit does not rely on the agent using `HTTPS_PROXY`.
- **Why a proxy container.** Firewall rules in the container need privileges it lacks, and host firewalls differ on each platform. A proxy container is plain Docker everywhere, with no listener on the host.
- **Minimal.** Standard-library Python, read-only, unprivileged. It resolves each name itself and connects to the address it checked, refusing built-in names that resolve to private addresses or the metadata service.
- **It follows the session**: only the hosts of its agents and editor. No proxy, no session.
- **AWS names anyone can own are denied** (EC2, load balancer, API Gateway and AppSync endpoints), since data could leave through them. Only you lift one, with `egress.undeny`: Cactus warns, you decide. Elsewhere `egress.deny` wins over allow.

A container shares the kernel, or the engine's virtual machine: containment, not a virtual machine of its own.

## Agents

Each agent and editor is one short description in the code, and the AWS side does not depend on them.

| | Claude Code | Codex |
|---|---|---|
| Session rules | Managed instructions file | Administrator requirements (developer instructions) |
| Journal hooks | Managed settings | Administrator requirements |
| Bedrock | Environment in managed settings | Built-in Bedrock provider, pinned in the requirements |
| Own sandbox | Not used | Full access: the container is the sandbox |

Both are the vendor's organization-level layer, mounted read-only, which user and project settings cannot override. **Why the container is Codex's sandbox:** Codex's Linux sandboxes need user namespaces or Landlock, which a container without capabilities lacks.

**Two agents** keep separate homes, logins and transcripts. Their managed files have different names, so one read-only directory serves both, and the journal keeps each agent's records apart.

**The editor's own AI** (Cursor, Kiro) gets the rules and the same `cactus-record` hooks through the editor's global layer: Kiro's global steering and hooks, Cursor's administrator hooks. This is weaker than managed settings: an editor may let its user switch a hook off, and Kiro runs hooks only in a trusted workspace. With no transcript, the hook records are that AI's chat for the analyses.

### Signing in once

Logins live in `~/.cactus/<agent>-auth` and are **copied, not mounted**. Each workspace's copy is kept equal to the shared one while the session runs, so a token refreshed in one container reaches the others. The copy that expires last wins, and a logged-out file never replaces a login. A login already on your machine counts (for WSL and the macOS Keychain, see [Platforms](platforms.md#the-same-session-everywhere)). With `auth: bedrock`, the host turns the agent's profile into temporary credentials: its configuration and keys stay on your machine, and Cactus does not narrow it.

## Editors

| | VS Code | Cursor | Kiro |
|---|---|---|---|
| Attaches with | Dev Containers | Cursor's Dev Containers | Open Remote - SSH over `docker exec` |
| Starts the container | The editor | The editor | Cactus, with the Dev Containers CLI |
| Extensions from | Microsoft's marketplace | Cursor's | Open VSX |

**Kiro.** Kiro has no Dev Containers support, so Cactus starts the container from the same configuration, installs Kiro's server and adds one SSH host per workspace, whose connection is `sshd` over `docker exec`: no daemon, no port. Kiro's AI runs in the container and reads its login from `~/.aws/sso/cache`, the one writable place under the read-only `~/.aws`, which holds only Kiro's token, never your AWS CLI's. DevPod was not used: no stable release since March 2025, and it forwards git credentials and the SSH agent by default.

**Closing the window at stop.** An extension in the image, *Cactus session window*, closes the editor's window when the host signals it through a read-only directory, asking first about unsaved files. It needs the editor's extension host running in the container. For WSL, and an editor that reopens the window later, see [Platforms](platforms.md#an-editor-reopening-a-finished-session).
