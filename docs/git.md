# Git security

Git works in the container for everyday use (commits, branches, diffs) and, with a token you give it, for pushes and private clones. Your own git configuration and credentials stay on your machine, and git in the container cannot change what your machine's git will run later.

**Topics**

- [What git uses in the container](#what-git-uses-in-the-container)
- [Identity](#identity)
- [Pushing and private repositories](#pushing-and-private-repositories)
- [SSH keys](#ssh-keys)
- [What VS Code would otherwise bring in](#what-vs-code-would-otherwise-bring-in)
- [Settings from your own git config](#settings-from-your-own-git-config)
- [Protecting your machine's git](#protecting-your-machines-git)
- [Limits](#limits)
- [How it works](#how-it-works)

## What git uses in the container

Only a read-only file Cactus writes for the session, plus the repository's own `.git/config`. So `git config --global` fails, as does `git config` in the workspace's repository ([below](#protecting-your-machines-git)), and neither your `~/.gitconfig` nor your credentials are used: no credential helper, no SSH agent, and a password prompt fails instead of reaching your machine.

## Identity

```yaml
git:
  identity: host        # default: user.name and user.email from your machine's global git config
# identity: none        # no identity: commits fail until the agent passes one
# identity:
#   name: Jane Doe
#   email: jane@example.com
```

## Pushing and private repositories

Give the session a **dedicated token** per git host, and the repositories it may use:

```yaml
git:
  credentials:
    - host: github.com
      token_file: ~/.cactus/git/github.token
      remotes: ["acme/*", "acme-tools/cli"]   # owner/repo globs; default: every repository on the host
      # username: x-access-token             # default; GitLab: oauth2
```

1. Create a token for the agent, not your own: on GitHub a fine-grained token limited to the repositories and permissions the task needs (*Contents: read and write*), with a short expiry; on GitLab a project or group access token.
2. Save it in a file only you can read:

   ```bash
   mkdir -p ~/.cactus/git
   (umask 077; printf '%s\n' '<token>' > ~/.cactus/git/github.token)
   ```

3. Add the `credentials` entry (or use **Settings → Git in the container** in the Web UI) and start a session. The start line shows `Git: <identity>; HTTPS tokens for github.com (acme/*, acme-tools/cli)`.

Git uses the token over HTTPS for the listed repositories (SSH remotes on that host are rewritten to HTTPS); any other repository gets none, and git says why. The agent is told where it can push. The token is read at start (a missing file stops the start), delivered read-only, and deleted when the session stops or you revoke it. With the [network allowlist](egress.md), these hosts are reachable automatically.

## SSH keys

A token is the better choice: it can be scoped to single repositories and expires. When the remote only takes SSH, one private key can be copied into the session instead (off by default):

```yaml
git:
  ssh_key: ~/.cactus/git/deploy_key      # the private key, not the .pub
```

It is delivered read-only, used as git's only identity (`IdentitiesOnly=yes`), and deleted with the tokens. **Anything in the container can read it** and use it on any host that accepts it: use a deploy key for the one repository that needs it, never your personal key. On native Windows, mounted files have mode `0777` and SSH refuses the key: use `credentials` there.

## What VS Code would otherwise bring in

The Dev Containers extension (VS Code's and Cursor's) does a few things a session does not want, and Cactus switches each off; Kiro, over SSH, gets the same settings and forwards no port on its own.

| What the editor does | In a Cactus session |
|---|---|
| Copies your `~/.gitconfig` into the container | Not read: git reads the session's file (`GIT_CONFIG_GLOBAL`), and the system file is off |
| Installs a credential helper that forwards your git credentials | Not read, and no helper is inherited from anywhere else |
| Answers credential prompts in container terminals from your signed-in account (`GIT_ASKPASS`) | Off: `git.terminalAuthentication` and `github.gitAuthentication` are false, and `GIT_TERMINAL_PROMPT=0`, so a push uses the session's token or fails |
| Forwards the gpg-agent and X11 sockets | Blocked with an empty file over each socket |

One path stays open by design: an **extension you add** (`--extension`, `extensions`) can ask the editor on your machine for an account you are signed in to. The editor asks you once and remembers (**Accounts → Manage Trusted Extensions** takes it back). Cactus names these extensions at start:

```
Extensions added to this session: github.vscode-pull-request-github. One can ask your VS Code
for the GitHub account you are signed in with (it asks you to allow it once); add only extensions you
would trust with it.
```

## Settings from your own git config

Only `user.name` and `user.email` are copied by default (with `identity: host`). Name any others you want:

```yaml
git:
  host_config: [pull.rebase, core.autocrlf, fetch.prune, rebase.autostash]
```

Each key is read from your global git config at start (unset ones are left out), and the session's own settings are applied after them. Keys that run a command or redirect credentials are refused, with the reason: `credential.*`, `core.sshCommand`, `core.pager`, `alias.*`, `include.path`, `url.*.insteadOf`, `filter.*`, `diff.*`, `merge.*`, `gpg.*` and the rest the [git review](#protecting-your-machines-git) flags. For access, use `credentials` or `ssh_key`.

## Protecting your machine's git

Git on your machine runs the hooks and some settings of the repositories it works in. So that the container cannot plant them:

- the workspace repository's `.git/hooks` and `.git/config` are read-only in the container;
- at the end of each session, Cactus lists every hook, risky configuration setting (`core.sshCommand`, `core.pager`, aliases, filters, credential helpers, …) and new repository the session added anywhere in the workspace, nested repositories included:

  ```
  ============================================================
  GIT REVIEW: this session added or changed files that git runs on
  YOUR HOST, outside the container:
  ============================================================
    hook      /home/me/project/tool/.git/hooks/post-checkout
    config    /home/me/project/tool/.git/config -> core.sshcommand
  ```

Nothing is moved or deleted (a legitimate `git init` looks the same): review the list before you run git in that workspace. It is also in the session record and the activity report.

## Limits

- **The container can read the token or key.** `remotes` keeps an honest agent on the right repositories; the real limit is the token's scope and expiry. Protect your default branches on the server.
- With the network allowlist, a git host on a port other than 443 is not reachable.
- Pushes do not appear in CloudTrail: the activity report sees them only in the chat.

## How it works

Design: [Hardening](design/container.md#hardening), in [Architecture and design](design/overview.md).
