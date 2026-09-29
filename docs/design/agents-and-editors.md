# Agents and editors

How Cactus runs Claude Code and Codex in the container, one or both, and how VS Code, Cursor and Kiro attach to it. How to choose them: [Agents and editors](../agents-and-editors.md); how they sign in: [Agent sign-in](../sign-in.md).

## One description per agent and per editor

Everything Cactus needs to know about an agent is a short description: its editor extension, its home directory in the container and the variable that points it there, where it reads organization-level (managed) configuration, which of its files are transcripts, its login file, its command-line tool, and the hosts it signs in through. The same holds for an editor: its command on your machine, how it attaches, where its server lives in the container, and what it downloads. The rest of Cactus works from these descriptions, and nothing on the AWS side depends on them, so policies, requests, credentials and reports are the same whichever agent and editor you pick.

## What each agent is told, and how

Each agent gets the session's rules the way its vendor provides for organization-wide configuration: a layer the user's and the project's own settings cannot override, mounted read-only.

| | Claude Code | Codex |
|---|---|---|
| The session's instructions (policies, rules, how to ask for more) | Its managed instructions file | Its administrator requirements, as developer instructions (with a readable copy next to them) |
| The journal's hooks (every prompt and tool call) | Its managed settings | Its administrator requirements |
| Amazon Bedrock | An environment in its managed settings that selects the session's Bedrock profile | Its built-in Bedrock provider, pinned with that profile in the requirements |
| Its own sandbox | Not used | Full access, and the modes that cannot work in the container refused |

**Why the container is Codex's sandbox.** Both of Codex's Linux sandboxes need user namespaces or Landlock, which a container with every capability dropped and no new privileges does not allow; commands would simply fail. Giving the container what they need would weaken it for everything else. So the container is the sandbox, as it is for Claude Code.

## Two agents in one session

A session can run Claude Code and Codex side by side (`agent: [claude-code, codex]`). Nothing is shared between them that is not shared already:

- **Each keeps its own home**, its own login copy and its own transcripts; both extensions are installed.
- **Their managed files have different names**, so the host writes them to one directory that each agent sees as its own managed directory: the same rules for both, each in its own format.
- **The journal copies each agent's transcripts into a directory of its own**, because their files can share a name, and a hook record says which agent made it. The report and monitoring read both, merged in time order ([The journal and the analyses](journal-and-analysis.md)).
- **The network allowlist lets both agents' hosts through**, and the tools image with the command-line tools has both.

The first agent named is the session's primary one. It only decides the order things are shown in.

## Signing in once

With `auth: login`, each agent's login is kept on your machine (`~/.cactus/claude-auth`, `~/.cactus/codex-auth`) and shared between workspaces:

- **Copied, not mounted.** Each workspace gets its own copy before its container starts, and the host keeps it equal to the shared one while the session runs, so a token one container refreshes reaches the others within a second. The copy that expires last wins, and a logged-out file never replaces a login.
- **A login made on your machine counts.** At start the newest login among the workspaces' copies and your own agent's (`~/.claude`, `~/.codex`, and on WSL also the Windows ones) becomes the shared one. A Codex extension signed in on Windows, for instance, signs in every Codex session in WSL. On macOS, Claude Code keeps its own login in the Keychain, which is not a file Cactus reads: sign in once in a session.
- **Every session shares it.** Sign in with an account you are willing to use in every project.

With `auth: bedrock`, the agent uses an AWS profile you prepared for it. The host resolves it to temporary credentials and writes them, renewed, next to a profile of the same name in the session's read-only `~/.aws`; the profile's configuration, your SSO cache and any keys stay on your machine. Cactus does not narrow that profile: its permissions are what you gave it.

The analyses (report, request review, monitoring) run in the analysis sandbox on the agent the session has a login for: Claude when Claude Code is one of the agents, Codex when it is the only one, and with no agent the one the configuration names (Claude Code when none); `analysis.engine` can only pick between two agents, or send every session to Nova.

**The editor's own AI.** Cursor and Kiro have an AI of their own, so a session with them installs no agent unless one is chosen. What an agent gets from its managed files, their AI gets through the editor's own layer, where the editor's user and project settings do not reach and the container cannot write: Kiro's global steering and global hooks in the container's home, Cursor's administrator hooks file. The hooks are the same `cactus-record` with the editor's name, so the journal keeps those records apart; the editor leaves no transcript to copy, so the records are that AI's chat for the analyses. It is weaker than an agent's managed settings: an editor can let its user switch a hook off, and Kiro runs hooks only in a trusted workspace.

## How each editor attaches

| | VS Code | Cursor | Kiro |
|---|---|---|---|
| Attaches with | Microsoft's Dev Containers extension | Cursor's own Dev Containers extension | Open Remote - SSH, over `docker exec` |
| Who starts the container | The editor, from the configuration Cactus wrote | The editor | Cactus, with the Dev Containers command-line tool |
| Extensions from | Microsoft's marketplace | Cursor's marketplace | Open VSX |
| Its own AI | None in the way | Its tools run in the container; with no agent it gets the session's rules and the journal's hooks through the administrator's hooks file there | In the container (Kiro runs it with the other extensions), on your shared Kiro login; with no agent it gets the rules as global steering and the journal's hooks as global hooks |

**Kiro without Dev Containers.** Kiro has no Dev Containers support, so Cactus starts the container itself with the reference Dev Containers tool, from the same configuration, installs Kiro's remote server for your Kiro version and the session's extensions, and adds one SSH host per workspace to your SSH configuration. That host's connection is an SSH server run on the standard input and output of `docker exec`: no daemon, no port, on your machine or in the container. Its tunnels can reach only the container's own loopback. An SSH server gives its sessions a clean environment, so the container's (the agent's home, git's own configuration, the allowlist's proxy) would not reach Kiro's server: a small wrapper in the image starts `sshd` with that environment, the one the Dev Containers extension gives VS Code.

**Kiro's own AI signs in in the container.** Kiro runs its AI as an extension on the remote side, so in a session it runs in the container and reads its login from `~/.aws/sso/cache` there. That directory is the one writable place under the session's read-only `~/.aws`, and holds only Kiro's token and, for an IAM Identity Center sign-in, the client registration it names. They are shared between workspaces like the agents' logins, taken from your machine's Kiro, and never written back to it. It is the one thing of your machine's SSO cache that reaches a container; it opens Kiro for the agent, not your AWS accounts.

**Why not DevPod for Kiro.** DevPod also starts dev containers and reaches them over SSH, but it has had no stable release since March 2025, and it forwards your git credentials and SSH agent into the container by default. The Dev Containers tool and Open Remote - SSH are maintained, and `sshd` over `docker exec` needs no listener at all.

## Closing the window at stop

When a session stops, its container goes away, and an editor window left attached to it would only show errors. So the tools image carries a small extension, *Cactus session window*, that every editor runs in the container: at stop the host tells it through a read-only control directory, and it closes its own window a moment before the container is removed (asking first when files are unsaved). It needs the editor's extension host to be running in the container: Cursor may first ask you to sign in, and Kiro to trust the remote host. On WSL Cactus also closes a window from the Windows side, by its title. An editor that quits with a session window open will try to reopen it at its next start; [Platforms and engines](platforms.md#an-editor-reopening-a-finished-session) explains why that fails and how to avoid it.

## Supported and experimental

Claude Code in VS Code is tested with every feature on every platform. Codex, Cursor and Kiro work and are covered by tests, but not every feature and platform is checked with them, and each depends on third-party pieces that change without notice (an extension's release on a marketplace, an editor's remote server, an agent's configuration format). A change to an agent or an editor comes with its end-to-end test, and says on which platforms it was tried.
