# The container and the platforms

What the container is kept from, how agents and editors fit in, and how a session stays the same on every platform.

Part of [Architecture and design](overview.md); the user guide is in [Container tools](../container.md), [Network access](../egress.md), [Git security](../git.md), [Agents and editors](../agents-and-editors.md) and [Platforms](../platforms.md).

## The container

- **Configured by the host.** Cactus writes `.devcontainer/devcontainer.json` at every start, and the container sees it read-only, so it cannot change its own mounts or capabilities. A `.devcontainer` that is a symbolic link is refused.
- **Built once.** The tools image is built on your machine and fingerprinted with its source files, so an update rebuilds it and a session downloads nothing.
- **Hardened.** All capabilities are dropped except the few the start needs; no new privileges, no `sudo`. The editor's gpg-agent and X11 forwarding are covered by empty read-only files. Each session has its own network, so sessions cannot reach each other; when Docker cannot create it, the session falls back to the default bridge (never with the allowlist) and says so.
- **Refused workspaces.** Your home, any directory above it, anything inside a private directory such as `~/.aws`, `~/.ssh` or `~/.cactus`, and a workspace inside, or around, a running session's.

A container shares the kernel, or the engine's virtual machine: containment, not a virtual machine of its own.

### Git

The Dev Containers extension would copy your `~/.gitconfig`, forward your git credentials and answer git prompts with your editor account. In a session, git reads only the session's read-only config, and a small credential helper serves only the tokens and repositories you listed: with no token for a remote, a push fails instead of using your account. `.git/hooks` and `.git/config` are read-only, and at stop Cactus lists hooks, risky settings and repositories the session added, before your machine's git runs them. The rest of `.git` stays writable, because git in the container writes there; two files in it can still steer your machine's git, `commondir` (where the config and hooks are) and `config.worktree`, and making them read-only would mean creating them in your repository, which breaks git or `git sparse-checkout`. So they are reviewed at stop instead, in the repository and its linked worktrees (and at every check of live monitoring, which alerts at once), and until then your machine's git should stay out of the workspace.

**Clone mode** removes that exposure: the container gets a copy of the repository, never the workspace. The copy is made without hardlinks, which would share object files with your repository that the container could rewrite in place. Your machine never runs git inside the copy, whose config, hooks and attributes the container controls: your repository fetches from it over git's ordinary transport, which is designed for untrusted repositories, into a ref of its own, and the diff is computed there before any branch of yours moves.

### Sessions side by side

Two sessions never share credentials, a container, a network or an agent home, and only the host answers each one's requests. What can pass between them is a file one writes and the other runs. The choices, by path:

- **Nested workspaces are refused.** The outer container can write the inner workspace's `.git/hooks`, `.git/config` and `.devcontainer`, which only the inner container sees read-only: a hook planted there runs with the inner session's AWS access, or on your machine when clone mode's git runs there. A warning would come too late, and two clones cost little, so the start refuses, whichever session comes second. Workspaces are compared as resolved paths; one session per workspace was already the rule.
- **The workspace's files that run outside the container are reviewed, not blocked.** Besides git's, those of the agents, editors and commit tools a folder opened on your machine runs or obeys (`.claude/`, `.mcp.json`, `.vscode/`, `.cursor/`, `.kiro/`, a nested `.devcontainer`...). Making them read-only would break ordinary work (a task often needs a `.vscode/launch.json`), so they are hashed at start and listed at stop when they changed, with live monitoring alerting as they change.
- **A shared repository is a warning and a list.** A token serves the repositories you name, and two sessions with tokens for the same ones can hand code to each other through the server. Pushing is ordinary work, so the start only warns when another running session's `remotes` overlap this one's, and the review at stop lists the remote-tracking branches that moved. The boundary stays the token's scope and branch protection; clone mode removes the path.
- **The agent's home is monitored.** It is kept per workspace, so a project keeps its history; the hooks, MCP servers, permissions and instructions in it run in every later session there, whatever its access. They may be yours, so nothing is removed: the start names the ones it finds, the review at stop and live monitoring the ones the session changed. Only the keys that run commands or grant permissions are compared, and the skills the agent installs or syncs itself are left out, so ordinary use stays quiet.
- **AWS resources are monitored.** A session that writes function code, an image, an SSM document or parameter, a build project or a pipeline gets something run with the access of whoever runs it. The session policy decides whether it may write there; the reports and live monitoring mark those writes, deterministically, whatever the model says.
- **The agent's sign-in stays shared** ([Signing in once](#signing-in-once)): a session could replace it with another account's, which the next session's chats would then use. It is scoped to the model provider, not to AWS, and signing in once per workspace would cost more than it protects.
- **The network falls back, loudly.** Without its own network a session runs on Docker's default bridge, where containers reach each other; the start says so in the terminal and as a notification, since it may run in the Web UI's server, where nobody reads the terminal.

Known limits: the review cannot tell a push from a fetch, and misses a push that moves no remote-tracking branch; two sessions sharing a token are found by their `remotes` globs, not by the token; what reaches another session through AWS is seen in the writing session's events only.

### The network allowlist

With `egress: allowlist`, the container sits on an internal network with no route out; the only other container there is the session's proxy.

- **No route but the proxy**, so the limit does not rely on the agent using `HTTPS_PROXY`.
- **Why a proxy container.** Firewall rules in the container need privileges it lacks, and host firewalls differ on each platform. A proxy container is plain Docker everywhere, with no listener on the host.
- **Minimal.** Standard-library Python, read-only, unprivileged. It resolves each name itself and connects to the address it checked, refusing built-in names that resolve to private addresses or the metadata service.
- **AWS names anyone can own are denied** (EC2, load balancer, API Gateway and AppSync endpoints), since data could leave through them. Only you lift one, with `egress.undeny`.
- **Hosts approved mid-session** reach the proxy through its allowlist file, which the host rewrites and the proxy reads again when it changes, from a directory mounted read-only. The request travels on the `cactus-perm` channel, so there is no new listener or command, and the agent cannot write the file the proxy reads.
- **No DNS out.** A lookup can carry data in the name it asks for. The container gets a DNS server that leads nowhere (a documentation-only address, never a loopback one), so only names on its own network resolve: Docker's resolver sends any other name to that server, from the container's network, which has no route out. Without it, engines older than 26.0.0 forwarded such lookups through the host (CVE-2024-29018). Only the proxy resolves, and only names it lets through.
- **Behind a company proxy** (`egress.upstream`), the proxy checks the allowlist as before, then asks that proxy for a tunnel, by name. Such networks often resolve no outside name, so the address check is the company proxy's. Its own rules apply on top. No credentials in the setting: the allowlist file outlives the session for its report, and a password there would too; a local helper (Px, Cntlm) signs in instead, which also covers NTLM and Kerberos without code here.

## Agents

Each agent and editor is one short description in the code, and the AWS side does not depend on them.

| | Claude Code | Codex |
|---|---|---|
| Session rules | Managed instructions file | Administrator requirements (developer instructions) |
| Journal hooks | Managed settings | Administrator requirements |
| Bedrock | Environment in managed settings | Built-in Bedrock provider, pinned in the requirements |
| Own sandbox | Not used | Full access: the container is the sandbox |

Both are the vendor's organization-level layer, mounted read-only, which user and project settings cannot override. **Why the container is Codex's sandbox:** Codex's Linux sandboxes need user namespaces or Landlock, which a container without capabilities lacks. **Two agents** keep separate homes, logins and transcripts; their managed files have different names, so one read-only directory serves both.

**The editor's own AI** (Cursor, Kiro) gets the rules and the same `cactus-record` hooks through the editor's global layer: Kiro's global steering and hooks, Cursor's administrator hooks. This is weaker than managed settings: an editor may let its user switch a hook off, and Kiro runs hooks only in a trusted workspace.

### Signing in once

Logins live in `~/.cactus/<agent>-auth` and are **copied, not mounted**. Each workspace's copy is kept equal to the shared one while the session runs, so a token refreshed in one container reaches the others; the copy that expires last wins, and a logged-out file never replaces a login. Expiry says nothing about the account: when the API refuses the shared Claude login, the analysis tries up to three other logins valid for at least a quarter of an hour (a CLI refreshes one closer to its expiry, and a refreshed token in a copy that is then discarded would be lost), and the first that works replaces the shared one. With `auth: bedrock`, the host turns the agent's profile into temporary credentials: its configuration and keys stay on your machine.

## Editors

| | VS Code | Cursor | Kiro |
|---|---|---|---|
| Attaches with | Dev Containers | Cursor's Dev Containers | Open Remote - SSH over `docker exec` |
| Starts the container | The editor | The editor | Cactus, with the Dev Containers CLI |
| Extensions from | Microsoft's marketplace | Cursor's | Open VSX |

**Kiro** has no Dev Containers support, so Cactus starts the container from the same configuration, installs Kiro's server and adds one SSH host per workspace, whose connection is `sshd` over `docker exec`: no daemon, no port. Kiro's AI reads its login from `~/.aws/sso/cache`, the one writable place under the read-only `~/.aws`, which holds only Kiro's token. DevPod was not used: no stable release since March 2025, and it forwards git credentials and the SSH agent by default.

**Closing the window at stop.** An extension in the image, *Cactus session window*, closes the editor's window when the host signals it through a read-only directory, asking first about unsaved files. Cactus does not set `window.restoreWindows` for you: it applies to all your work, and Cactus changes nothing on your machine beyond what a session needs (except a separate SSH config file and one `Include` line for Kiro).

## The same session everywhere

Policies, container, mounts, journal and requests are the same on WSL, Linux and macOS. Platform specifics live in one module, and every platform runs both test suites. Three choices make this possible:

- **Only the `docker` CLI**, so any engine it reaches works: Docker Engine, colima, Podman, Docker Desktop.
- **Files between host and container**: no port, socket or firewall, which differ most between engines.
- **Paths written by the host**, absolute, not variables each editor expands its own way.

| What differs | What Cactus does |
|---|---|
| File ownership: mapped on Linux and WSL, anyone's on colima | Read-only mounts stay read-only |
| Docker contexts (colima, Docker Desktop) | The editor opens on the context the Docker CLI uses |
| Containers reaching the host's loopback (Docker Desktop, colima) | The Web UI's API requires [its token](overview.md#the-web-ui-and-its-tokens) |
| Logins on the Windows side of WSL, the macOS Keychain | Windows `~/.claude` and `~/.codex` are read from WSL, the Keychain is not |
| The editor's window on another OS (WSL) | Also closed from Windows, by its title |

**Windows only through WSL.** Cactus once ran in Windows' own Python, with Podman on WSL 2, and passed the same tests. It still needed WSL 2 for Podman's machine, and that machine and the NTFS bind mounts kept failing: the AWS CLI hanging in containers, the analysis sandbox refused, Codex's home on NTFS, mounted files open to everyone (so no SSH `StrictModes` and no `git.ssh_key`), no resource limits, containers unable to reach the Web UI's server, and processes stopped only by a hard kill. Running everything inside WSL removes all of it, with the editor still on Windows.

**The recommended engines are licence-free** (Docker Engine, colima); Docker Desktop works where your organization has the licence.
