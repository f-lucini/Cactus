# The container

What the agent's container is given, what it is kept from, and why it is built that way. How to add tools and extensions: [Container tools](../container.md); the network and git: [Network access](../egress.md), [Git security](../git.md).

## Built once, started with nothing to fetch

The tools image (Ubuntu with the AWS CLI, Terraform, git, Python, and the extras you name) is built on your machine the first time it is needed and reused by every session. Its name says what is in it (which agents' command-line tools, which extra packages), so different sets never overwrite each other, and it carries a fingerprint of the files it was built from: after an update that changes them it is rebuilt at the next start, instead of silently reusing an image without the new layers. The container's configuration names the image and nothing else to install, so a session starts without downloading or compiling anything.

## Configured by the host, not by the container

Cactus writes the workspace's `.devcontainer/devcontainer.json` at every start, and the container sees that directory read-only: it cannot change its own mounts, capabilities or environment for the next start. A `.devcontainer` that is a symbolic link is refused, since the previous session could write the workspace and a link would turn a write into one anywhere on your machine.

## What the container gets

| | How | Why |
|---|---|---|
| The workspace | Read-write | The agent's work |
| The session's AWS credentials | Read-only `~/.aws`, the session's profiles only | Short-lived, renewed by the host, deleted at stop |
| Each agent's home (`~/.claude`, `~/.codex`) | Read-write, one per workspace | History, settings and the agent's login copy, kept between sessions of that workspace |
| The agents' managed configuration | Read-only | The session's rules and hooks, in the layer the agent's own settings cannot override |
| `cactus-perm`, `cactus-record` and their directories | The command read-only; one directory the container writes, one it only reads | Requests and hook records out, answers in |
| The session's git config | Read-only, the only one git reads | Identity and, when you gave any, repository-scoped tokens |

And what it does not get: your `~/.aws`, SSO cache, Cactus configuration, SSH keys, git credentials or other files. A workspace that is your home directory, or that contains `~/.aws`, `~/.ssh`, `~/.cactus` and the like, is refused, as is the Cactus checkout itself (the container could change the code your machine runs next).

## Hardening

- **Capabilities.** Every Linux capability is dropped except the handful the container's own start needs (changing file ownership for the user mapping, switching to the unprivileged user), and no process can gain new privileges. There is no `sudo`.
- **No bridges back to your machine.** The editor forwards its gpg-agent and X11 sockets into the containers it starts; Cactus mounts an empty read-only file over each, so neither reaches your keys or your display.
- **Its own network.** Each session's container is on a network of its own, so sessions cannot reach each other's editor servers or anything else on the default bridge.
- **The editor's own help, switched off.** Dev Containers copies your `~/.gitconfig`, installs a helper that forwards your git credentials, and answers git prompts with the account you are signed in with. Git in the container reads only the session's file, and those prompts are off, so a push uses the session's token or fails ([Git security](../git.md)).
- **Your machine's git.** The workspace's `.git/hooks` and `.git/config` are read-only in the container, and at stop Cactus lists every hook, risky setting and new repository the session added anywhere in the workspace, for you to look at before git on your machine runs them.

The choices behind git:

- **Deterministic git.** The global config git reads is the session's read-only file and the system file is off, so whatever writes `~/.gitconfig` in the container, the editor or the agent, changes nothing.
- **A small helper.** Tokens are served by a short credential helper that reads the session's token file and answers only for the repositories you listed.
- **Fail closed.** With no token for a remote, git has nothing to fall back on: no helper, no agent, no prompt. The push fails and says so, instead of quietly using your account.

## The network allowlist

With `egress: allowlist` the container is attached to an internal network that has no route out. The only other container on it is the session's proxy, which is also attached to an outbound network. The proxy lets HTTPS through to AWS, the agents' and the editor's hosts, package registries and the hosts you add, and logs what it refuses.

- **No route but the proxy.** The limit does not depend on the agent using the proxy: without it there is simply no way out.
- **Why a proxy container.** Firewall rules inside the container would need privileges it deliberately lacks, and firewall rules on the host differ between Linux, WSL, Windows and macOS engines. A small proxy container is plain Docker on every platform, and adds no listener on your machine.
- **The proxy is minimal.** A short program on the official Python image, run read-only, as your user, without capabilities. It decides on the host name the client asks for, resolves it itself and connects to the address it checked, so nothing in the container can point it elsewhere; built-in names that resolve to private addresses or the metadata service are refused.
- **It follows the session.** Each agent brings its sign-in and API hosts, each editor its server's and its marketplace's; a session with two agents allows both agents' hosts.
- **Fail closed.** If the internal network or the proxy cannot be set up, the session does not start.

## Containment, not a virtual machine

A container shares your machine's kernel (or, on Windows and macOS, the engine's virtual machine's). Cactus narrows what the container can reach; it does not make a kernel bug harmless. Keep the engine up to date, and treat the code the agent writes as untrusted until you have read it.
