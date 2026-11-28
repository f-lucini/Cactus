# Container design

Part of [Architecture and design](overview.md). User guide: [Agent tools](../container.md), [Network access](../egress.md), [Git security](../git.md), [Agents and editors](../agents-and-editors.md), [Platforms](../platforms.md).

## The container

- **Configured by the host.** Cactus writes the container's `devcontainer.json` at every start, where the container cannot change it, so it cannot change its own mounts or capabilities. Over SSH, the default, the file stays in the session's folder under `~/.cactus` (Cactus starts the container itself) and the workspace gets no `.devcontainer`; with Dev Containers it goes in the workspace's `.devcontainer/`, where the editor looks, and the container sees it read-only. A `.devcontainer` that is a symbolic link is refused.
- **Built once** on your machine, fingerprinted with its sources: an update rebuilds the image; a session downloads nothing. The base image's tag is not pinned in Cactus's Dockerfile: an update of it arrives with the next build, and what a session ran on is told by its record instead (`images` in `meta.json`: each image's id, and the digest of the user's Dockerfile).
- **The user's own layer goes on top, never instead.** A Dockerfile's instructions run as root at the build, and the agent then works in the result, so the file must be beyond every container's reach: it is a name, not a path, in `~/.cactus/dockerfiles`, which nothing mounts, and a symbolic link or a file someone else may write is refused. The build sees that file alone, so nothing of the machine can be copied into an image the agent reads; Cactus writes the `FROM` (the tools image) and gives the image its user back at the end, so the layer adds to the hardened image rather than replacing it. A remote session does not build it: what runs as root at a build stays on the machine it was written on.
- **Images are given back.** Each session leaves work images (its tools image, the user's layer, the editor's, the one Dev Containers derives per workspace), all labelled from the tools image. When a session ends and no other runs, those built from an older Dockerfile, which no start can use, go, and so do those no session built or used in `cleanup.images_days`. An image a container uses stays, and so does any image a kept one is built on: Docker does not always know that relation (BuildKit records no parent), and removing a base whose layers a kept image shares would free nothing and only force a rebuild, so it is read from the layers. Removal is by id, never forced. A start holds a shared lock from its images' build until it is marked active, the cleanup an exclusive one, so a cleanup never removes an image a start has just checked. Nothing shared with the rest of the machine is touched (Docker's build cache, other images), nor the records on disk.
- **Hardened.** Capabilities dropped but the few the start needs, no new privileges, no `sudo` (no sudoers entry either); an empty read-only file covers the editor's gpg-agent forwarding. `DISPLAY` names the blocked `:0` and `WAYLAND_DISPLAY` leads nowhere, so the editor forwards no display (blocking the socket alone made it pick the next free number).
- **A network per session**, so sessions cannot reach each other. If Docker cannot create it, the session falls back to the default bridge (never with the allowlist) and says so.
- **Refused workspaces.** Your home, any directory above it, anything inside a private directory such as `~/.aws`, `~/.ssh` or `~/.cactus`, and a workspace inside, or around, a running session's.
- **One workspace, other folders read-only.** A session writes in one folder only: its lock, the git review at stop, clone mode and a remote session's shadow repository are all about that folder, and a second writable one would need each of them again. Other folders (`read_only_folders`) are mounted read-only instead: the container cannot plant anything there for your machine to run, so they need neither a lock nor a review, nor anything brought back. Reading is enough to take a secret, so they are refused wherever a workspace is. A remote session sends a copy of each as it sends its workspace (a snapshot, what looks like a secret left out), into a repository of their own on the instance, mounted read-only there too; the work comes back from the workspace's repository only.
- **Containment, not a virtual machine.** A container shares the kernel, or the engine's virtual machine.

### Git

Dev Containers would copy your `~/.gitconfig` and forward your git credentials, and any editor's remote server answers git prompts with its GitHub sign-in. In a session:

- **Git reads only the session's read-only config.** A small credential helper serves only the tokens and repositories you listed; with no token for a remote, a push fails instead of using your account.
- **Your own git's credential only when an entry asks for it** (`from_host`), host by host. It is not forwarded the way Dev Containers does: there, every prompt in the container reaches every credential your machine has. Instead the host asks its own git once, at start, for that host only (`git credential fill`, the one interface every helper answers on WSL, Linux and macOS). The answer becomes the session's token like a file's would, kept to that entry's `remotes`, deleted at stop, and sent in memory to a remote instance. The ask is never interactive (no terminal prompt, no askpass, Git Credential Manager told not to open a window): a start must not stop on a dialog nobody sees, and a helper that cannot answer silently is reported instead.
- **`.git/hooks` and `.git/config` are read-only.** At stop, Cactus lists hooks, risky settings and repositories the session added, before your machine's git runs them. The rest of `.git` stays writable: git in the container writes there.
- **`.git` is bound onto itself**, read-write, so it cannot be renamed or replaced by one with its own config and hooks: a mount point cannot move. The read-only binds stay on top, since the engine mounts parents first.
- **The review assumes a hostile workspace.** `.git` is recorded by device and inode, so a replaced one shows. Config is read with git's own line rules; a file it cannot parse is reported by digest. Settings that run commands or redirect traffic include `submodule.*.update`, `remote.*.uploadpack`, `receivepack` and `proxy`, `http.*.proxy`, `interactive`, `tar`, `trailer`, `browser`, `man`, `guitool` and `instaweb`. Repositories inside `node_modules`, `vendor` and virtual environments count, one level down (two under npm scopes and `src`). Files are read capped, never through a link or FIFO. A failed review warns and never stops the clean-up. What it flags: [Git security](../git.md).
- **`commondir` and `config.worktree` are reviewed, not locked.** They can steer your machine's git (`commondir` says where the config and hooks are), but locking them would mean creating them in your repository, which breaks git or `git sparse-checkout`. So they are reviewed at stop, in the repository and its linked worktrees, and live monitoring alerts on them at once. Until then, keep your machine's git out of the workspace.

**Clone mode** removes that exposure: the container gets a copy of the repository, made without hardlinks (shared object files could be rewritten in place). Your machine never runs git inside the copy, whose config, hooks and attributes the container controls. Your repository fetches from it over git's ordinary transport, built for untrusted repositories, into a ref of its own, and the diff is computed there before any branch of yours moves.

**Dev Containers' forwarding is a known limit of that way.** No setting turns it off in VS Code (its settings only leave the helpers out of the container's config; the socket still answers). Git in the container never asks them, but another program can: that is why editors attach over SSH by default ([Editors](#editors)).

### Sessions side by side

Two sessions never share credentials, a container, a network or an agent home; only the host answers their requests. What can pass between them is a file one writes and the other runs:

- **Nested workspaces are refused.** The inner workspace's `.git/hooks`, `.git/config` and `.devcontainer` are read-only only in the inner container: the outer one could plant a hook that runs with the inner session's AWS access, or on your machine when clone mode's git runs. A warning would come too late and two clones cost little. Workspaces are compared as resolved paths.
- **Workspace files that run outside the container are reviewed, not blocked** (`.claude/`, `.mcp.json`, `.vscode/`, `.cursor/`, `.kiro/`, a nested `.devcontainer`, over SSH the workspace's own too...): read-only would break ordinary work (a task often needs a `.vscode/launch.json`). They are hashed at start and listed at stop when changed; live monitoring alerts as they change.
- **Installs can be locked, by choice** (`lock_installs`, off by default). The exception to *reviewed, not blocked*, for what the agent adds to itself rather than to the work: MCP servers, hooks, plugins and editor extensions. It uses each agent's own managed policy, which the container sees read-only (Claude Code's managed MCP file and settings, Codex's requirements, Kiro's user MCP file, Cursor's administrator hooks); the servers you want come from the config. It does not reach what an agent does not check (Kiro's workspace MCP file), nor packages installed into the home: those only the network allowlist limits. Off by default because ordinary work adds such things.
- **A shared repository is a warning and a list.** Sessions with tokens for the same repositories can hand each other code through the server. Pushing is ordinary work, so the start only warns when `remotes` overlap, and the stop lists the remote-tracking branches that moved. The boundary stays the token's scope and branch protection; clone mode removes the path.
- **The agent's home is monitored.** Kept per workspace for its history, its hooks, MCP servers, permissions and instructions also run in later sessions there. They may be yours, so nothing is removed: the start names them, the stop review and live monitoring name changes. Only keys that run commands or grant permissions are compared, skills the agent installs or syncs excluded, so ordinary use stays quiet.
- **AWS resources are monitored.** Code or settings the session writes (functions, images, SSM documents and parameters, build projects, pipelines) run later with someone else's access. The session policy decides whether it may write there; reports and live monitoring mark those writes.
- **The agent's sign-in stays shared** ([Signing in once](#signing-in-once)). A session could swap in another account's, which the next session would use; it reaches the model provider, not AWS, and one per workspace would cost more than it protects.
- **The network falls back, loudly.** Containers on Docker's default bridge reach each other; a fallback is said in the terminal and as a notification.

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
- **Hosts approved mid-session.** The host rewrites the proxy's allowlist file, in a directory mounted read-only, and the proxy rereads it. The request travels on the `cactus-perm` channel: no new listener, and the agent cannot write the file.
- **No DNS out**, since a lookup can carry data in its name. The container's DNS server is a documentation-only address (never loopback) that leads nowhere, so Docker's resolver answers only names on the container's network (without it, engines older than 26.0.0 forwarded such lookups through the host: CVE-2024-29018). Only the proxy resolves, and only names it lets through.
- **Behind a company proxy** (`egress.upstream`), the proxy checks the allowlist, then asks that proxy for a tunnel by name (such networks often resolve no outside name, so the address check is theirs). No credentials in the setting, which outlives the session in its record. A Basic sign-in comes from a file of the user's (`egress.upstream_credentials`), read on the host at each proxy start and handed to the proxy container's environment through docker's own (not its command line): the session directory never holds it, and the work container, only a client of the proxy, never sees it; the proxy sends it to the upstream proxy alone. NTLM and Kerberos stay with a local helper (Px, Cntlm), which covers them without Cactus keeping a challenge-response client.

## Agents

Each agent and editor is one short description in the code; the AWS side does not depend on them.

| | Claude Code | Codex |
|---|---|---|
| Session rules | Managed instructions file | Administrator requirements (developer instructions) |
| Journal hooks | Managed settings | Administrator requirements |
| Bedrock | Environment in managed settings | Built-in Bedrock provider, pinned in the requirements |
| Own sandbox | Not used | Full access: the container is the sandbox |

- **The vendor's organization-level layer**, mounted read-only, which user and project settings cannot override.
- **The container is Codex's sandbox** because Codex's Linux sandboxes need user namespaces or Landlock, which a container without capabilities lacks.
- **Two agents** keep separate homes, logins and transcripts; their managed files differ in name, so one read-only directory serves both.
- **The editor's own AI** (Cursor, Kiro) gets the rules and the same `cactus-record` hooks through the editor's global layer (Kiro's global steering and hooks, Cursor's administrator hooks). Weaker: an editor may let its user switch a hook off, and Kiro runs hooks only in a trusted workspace. Cursor's user rules live on your machine, not in the container, so its rules come as the context its `sessionStart` hook adds when a chat starts. Each of these files is mounted on its own, which keeps the file it was given: the host rewrites them in place, never by replacing them, so a grant reaches the editor's AI too.

### Signing in once

Logins live in `~/.cactus/<agent>-auth` and are **copied, not mounted**. Each workspace's copy is kept equal to the shared one while a session runs, so a token refreshed in one container reaches the others. The copy that expires last wins, and a logged-out file never replaces a login.

By default (`auth.host_login: separate`) the host's own logins are never read nor written: the containers sign in once on their own. The alternative is a convenience whose last risk cannot be closed, so it is opt-in.

A refresh token is good for one refresh, so a login shared with the host's own agent signs the host out at the containers' first refresh. With `auth.host_login: share` the host's Claude Code login is compared with the shared one every 30 seconds and at stop, both ways: refreshed on the host, it comes in; refreshed in a container, it is written back. Writing back puts container-written bytes into a file the host's unsandboxed Claude Code trusts, and a container could plant a login of an account its author controls, who would then read the host's conversations. So the token is written only when Anthropic says (the profile call Claude Code itself makes) that the access token belongs to the account the host's own `.claude.json` names, with no fewer scopes, as typed and bounded fields, into a file that exists and still has tokens; a check that cannot be made writes nothing. Only `claudeAiOauth` crosses either way: the host's MCP logins in the same file stay there. Codex's ChatGPT sign-in is kept the same way, its issuer asked through the OIDC userinfo endpoint, which answers only for a token it issued; the user it names and the ChatGPT account in the token's claims must be the host login's own, its ID token must name them too, and the account id written is the confirmed one. Kiro's IAM Identity Center refresh token is not single-use, so it needs nothing.

What these checks cannot see is the refresh token written beside the access token: the only way to learn its account is to spend it, which would sign out whichever side holds it. A container can therefore pair a confirmed access token with another account's refresh token, and the host's agent switches account at its next refresh. Cactus then asks about every new access token it finds in a file it wrote into and raises a high alert when the account changed, writing nothing more there; that tells the user, after the fact. Refreshing on the host instead (spending the shared refresh token there and handing both sides the result) would close it, at the price of racing the containers' own refreshes with tokens held in memory and of depending on each agent's private token endpoint; not done.

Expiry says nothing about the account: when the API refuses the shared Claude login, the analysis tries up to three others valid for 15 minutes or more (a CLI refreshes closer to expiry, and a refresh in a discarded copy would be lost); the first that works replaces it. With `auth: bedrock`, the host turns the agent's profile into temporary credentials and scopes them down, as a session's profiles, to calling models: one layer that allows inference, the model list and a Marketplace subscription made through Bedrock, and no STS action, so whoever holds them can neither issue a key nobody recorded nor assume a role. Their description is the session's with `-model`, so the report never takes their issue for the session's AWS access. A profile STS refuses to scope goes as it is, with a warning, rather than failing closed: a profile prepared for Bedrock alone may lack `sts:GetScopedCredentials`, and its own permissions are then the limit. Its configuration and keys stay on your machine.

## Editors

| | VS Code | Cursor | Kiro |
|---|---|---|---|
| Attaches with (default) | Remote - SSH over `docker exec` | Cursor's Remote - SSH over `docker exec` | Open Remote - SSH over `docker exec` |
| Or, with `attach: dev-container` | Dev Containers | Cursor's Dev Containers | (none: Kiro has no Dev Containers support) |
| Starts the container | Cactus, with the Dev Containers CLI (Dev Containers: the editor) | The same | Cactus |
| Extensions from | Microsoft's marketplace | Cursor's | Open VSX |

**Over SSH, by default.** The Dev Containers extensions bridge the container to your machine through their own channel to the editor, which nothing in the container's configuration can close (VS Code's: the SSH agent and your git and Docker credential helpers; Cursor's: the agent). An SSH attach has no such channel. Cactus starts the container with the Dev Containers CLI (the code the extensions run), installs the editor's server and extensions where its SSH extension looks, and adds one SSH host per workspace: `sshd -i` over `docker exec`, no daemon, no port. Being able to run `docker exec` is the authentication; Cactus's own key only satisfies `sshd`.

- **Forwarding is refused twice.** Cactus's SSH entry (`IdentityAgent none`, `ForwardAgent no`, `ForwardX11 no`) comes first in your SSH config, ahead of a `Host *` that would forward. The container's `sshd`, with a root-owned configuration, refuses the agent, X11, remote forwards and tunnels, and lets the editor forward only to the container's loopback. The client's side is the one that holds: `sshd` runs as the container's user, and a client that did not ask for a forwarding refuses one.
- **The SSH extensions add nothing of their own.** Remote - SSH and Cursor's carry no git or Docker credential bridge, and Cursor's GPG forwarding (off by default) is a remote forward `sshd` refuses. Checked in their packages and a live session; the desktop checks look for a forwarded agent in every SSH session, in case a release changes that.
- **The editor's settings are left alone.** On Windows, Remote - SSH asks each new host's platform (each workspace is a host); Cactus never edits your editor's settings: answer once per workspace, or set one wildcard entry for VS Code.
- **The server is installed before the editor connects**, for your editor's exact version, so a session opens with its extensions and downloads nothing at connect.
- **Installed once, in an image of the editor's.** Every container is new, and the server and extensions are a gigabyte to download and unpack, which made every start wait half a minute. So the first session builds an image on top of the tools image, with the same install script the container runs (which then finds everything there and skips it), and the next ones start from it. It is keyed by the editor's release, the tools image, the architecture and the extension list: any change, or a week's age (so extensions do not go stale), builds a new one that replaces the old. For VS Code it also holds the latest server release when that is not yours: VS Code's agent host downloads it before the editor's server starts. The build runs on your machine's Docker and network, like the tools image's; a failed build is a warning, and the container gets them as before. Dev Containers installs its own server, so it starts from the tools image.
- **`lock_installs` makes the server's extensions folder root's and read-only** once Cactus has installed the session's: the editor's Extensions view, an update or `--install-extension` in a terminal then fail. The server writes there only when the list changes, so it still starts; its list is made before the lock, or the server would drop the extensions it finds. With Dev Containers the editor installs its extensions itself, after Cactus is done, so the lock does not reach them.
- **What the editor's channel still reaches.** Any attach runs the editor's server in the container, as the agent's user, and remote development lets it reach your machine: `code` opens URLs in your browser, git's askpass asks your editor for a sign-in, an extension can run editor commands, a local terminal among them (a public report showed it). Cactus turns off git's use of the editor's sign-in and forwards no port; the rest needs another design, such as the agent in a container apart from the editor's server.

**Dev Containers stays available** (`attach: dev-container`) for VS Code and Cursor, for "Reopen in Container" and rebuilds from the editor. Before the editor opens, Cactus lists what its bridges would reach: the agent's keys (`ssh-add -l`; on WSL, Windows' agent too), the git credentials helpers hand out for the well-known hosts, the remotes and `git.credentials` (`git credential fill`, never interactive, the secret dropped at once), and your Docker registries. It says so (hosts only) and goes on: the tool warns, the user decides.

**Kiro** has no Dev Containers support. Its AI reads its login from `~/.aws/sso/cache`, the one writable place under the read-only `~/.aws`, holding only Kiro's token. DevPod was not used: no stable release since March 2025, and it forwards git credentials and the SSH agent by default.

**Closing the window at stop.** *Cactus session window*, an extension in the image, closes the window when the host signals it through a read-only directory, asking first about unsaved files. Cactus does not set `window.restoreWindows` (it applies to all your work); it changes only a separate SSH config file and one `Include` line.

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

**Windows only through WSL.** Cactus once ran in Windows' own Python, with Podman on WSL 2, passing the same tests, but Podman's WSL 2 machine and NTFS bind mounts kept failing: the AWS CLI hanging, the analysis sandbox refused, mounted files open to everyone (no SSH `StrictModes`, no `git.ssh_key`), Codex's home on NTFS, no resource limits, the Web UI's server unreachable, processes stopped only by a hard kill. Inside WSL all of it goes away, with the editor still on Windows.

**The recommended engines are licence-free** (Docker Engine, colima). Docker Desktop works where your organization has the licence.
