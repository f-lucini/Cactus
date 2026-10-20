# The container and the platforms

Part of [Architecture and design](overview.md). User guide: [Container tools](../container.md), [Network access](../egress.md), [Git security](../git.md), [Agents and editors](../agents-and-editors.md), [Platforms](../platforms.md).

## The container

- **Configured by the host.** Cactus writes `.devcontainer/devcontainer.json` at every start, and the container sees it read-only, so it cannot change its own mounts or capabilities. A `.devcontainer` that is a symbolic link is refused.
- **Built once** on your machine, fingerprinted with its sources: an update rebuilds the image; a session downloads nothing.
- **Hardened.** Capabilities dropped but the few the start needs, no new privileges, no `sudo`; an empty read-only file covers the editor's gpg-agent forwarding. `DISPLAY` names the blocked `:0` and `WAYLAND_DISPLAY` leads nowhere, so the editor forwards no display: blocking the socket alone made it pick the next free number.
- **A network per session**, so sessions cannot reach each other. If Docker cannot create it, the session falls back to the default bridge (never with the allowlist) and says so.
- **Refused workspaces.** Your home, any directory above it, anything inside a private directory such as `~/.aws`, `~/.ssh` or `~/.cactus`, and a workspace inside, or around, a running session's.
- **Containment, not a virtual machine.** A container shares the kernel, or the engine's virtual machine.

### Git

VS Code's Dev Containers extension would copy your `~/.gitconfig`, forward your git credentials and answer git prompts with your editor account; any editor's remote server answers them with the editor's GitHub sign-in. In a session:

- **Git reads only the session's read-only config.** A small credential helper serves only the tokens and repositories you listed. With no token for a remote, a push fails instead of using your account.
- **`.git/hooks` and `.git/config` are read-only.** At stop, Cactus lists hooks, risky settings and repositories the session added, before your machine's git runs them. The rest of `.git` stays writable, because git in the container writes there.
- **`.git` is bound onto itself**, read-write, so it cannot be renamed or removed and replaced by one with its own config and hooks: a mount point cannot move. The read-only binds stay on top, since the engine mounts parents first.
- **The review assumes a hostile workspace.** `.git` is recorded by device and inode, so a replaced one shows (one made during the session is a new repository). Config is read with git's own line rules; a file it cannot parse is reported by digest. Settings that run commands or redirect traffic include `submodule.*.update`, `remote.*.uploadpack`, `receivepack` and `proxy`, `http.*.proxy`, `interactive`, `tar`, `trailer`, `browser`, `man`, `guitool` and `instaweb`. Repositories inside `node_modules`, `vendor` and virtual environments count, one level down (two under npm scopes and `src`). Files are read capped, never through a link or FIFO. A failed review warns and never stops the clean-up.
- **`commondir` and `config.worktree` are reviewed, not locked.** They can steer your machine's git (`commondir` says where the config and hooks are). Making them read-only would mean creating them in your repository, which breaks git or `git sparse-checkout`. So they are reviewed at stop, in the repository and its linked worktrees, and live monitoring alerts on them at once. Until then, keep your machine's git out of the workspace.

**Clone mode** removes that exposure: the container gets a copy of the repository, never the workspace. The copy is made without hardlinks, which would share object files the container could rewrite in place. Your machine never runs git inside the copy, whose config, hooks and attributes the container controls. Your repository fetches from it over git's ordinary transport, designed for untrusted repositories, into a ref of its own, and the diff is computed there before any branch of yours moves.

**What Dev Containers forwards, a known limit of that way.** VS Code's Dev Containers forwards the SSH agent of the editor's process and answers git and Docker credential requests from inside the container with the host's helpers; no setting turns that off (its settings only leave the helpers out of the container's config, and the socket still answers). Cursor's forwards the agent, with a setting of its own. Git in the container never asks them, but another program can. That is why editors attach over SSH by default ([Editors](#editors)).

### Sessions side by side

Two sessions never share credentials, a container, a network or an agent home; only the host answers their requests. What can pass between them is a file one writes and the other runs:

- **Nested workspaces are refused.** The inner workspace's `.git/hooks`, `.git/config` and `.devcontainer` are read-only only in the inner container: the outer container can write them. A hook planted there runs with the inner session's AWS access, or on your machine when clone mode's git runs. A warning would come too late and two clones cost little, so the second start is refused. Workspaces are compared as resolved paths.
- **Workspace files that run outside the container are reviewed, not blocked.** These are the files that agents, editors and commit tools on your machine run or obey (`.claude/`, `.mcp.json`, `.vscode/`, `.cursor/`, `.kiro/`, a nested `.devcontainer`...). Read-only would break ordinary work (a task often needs a `.vscode/launch.json`). So they are hashed at start and listed at stop when changed; live monitoring alerts as they change.
- **A shared repository is a warning and a list.** Two sessions with tokens for the same repositories can hand code to each other through the server. Pushing is ordinary work, so the start only warns when another running session's `remotes` overlap, and the review at stop lists the remote-tracking branches that moved. The boundary stays the token's scope and branch protection; clone mode removes the path.
- **The agent's home is monitored.** It is kept per workspace, so a project keeps its history. So its hooks, MCP servers, permissions and instructions also run in every later session there. They may be yours, so nothing is removed. The start names those it finds; the stop review and live monitoring name those the session changed. Only keys that run commands or grant permissions are compared, skills the agent installs or syncs excluded, so ordinary use stays quiet.
- **AWS resources are monitored.** Function code, an image, an SSM document or parameter, a build project or a pipeline the session writes runs later with someone else's access. The session policy decides whether it may write there; reports and live monitoring mark those writes deterministically.
- **The agent's sign-in stays shared** ([Signing in once](#signing-in-once)). A session could replace it with another account's, which the next session's chats would use. It is scoped to the model provider, not AWS, and one sign-in per workspace would cost more than it protects.
- **The network falls back, loudly.** Containers on Docker's default bridge reach each other. When a session falls back to it, the start says so in the terminal and as a notification, since the Web UI's server has no reader for the terminal.

Known limits:

- The review cannot tell a push from a fetch, and misses one that moves no remote-tracking branch.
- Shared tokens are found by their `remotes` globs, not by the token itself.
- What passes through AWS shows only in the writing session's events.

### The network allowlist

With `egress: allowlist`, the container sits on an internal network with no route out. The only other container there is the session's proxy.

- **No route but the proxy**, so the limit does not rely on the agent using `HTTPS_PROXY`.
- **Why a proxy container.** In-container firewall rules need privileges it lacks; host firewalls differ per platform. A proxy container is plain Docker everywhere, with no host listener.
- **Minimal.** Standard-library Python, read-only, unprivileged. It resolves each name itself and connects to the address it checked, refusing built-in names that resolve to private addresses or the metadata service.
- **AWS names anyone can own are denied** (EC2, load balancer, API Gateway and AppSync endpoints, OpenSearch domains), since data could leave through them. Only you lift one, with `egress.undeny`.
- **Hosts approved mid-session.** The host rewrites the proxy's allowlist file, in a directory mounted read-only, and the proxy rereads it when it changes. The request travels on the `cactus-perm` channel: no new listener or command, and the agent cannot write the file.
- **No DNS out**, since a lookup can carry data in its name. The container's DNS server is a documentation-only address (never loopback) that leads nowhere, so Docker's resolver answers only names on the container's network. Without it, engines older than 26.0.0 forwarded such lookups through the host (CVE-2024-29018). Only the proxy resolves, and only names it lets through.
- **Behind a company proxy** (`egress.upstream`), the proxy checks the allowlist, then asks that proxy for a tunnel, by name. Such networks often resolve no outside name, so the address check is the company proxy's. Its own rules apply on top. The setting holds no credentials: the allowlist file outlives the session for its report, and a password would too. A local helper (Px, Cntlm) signs in instead, which also covers NTLM and Kerberos.

## Agents

Each agent and editor is one short description in the code, and the AWS side does not depend on them.

| | Claude Code | Codex |
|---|---|---|
| Session rules | Managed instructions file | Administrator requirements (developer instructions) |
| Journal hooks | Managed settings | Administrator requirements |
| Bedrock | Environment in managed settings | Built-in Bedrock provider, pinned in the requirements |
| Own sandbox | Not used | Full access: the container is the sandbox |

- **The vendor's organization-level layer**, mounted read-only, which user and project settings cannot override.
- **The container is Codex's sandbox** because Codex's Linux sandboxes need user namespaces or Landlock, which a container without capabilities lacks.
- **Two agents** keep separate homes, logins and transcripts; their managed files differ in name, so one read-only directory serves both.
- **The editor's own AI** (Cursor, Kiro) gets the rules and the same `cactus-record` hooks through the editor's global layer: Kiro's global steering and hooks, Cursor's administrator hooks. This is weaker: an editor may let its user switch a hook off, and Kiro runs hooks only in a trusted workspace.

### Signing in once

Logins live in `~/.cactus/<agent>-auth` and are **copied, not mounted**. Each workspace's copy is kept equal to the shared one while a session runs, so a token refreshed in one container reaches the others. The copy that expires last wins, and a logged-out file never replaces a login.

Expiry says nothing about the account: when the API refuses the shared Claude login, the analysis tries up to three others valid for 15 minutes or more (a CLI refreshes closer to expiry, and a refresh in a discarded copy would be lost). The first that works replaces it. With `auth: bedrock`, the host turns the agent's profile into temporary credentials; its configuration and keys stay on your machine.

## Editors

| | VS Code | Cursor | Kiro |
|---|---|---|---|
| Attaches with (default) | Remote - SSH over `docker exec` | Cursor's Remote - SSH over `docker exec` | Open Remote - SSH over `docker exec` |
| Or, with `attach: dev-container` | Dev Containers | Cursor's Dev Containers | (none: Kiro has no Dev Containers support) |
| Starts the container | Cactus, with the Dev Containers CLI (Dev Containers: the editor) | The same | Cactus |
| Extensions from | Microsoft's marketplace | Cursor's | Open VSX |

**Over SSH, by default.** The Dev Containers extensions build bridges from the container to your machine on their own, through their own channel to the editor, so nothing in the container's configuration can close them: VS Code's forwards the SSH agent and answers git and Docker credential requests with your helpers, Cursor's forwards the agent. An SSH attach has no such channel. Cactus starts the container with the Dev Containers CLI (Microsoft's reference implementation, the same code the extensions run), installs the editor's server and the session's extensions where the editor's SSH extension looks for them, and adds one SSH host per workspace: `sshd -i` over `docker exec`, no daemon, no port, on your machine or in the container. Being able to run `docker exec` is the authentication; Cactus's own key only satisfies `sshd`.

- **Forwarding is refused twice.** Cactus's SSH entry sets `IdentityAgent none`, `ForwardAgent no`, `ForwardX11 no`, and is included first in your SSH config, ahead of a `Host *` that would forward. The container's `sshd`, with a root-owned configuration, refuses the agent, X11, remote forwards and tunnels, and lets the editor forward only to the container's loopback (its own server). The client's side is the one that holds: `sshd` runs as the container's user, like the agent, and a client that did not ask for a forwarding refuses one.
- **The SSH extensions add nothing of their own.** Microsoft's Remote - SSH and Cursor's carry no git or Docker credential bridge: their agent setting only makes an agent that ssh forwarded visible to the editor's server, and Cursor's GPG forwarding (off by default) is an `ssh` remote forward, which `sshd` refuses. Checked in their packages and in a session with an agent holding a key: nothing of the host's reached the container. A new release could change that, so the desktop checks look for a forwarded agent in every SSH session.
- **The editor's settings are left alone.** On Windows, Remote - SSH asks for a new host's platform (each workspace is a host of its own); Cursor's may too. Cactus does not write the answer into your editor's settings, which it never edits: you answer once per workspace, or set one wildcard entry for VS Code.
- **The server is installed before the editor connects**, for the exact version of the editor on your machine, so a session opens with its extensions. Remote - SSH's own CLI and its server are both put where it reuses them, so it downloads nothing at connect.
- **What the editor's channel still reaches.** Every way of attaching runs the editor's server in the container, as the agent's user, and remote development lets that server reach your machine: the remote `code` command opens URLs in your browser, git's askpass asks your editor for a sign-in, and an extension can run the editor's commands, a local terminal among them (a public report showed it). Cactus turns off git's use of the editor's sign-in and forwards no port on its own; the rest needs a different design, such as the agent in a container of its own, apart from the editor's server.

**Dev Containers stays available** (`attach: dev-container`) for VS Code and Cursor, for what it does better: "Reopen in Container", rebuilds from the editor. Before the editor opens, Cactus looks at what its bridges would reach on your machine: the agent's keys (`ssh-add -l`; on WSL, Windows' agent too, which the editor on Windows forwards), the git credentials a helper hands out for the well-known hosts, the workspace's remotes and `git.credentials` (`git credential fill`, never interactive, the secret dropped at once) and the Docker registries in your Docker config. It says so in the terminal and as a notification, with hosts only (a notification can reach the channel), and goes on: the tool warns, the user decides.

**Kiro** has no Dev Containers support. Its AI reads its login from `~/.aws/sso/cache`, the one writable place under the read-only `~/.aws`, holding only Kiro's token. DevPod was not used: no stable release since March 2025, and it forwards git credentials and the SSH agent by default.

**Closing the window at stop.** An extension in the image, *Cactus session window*, closes the editor's window when the host signals it through a read-only directory, asking first about unsaved files. Cactus does not set `window.restoreWindows` (it applies to all your work): beyond what a session needs, it changes only a separate SSH config file and one `Include` line.

## The same session everywhere

Policies, container, mounts, journal and requests are the same on WSL, Linux and macOS; platform specifics live in one module, and every platform runs both test suites. Three choices make this possible:

- **Only the `docker` CLI**, so any engine it reaches works: Docker Engine, colima, Podman, Docker Desktop.
- **Files between host and container**: no port, socket or firewall, which differ most between engines.
- **Absolute paths written by the host**, not variables each editor expands its own way.

| What differs | What Cactus does |
|---|---|
| File ownership: mapped on Linux and WSL, anyone's on colima | Read-only mounts stay read-only |
| Docker contexts (colima, Docker Desktop) | The editor opens on the context the Docker CLI uses |
| Containers reaching the host's loopback (Docker Desktop, colima) | The Web UI's API requires [its token](overview.md#the-web-ui-and-its-tokens) |
| Logins on the Windows side of WSL, the macOS Keychain | Windows `~/.claude` and `~/.codex` are read from WSL, the Keychain is not |
| The editor's window on another OS (WSL) | Also closed from Windows, by its title |

**Windows only through WSL.** Cactus once ran in Windows' own Python, with Podman on WSL 2, passing the same tests. Podman's WSL 2 machine and the NTFS bind mounts kept failing: the AWS CLI hanging in containers, the analysis sandbox refused, Codex's home on NTFS, mounted files open to everyone (so no SSH `StrictModes` and no `git.ssh_key`), no resource limits, containers unable to reach the Web UI's server, processes stopped only by a hard kill. Running everything inside WSL removes all of it, with the editor still on Windows.

**The recommended engines are licence-free** (Docker Engine, colima). Docker Desktop works where your organization has the licence.
