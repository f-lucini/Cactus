# Git security

Git works in the container for everyday use and, with a token you give it, for pushes and private clones. Your git configuration and credentials stay on your machine.

**Topics**

- [What git uses in the container](#what-git-uses-in-the-container)
- [Identity](#identity)
- [Pushing and private repositories](#pushing-and-private-repositories)
- [SSH keys](#ssh-keys)
- [What VS Code would otherwise bring in](#what-vs-code-would-otherwise-bring-in)
- [Settings from your own git config](#settings-from-your-own-git-config)
- [Protecting your machine's git](#protecting-your-machines-git)
- [Clone mode](#clone-mode)
- [Limits](#limits)
- [How it works](#how-it-works)

## What git uses in the container

A read-only file Cactus writes for the session, plus the repository's own `.git/config`. So `git config --global` fails, as does `git config` in the workspace's repository ([below](#protecting-your-machines-git)). Your `~/.gitconfig`, credentials and SSH agent are not used, and a password prompt fails instead of reaching your machine.

## Identity

```yaml
git:
  identity: host        # default: user.name and user.email from your machine's global git config
# identity: none        # no identity: commits fail until the agent passes one
# identity:
#   name: Jane Doe
#   email: jane@example.com
```

For one session: `--git identity=none`, or `--git 'identity=Jane Doe <jane@example.com>'` (quoted).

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

1. Create a token for the agent, not your own. GitHub: a fine-grained token for only the repositories and permissions the task needs (*Contents: read and write*), with a short expiry. GitLab: a project or group access token.
2. Save it in a file only you can read:

   ```bash
   mkdir -p ~/.cactus/git
   (umask 077; printf '%s\n' '<token>' > ~/.cactus/git/github.token)
   ```

3. Add the `credentials` entry (or use *Git* in the Web UI's **Settings → Network and git**) and start a session. The start line shows `Git: <identity>; HTTPS tokens for github.com (acme/*, acme-tools/cli)`.

Git uses the token over HTTPS, for the listed repositories only (SSH remotes on that host become HTTPS); the agent is told where it can push. The token is read at start (a missing file stops the start), delivered read-only, and deleted when the session stops or you revoke it. With the [network allowlist](egress.md), these hosts are reachable.

### Tokens for one session

- Web UI start form, **Launch options → Git**: tick the config's tokens this session gets. **Tokens for this session** adds more (host, token file, owner/repo globs); the form sends the file's path, never the token.
- `--git token=HOST` (repeatable, or `token=a.com,token=b.com`) keeps only those of the config's tokens; `--git token=none`, none.
- `--set 'git.credentials+={host: gitlab.example.com, token_file: ~/.cactus/git/gitlab.token}'` adds one; `--git ssh_key=false` leaves the SSH key out ([Command line](cli.md#options)).

## SSH keys

A token is better: it can be limited to single repositories and expires. When the remote only takes SSH, one private key can be copied into the session (off by default):

```yaml
git:
  ssh_key: ~/.cactus/git/deploy_key      # the private key, not the .pub
```

It is delivered read-only, used as git's only identity, and deleted with the tokens. **Anything in the container can read it** and use it on any host that accepts it: use a deploy key for the one repository that needs it, never your personal key.

## What VS Code would otherwise bring in

The Dev Containers extension (VS Code's and Cursor's) would bring your git access into the container. Cactus turns off, for Kiro over SSH too:

- your `~/.gitconfig` and the editor's credential helper (git reads only the session's file, `GIT_CONFIG_GLOBAL`);
- answers to git prompts from your signed-in account (`GIT_ASKPASS`), so a push uses the session's token or fails;
- gpg-agent and X11 forwarding.

One path stays open by design: an **extension you add** (`-w ext=`, `extensions`) can ask your editor for an account you are signed in to. The editor asks you once (**Accounts → Manage Trusted Extensions** takes it back). Cactus names these extensions at start: add only ones you would trust with that account.

## Settings from your own git config

Only `user.name` and `user.email` are copied (with `identity: host`). Name others to carry over:

```yaml
git:
  host_config: [pull.rebase, core.autocrlf, fetch.prune, rebase.autostash]
```

For one session: `--git host_config=pull.rebase` (repeatable) adds one.

Each is read from your global git config at start (unset ones are skipped); the session's own settings come after. Keys that run a command or redirect credentials are refused: `credential.*`, `core.sshCommand`, `core.pager`, `alias.*`, `include.path`, `url.*.insteadOf`, `filter.*`, `diff.*`, `merge.*`, `gpg.*` and the rest the [git review](#protecting-your-machines-git) flags. For access, use `credentials` or `ssh_key`.

## Protecting your machine's git

Git on your machine runs the hooks and some settings of its repositories. So that the container cannot plant them:

- the workspace repository's `.git/hooks` and `.git/config` are read-only in the container;
- at the end of each session, Cactus lists every hook, risky setting (`core.sshCommand`, `core.pager`, aliases, filters, credential helpers, …) and new repository the session added anywhere in the workspace, nested ones included. It also covers the files git reads that the read-only mounts cannot: a `commondir` that sends git to another directory's config and hooks, and `config.worktree`, in the repository and in its [linked worktrees](https://git-scm.com/docs/git-worktree), whose folders may be anywhere on your machine:

  ```
  ============================================================
  GIT REVIEW: this session added or changed files that run
  OUTSIDE ITS CONTAINER: git on your host, an agent or editor
  you open on this folder there, the next session here:
  ============================================================
    hook      /home/me/project/tool/.git/hooks/post-checkout
    config    /home/me/project/tool/.git/config -> core.sshcommand
    file      /home/me/project/.vscode/tasks.json (tasks, launch configurations and settings of VS Code, Cursor and Kiro)
    agent     /home/me/.cactus/workspaces/3f9c0a1b2c3d/claude-data/settings.json -> hooks (every later session on this workspace)
    pushed    origin/agent/fix at 3f2a9c1e0b7d in /home/me/project/.git (or fetched: code others may run)
  ```

- the same review covers what runs outside git, with your machine's access or a later session's:
  - the files an agent or editor opened on the folder outside Cactus runs or obeys, anywhere in the workspace: `.claude/`, `.mcp.json`, `.codex/`, `.cursor/`, `.kiro/`, `.gemini/`, `.vscode/`, a `.devcontainer` other than the workspace's own (its `initializeCommand` runs on your machine), `.pre-commit-config.yaml` and lefthook's;
  - the agent's settings kept for the next session on this workspace: hooks, MCP servers, permissions, instructions, skills;
  - the remote branches that moved during the session: what it pushed (or fetched), which your CI, a colleague or another session may run.

Nothing is moved or deleted (a legitimate `git init` or `.vscode/tasks.json` looks the same): review the list before you run git there, or open the folder with an agent or editor outside Cactus. The list comes at the end: **while a session runs, do not run git on your machine in that workspace, or in a linked worktree of its repository, nor open it with an agent or editor outside Cactus**; use the editor attached to the container, or [clone mode](#clone-mode). With [live monitoring](reports.md#live-monitoring) on, the same review runs at every check and alerts as soon as something appears. It is also in the session record and the activity report. A session whose process died gets the same review when `cactus stop <workspace>`, or the Web UI's server at its next start, cleans up after it.

## Clone mode

By default the container works in your workspace itself. With clone mode it gets a copy of the repository instead, and the agent's work reaches your repository only as branches you approve:

```yaml
git:
  clone: true
  push_branches: ["agent/*"]   # default
```

For one session: `--git clone=true` (and `push_branches=GLOB`, which replaces the configuration's branches for that session), in the Web UI **Launch options → Git → On a copy** when you start it, or **On a copy (clone mode)** in the VS Code extension's *Customize…*. For every session: **Settings → Network and git**.

1. **At start**, Cactus copies the repository's last commit, with its history, to `~/cactus-clones/<id>/<name>`, and the editor opens that copy. Uncommitted changes and untracked files (`.env`, `node_modules`, build output) stay behind; the start says so. The copy has no remote.
2. **The agent commits on a branch** such as `agent/fix-login` and asks for it with `cactus-perm` (the agent is told how).
3. **You see the commits and the diff** where the session runs, and answer:

   ```
   ============================================================
   PUSH REQUEST 1726560000789  (branch agent/fix-login -> your repository, creates agent/fix-login)
   ============================================================
   Reason:
     Task: fix the login bug. Two commits, tests pass.
   Commits (2):
     3f2a9c1 Check the session's expiry before the redirect
     b81e004 Add a test for an expired session
   Files:
     src/login.py       | 6 ++++--
     tests/test_login.py | 14 ++++++++++++++
   Diff:
   ...
   Push it to your repository? [y] yes  [N] no:
   ```

4. **On `y`**, your repository's branch of that name points at the agent's commit: created if it does not exist, fast-forwarded if it does. Pushing it on to your server is yours to do, with your own credentials.

What a push cannot do:

- move a branch that is not in `push_branches`, or one checked out in your repository (`main` while you work on it): your working tree never changes;
- rewrite a branch's history: a branch that is not a fast-forward is refused, and the agent is told to rebase or use a new branch.

**At the end** of the session the copy is deleted. Branches the agent never had pushed are kept, unreviewed, under `refs/cactus/<session id>/` in your repository (the stop line names them): `git log refs/cactus/<session id>/agent/wip` to look, `git update-ref -d <ref>` to delete. After a crash, `cactus stop <workspace>` does the same.

The copy costs the size of `.git` once per session. Requests need `cactus-perm`, so a session with no AWS access (`-p none`) or with `ask_access: false` cannot ask: its branches are kept at the end as above.

## Limits

- **The container can read the token or key.** `remotes` keeps an honest agent on the right repositories; the real limit is the token's scope and expiry. Protect your default branches on the server.
- With the network allowlist, a git host on a port other than 443 is not reachable.
- The activity report sees pushes only in the chat. The review at stop lists the remote branches that moved, without telling a push from a fetch, and misses a push that moves no remote branch (`git push <url>`).
- Two running sessions that can push to the same repositories are found by the `remotes` of their tokens, not by the tokens themselves ([Several sessions at once](cli.md#several-sessions-at-once)).

## How it works

Design: [Git](design/container.md#git), in [Architecture and design](design/overview.md).
