# The container, agents and editors

What the agent's container is kept from, and how agents and editors fit in, beyond [Container tools](../container.md), [Network access](../egress.md), [Git security](../git.md) and [Agents and editors](../agents-and-editors.md). Part of [Architecture and design](overview.md).

## The container

- **Configured by the host.** Cactus writes `.devcontainer/devcontainer.json` at every start and the container sees that directory read-only, so it cannot change its own mounts or capabilities for the next start. A `.devcontainer` that is a symbolic link is refused.
- **Built once.** The tools image is built on your machine, named after what is in it and fingerprinted with the files it was built from, so an update rebuilds it and a session downloads nothing.
- **Refused workspaces.** Your home, a directory containing `~/.aws`, `~/.ssh` or `~/.cactus`, and the Cactus checkout itself (the container could change the code your machine runs next).

### Hardening

- Every capability is dropped except the few the start needs; no new privileges, no `sudo`.
- The editor's gpg-agent and X11 forwarding are covered by empty read-only files.
- Each session has its own network: sessions cannot reach each other.
- `.git/hooks` and `.git/config` are read-only in the container, and at stop Cactus lists hooks, risky settings and new repositories the session added, before git on your machine runs them.

### Git

The Dev Containers extension copies your `~/.gitconfig`, forwards your git credentials and answers git prompts with your editor account. In a session git reads only the session's read-only config (system config off), and a small credential helper serves only the tokens and repositories you listed. With no token for a remote, git has nothing to fall back on: the push fails and says so, instead of using your account.

### The network allowlist

With `egress: allowlist` the container sits on an internal network with no route out; the only other container there is the session's proxy, also attached to an outbound network.

- **No route but the proxy**, so the limit does not rely on the agent honouring `HTTPS_PROXY`.
- **Why a proxy container.** Firewall rules in the container need privileges it lacks, and host firewalls differ between Linux, WSL, Windows and macOS; a proxy container is plain Docker everywhere and adds no host listener.
- **Minimal.** Standard-library Python, read-only, unprivileged. It resolves the name itself and connects to the address it checked; built-in names resolving to private addresses or the metadata service are refused.
- **It follows the session**: the hosts of its agents and editor only. It fails closed: no proxy, no session.

A container shares the kernel (or the engine's VM): containment, not a virtual machine.

## Agents

Each agent and each editor is one short description in the code (extension, home, managed-configuration path, transcripts, login file, CLI, hosts); nothing on the AWS side depends on them.

| | Claude Code | Codex |
|---|---|---|
| Session rules | Managed instructions file | Administrator requirements (developer instructions) |
| Journal hooks | Managed settings | Administrator requirements |
| Bedrock | Environment in managed settings | Built-in Bedrock provider, pinned in the requirements |
| Own sandbox | Not used | Full access; the container is the sandbox |

Both are the vendor's organization-level layer, which user and project settings cannot override, mounted read-only. **Why the container is Codex's sandbox:** its Linux sandboxes need user namespaces or Landlock, which a container without capabilities does not allow.

**Two agents** keep separate homes, logins and transcripts; their managed files have different names, so one read-only directory serves both; the journal keeps each agent's transcripts apart and tags each hook record.

**The editor's own AI** (Cursor, Kiro) gets the rules and the same `cactus-record` hooks through the editor's own global layer in the container (Kiro's global steering and hooks, Cursor's administrator hooks). It is weaker than an agent's managed settings: an editor may let its user switch a hook off, and Kiro runs hooks only in a trusted workspace. With no transcript to copy, the hook records are that AI's chat for the analyses.

### Signing in once

Logins live in `~/.cactus/<agent>-auth` and are **copied, not mounted**: each workspace gets its own copy, kept equal to the shared one while the session runs, so a token refreshed in one container reaches the others; the copy that expires last wins, and a logged-out file never replaces a login. A login already on your machine (and on WSL the Windows one) counts; the macOS Keychain is not read. With `auth: bedrock`, the agent's profile is resolved on the host to temporary credentials; its configuration and keys stay on your machine, and Cactus does not narrow it.

## Editors

| | VS Code | Cursor | Kiro |
|---|---|---|---|
| Attaches with | Dev Containers | Cursor's Dev Containers | Open Remote - SSH over `docker exec` |
| Starts the container | The editor | The editor | Cactus, with the Dev Containers CLI |
| Extensions from | Microsoft's marketplace | Cursor's | Open VSX |

**Kiro.** Kiro has no Dev Containers support, so Cactus starts the container from the same configuration, installs Kiro's server, and adds one SSH host per workspace whose connection is `sshd` on the standard streams of `docker exec`: no daemon, no port. A wrapper gives `sshd` the container's environment. Kiro's AI runs in the container and reads its login from `~/.aws/sso/cache` there: the one writable place under the read-only `~/.aws`, holding only Kiro's token (never your AWS CLI's). DevPod was not used: no stable release since March 2025, and it forwards git credentials and the SSH agent by default.

**Closing the window at stop.** An extension in the image, *Cactus session window*, closes the editor's window when the host signals it through a read-only directory (asking first about unsaved files). It needs the editor's extension host running in the container; on WSL Cactus also closes the window from Windows. An editor that quits with the window open reopens it later: [Platforms](platforms.md#an-editor-reopening-a-finished-session).
