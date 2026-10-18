# The container and the platforms

What the container is kept from, how agents and editors fit in, and how a session stays the same on every platform.

Part of [Architecture and design](overview.md). The user guide covers the same ground in [Container tools](../container.md), [Network access](../egress.md), [Git security](../git.md), [Agents and editors](../agents-and-editors.md) and [Platforms](../platforms.md).

## The container

- **Configured by the host.** Cactus writes `.devcontainer/devcontainer.json` at every start. The container sees it read-only, so it cannot change its own mounts or capabilities. A `.devcontainer` that is a symbolic link is refused.
- **Built once.** The tools image is built on your machine and fingerprinted with its source files. An update rebuilds it, and a session downloads nothing.
- **Hardened.** All capabilities are dropped except the few the start needs. No new privileges, no `sudo`. Empty read-only files cover the editor's gpg-agent and X11 forwarding.
- **A network per session.** Sessions cannot reach each other. When Docker cannot create the network, the session falls back to the default bridge (never with the allowlist) and says so.
- **Refused workspaces.** Your home, any directory above it, anything inside a private directory such as `~/.aws`, `~/.ssh` or `~/.cactus`. Also a workspace inside, or around, a running session's.
- **Containment, not a virtual machine.** A container shares the kernel, or the engine's virtual machine.

### Git

The Dev Containers extension would copy your `~/.gitconfig`, forward your git credentials and answer git prompts with your editor account. A session turns all of that off.

- **The session's config only.** Git reads only the session's read-only config.
- **Only the tokens you listed.** A small credential helper serves only the tokens and repositories you listed. With no token for a remote, a push fails instead of using your account.
- **Hooks and config read-only.** `.git/hooks` and `.git/config` are read-only. At stop, Cactus lists hooks, risky settings and repositories the session added, before your machine's git runs them.
- **The rest of `.git` stays writable.** Git in the container writes there.
- **Two files reviewed, not locked.** `commondir` (where the config and hooks are) and `config.worktree` can still steer your machine's git. Making them read-only would mean creating them in your repository, which breaks git or `git sparse-checkout`. So they are reviewed at stop, in the repository and its linked worktrees. Live monitoring checks them too, and alerts at once. Until the review, keep your machine's git out of the workspace.

**Clone mode** removes that exposure. The container gets a copy of the repository, never the workspace.

- **No hardlinks.** They would share object files with your repository, which the container could rewrite in place.
- **Your machine never runs git inside the copy.** The container controls the copy's config, hooks and attributes.
- **Fetched like any untrusted repository.** Your repository fetches from the copy over git's ordinary transport, which is designed for untrusted repositories. It fetches into a ref of its own, and the diff is computed there before any branch of yours moves.

### Sessions side by side

Two sessions never share credentials, a container, a network or an agent home. Only the host answers each one's requests. What can pass between them is a file one writes and the other runs. The choices, by path:

- **Nested workspaces are refused.** The outer container can write the inner workspace's `.git/hooks`, `.git/config` and `.devcontainer`, which only the inner container sees read-only. A hook planted there runs with the inner session's AWS access, or on your machine when clone mode's git runs there. A warning would come too late, and two clones cost little. So the start refuses, whichever session comes second. Workspaces are compared as resolved paths. One session per workspace is the rule anyway.
- **Workspace files that run outside the container are reviewed, not blocked.** Besides git's, these are the files of the agents, editors and commit tools that a folder opened on your machine runs or obeys (`.claude/`, `.mcp.json`, `.vscode/`, `.cursor/`, `.kiro/`, a nested `.devcontainer`...). Making them read-only would break ordinary work: a task often needs a `.vscode/launch.json`. So they are hashed at start and listed at stop when they changed. Live monitoring alerts as they change.
- **A shared repository is a warning and a list.** A token serves the repositories you name. Two sessions with tokens for the same ones can hand code to each other through the server. Pushing is ordinary work, so the start only warns when another running session's `remotes` overlap this one's. The review at stop lists the remote-tracking branches that moved. The boundary stays the token's scope and branch protection. Clone mode removes the path.
- **The agent's home is monitored.** It is kept per workspace, so a project keeps its history. The hooks, MCP servers, permissions and instructions in it run in every later session there, whatever its access. They may be yours, so nothing is removed. The start names the ones it finds. The review at stop and live monitoring name the ones the session changed. Only the keys that run commands or grant permissions are compared. Skills the agent installs or syncs itself are left out, so ordinary use stays quiet.
- **AWS resources are monitored.** A session may write function code, an image, an SSM document or parameter, a build project or a pipeline. Whatever it wrote then runs with the access of whoever runs it. The session policy decides whether the session may write there. The reports and live monitoring mark those writes deterministically, whatever the model says.
- **The agent's sign-in stays shared** ([Signing in once](#signing-in-once)). A session could replace it with another account's, which the next session's chats would then use. The login is scoped to the model provider, not to AWS. Signing in once per workspace would cost more than it protects.
- **The network falls back, loudly.** Without its own network, a session runs on Docker's default bridge, where containers reach each other. The start says so in the terminal and as a notification. The notification matters because the start may run in the Web UI's server, where nobody reads the terminal.

Known limits:

- **Push or fetch.** The review cannot tell a push from a fetch. It misses a push that moves no remote-tracking branch.
- **Shared tokens.** Two sessions sharing a token are found by their `remotes` globs, not by the token.
- **Through AWS.** What reaches another session through AWS is seen in the writing session's events only.

### The network allowlist

With `egress: allowlist`, the container sits on an internal network with no route out. The only other container there is the session's proxy.

- **No route but the proxy.** The limit does not rely on the agent using `HTTPS_PROXY`.
- **Why a proxy container.** Firewall rules in the container need privileges it lacks. Host firewalls differ on each platform. A proxy container is plain Docker everywhere, with no listener on the host.
- **Minimal.** Standard-library Python, read-only, unprivileged. It resolves each name itself and connects to the address it checked. It refuses built-in names that resolve to private addresses or the metadata service.
- **AWS names anyone can own are denied.** These are EC2, load balancer, API Gateway and AppSync endpoints, since data could leave through them. Only you lift one, with `egress.undeny`.
- **Hosts approved mid-session.** The host rewrites the proxy's allowlist file, in a directory mounted read-only. The proxy reads it again when it changes. The request travels on the `cactus-perm` channel, so there is no new listener or command. The agent cannot write the file the proxy reads.
- **No DNS out.** A lookup can carry data in the name it asks for. The container gets a DNS server that leads nowhere: a documentation-only address, never a loopback one. So only names on its own network resolve. Docker's resolver sends any other name to that server, from the container's network, which has no route out. Without it, engines older than 26.0.0 forwarded such lookups through the host (CVE-2024-29018). Only the proxy resolves, and only names it lets through.
- **Behind a company proxy** (`egress.upstream`). The proxy checks the allowlist as before, then asks that proxy for a tunnel, by name. Such networks often resolve no outside name, so the address check is the company proxy's.
- **No credentials in the setting.** The allowlist file outlives the session for its report, and a password there would too. A local helper (Px, Cntlm) signs in instead. It also covers NTLM and Kerberos without code here.

## Agents

Each agent and editor is one short description in the code. The AWS side does not depend on them.

| | Claude Code | Codex |
|---|---|---|
| Session rules | Managed instructions file | Administrator requirements (developer instructions) |
| Journal hooks | Managed settings | Administrator requirements |
| Bedrock | Environment in managed settings | Built-in Bedrock provider, pinned in the requirements |
| Own sandbox | Not used | Full access: the container is the sandbox |

- **The vendor's organization layer.** Both use it, mounted read-only. User and project settings cannot override it.
- **Why the container is Codex's sandbox.** Codex's Linux sandboxes need user namespaces or Landlock. A container without capabilities lacks both.
- **Two agents side by side.** They keep separate homes, logins and transcripts. Their managed files have different names, so one read-only directory serves both.
- **The editor's own AI** (Cursor, Kiro). It gets the rules and the same `cactus-record` hooks through the editor's global layer: Kiro's global steering and hooks, Cursor's administrator hooks. This is weaker than managed settings. An editor may let its user switch a hook off, and Kiro runs hooks only in a trusted workspace.

### Signing in once

- **Copied, not mounted.** Logins live in `~/.cactus/<agent>-auth`. Each workspace gets a copy.
- **Kept in step.** While the session runs, each workspace's copy is kept equal to the shared one. A token refreshed in one container reaches the others. The copy that expires last wins. A logged-out file never replaces a login.
- **Expiry says nothing about the account.** When the API refuses the shared Claude login, the analysis tries up to three other logins. Each must be valid for at least a quarter of an hour. A CLI refreshes a login closer to its expiry, and a token refreshed in a copy that is then discarded would be lost. The first login that works replaces the shared one.
- **On Bedrock** (`auth: bedrock`). The host turns the agent's profile into temporary credentials. The profile's configuration and keys stay on your machine.

## Editors

| | VS Code | Cursor | Kiro |
|---|---|---|---|
| Attaches with | Dev Containers | Cursor's Dev Containers | Open Remote - SSH over `docker exec` |
| Starts the container | The editor | The editor | Cactus, with the Dev Containers CLI |
| Extensions from | Microsoft's marketplace | Cursor's | Open VSX |

**Kiro** has no Dev Containers support.

- **Cactus starts the container** from the same configuration and installs Kiro's server.
- **SSH without a port.** Cactus adds one SSH host per workspace. Its connection is `sshd` over `docker exec`: no daemon, no port.
- **Kiro's login.** Kiro's AI reads its login from `~/.aws/sso/cache`. That is the one writable place under the read-only `~/.aws`, and it holds only Kiro's token.
- **Why not DevPod.** It has had no stable release since March 2025. It also forwards git credentials and the SSH agent by default.

**Closing the window at stop.**

- **An extension in the image**, *Cactus session window*, closes the editor's window when the host signals it through a read-only directory. It asks first about unsaved files.
- **Your settings stay yours.** Cactus does not set `window.restoreWindows` for you, because it applies to all your work. Cactus changes nothing on your machine beyond what a session needs. The exception is a separate SSH config file and one `Include` line, for Kiro.

## The same session everywhere

Policies, container, mounts, journal and requests are the same on WSL, Linux and macOS. Platform specifics live in one module. Every platform runs both test suites. Three choices make this possible:

- **Only the `docker` CLI.** Any engine it reaches works: Docker Engine, colima, Podman, Docker Desktop.
- **Files between host and container.** No port, socket or firewall, which differ most between engines.
- **Paths written by the host.** They are absolute, not variables each editor expands its own way.

| What differs | What Cactus does |
|---|---|
| File ownership: mapped on Linux and WSL, anyone's on colima | Read-only mounts stay read-only |
| Docker contexts (colima, Docker Desktop) | The editor opens on the context the Docker CLI uses |
| Containers reaching the host's loopback (Docker Desktop, colima) | The Web UI's API requires [its token](overview.md#the-web-ui-and-its-tokens) |
| Logins on the Windows side of WSL, the macOS Keychain | Windows `~/.claude` and `~/.codex` are read from WSL, the Keychain is not |
| The editor's window on another OS (WSL) | Also closed from Windows, by its title |

**Windows only through WSL.** Cactus once ran in Windows' own Python, with Podman on WSL 2, and passed the same tests. It still needed WSL 2 for Podman's machine. That machine and the NTFS bind mounts kept failing:

- the AWS CLI hanging in containers;
- the analysis sandbox refused;
- Codex's home on NTFS;
- mounted files open to everyone, so no SSH `StrictModes` and no `git.ssh_key`;
- no resource limits;
- containers unable to reach the Web UI's server;
- processes stopped only by a hard kill.

Running everything inside WSL removes all of it. The editor still runs on Windows.

**The recommended engines are licence-free** (Docker Engine, colima). Docker Desktop works where your organization has the licence.
