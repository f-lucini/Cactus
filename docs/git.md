# Git

Git works in the container for everyday use — commits, branches, diffs — and, when you give it a token, for pushes and private clones. Your own git configuration and credentials stay on your machine, and git in the container cannot change what your machine's git will run later.

**Topics**

- [What git uses in the container](#what-git-uses-in-the-container)
- [Identity](#identity)
- [Pushing and private repositories](#pushing-and-private-repositories)
- [Protecting your machine's git](#protecting-your-machines-git)
- [Limits](#limits)
- [Design notes](#design-notes)

## What git uses in the container

Git in the container reads **one configuration file written by Cactus** for the session, read-only, plus the repository's own `.git/config`. So:

- `git config --global` does not work in the container (the file is read-only), and neither does `git config` in the workspace's repository (see [below](#protecting-your-machines-git));
- your `~/.gitconfig`, which VS Code copies into dev containers, is not used;
- your git credentials are not used: VS Code's helper that forwards them from your machine is bypassed, and git's `ssh` does not use an SSH agent.

## Identity

```yaml
git:
  identity: host        # default: user.name and user.email from your machine's global git config
# identity: none        # no identity: commits fail until the agent passes one
# identity:
#   name: Jane Doe
#   email: jane@example.com
```

With `host`, only the name and e-mail are copied, nothing else of your git configuration.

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

To set it up:

1. Create a token for the agent, not your personal one: on GitHub a fine-grained personal access token limited to the repositories and permissions the task needs (for example *Contents: read and write*), with a short expiry; on GitLab a project or group access token.
2. Save it in a file only you can read:

   ```bash
   mkdir -p ~/.cactus/git
   (umask 077; printf '%s\n' '<token>' > ~/.cactus/git/github.token)
   ```

3. Add the `credentials` entry, and start a session. The start line shows `Git: <identity>; HTTPS tokens for github.com (acme/*, acme-tools/cli)`.

In the session, git uses the token for the listed repositories over HTTPS; SSH remotes on that host (`git@github.com:acme/app.git`) are rewritten to HTTPS automatically. For any other repository no token is given, and git explains why. The agent is told which repositories it can push to.

The token is read when the session starts (a missing or unreadable file stops the start), delivered to the container read-only, and deleted when the session stops or when you revoke it. In the Web UI: **Settings → Git in the container**.

With the [network allowlist](egress.md), the hosts of `git.credentials` are reachable automatically.

## Protecting your machine's git

Git on your machine runs hooks and some configuration settings of the repositories it works in. So that the container cannot plant them:

- the workspace repository's `.git/hooks` and `.git/config` are read-only in the container;
- at the end of each session, Cactus lists every hook, risky configuration setting (`core.sshCommand`, `core.pager`, aliases, filters, credential helpers, …) and new repository the session added anywhere in the workspace, including nested repositories:

  ```
  ============================================================
  GIT REVIEW: this session added or changed files that git runs on
  YOUR HOST, outside the container:
  ============================================================
    hook      /home/me/project/tool/.git/hooks/post-checkout
    config    /home/me/project/tool/.git/config -> core.sshcommand
  ```

Nothing is moved or deleted: a legitimate `git init` looks the same as a malicious one. Review the list before you run git in that workspace on your machine. It is also in the session record and the activity report.

## Limits

- **The container can read the token.** Whatever git in the container can use, the agent can read. The list of repositories keeps an honest agent and a mistyped command on the right repositories; the real limit is the token's own scope and expiry. Protect your default branches on the server.
- **HTTPS only.** SSH keys are not delivered to the container.
- With the network allowlist, a git host on a port other than 443 is not reachable.
- Pushes do not appear in CloudTrail: the activity report sees them only in the chat.

## Design notes

- **Deterministic git.** The container's `GIT_CONFIG_GLOBAL` points to the session's read-only file, and the system file is switched off, so whatever writes `~/.gitconfig` in the container — VS Code or the agent — changes nothing.
- **A small helper.** Tokens are served by a short credential helper that reads the session's token file and answers only for the listed `owner/repo` globs.
