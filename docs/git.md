# Git security

Git works in the container for everyday use and, with a token you give it, for pushes and private clones. Your own git access stays on your machine.

**In short:** git works with no setup. To push, add a dedicated token to `git.credentials`. While a session runs, keep your machine's git out of its workspace, or use [clone mode](#clone-mode).

## What git uses in the container

A read-only file Cactus writes for the session (`GIT_CONFIG_GLOBAL`), plus the repository's own `.git/config`. So `git config --global` fails, as does `git config` in the workspace's repository ([why](#protecting-your-machines-git)).

The Dev Containers extension (VS Code's, Cursor's) would bring in your git access; Cactus keeps it from git, Kiro included. Git does not use your `~/.gitconfig`, credential helpers or SSH agent, and git prompts get no answer from your signed-in editor account (`GIT_ASKPASS`). A push uses the session's token or fails. Other programs can still reach what VS Code and Cursor forward ([Security](#security)).

## Identity

```yaml
git:
  identity: host        # default: user.name and user.email from your machine's global git config
# identity: none        # no identity: commits fail until the agent passes one
# identity: {name: Jane Doe, email: jane@example.com}
```

For one session: `--git identity=…` ([syntax](cli.md#options)).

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

1. **Create a token for the agent**, not your own. GitHub: a fine-grained token for only the repositories the task needs (*Contents: read and write*), with a short expiry. GitLab: a project or group access token.
2. **Save it where only you can read it:** `mkdir -p ~/.cactus/git; (umask 077; printf '%s\n' '<token>' > ~/.cactus/git/github.token)`.
3. **Add the entry** (or *Git* in *Settings › Network and git*) and start. The start line shows `Git: <identity>; HTTPS tokens for github.com (acme/*, acme-tools/cli)`.

Git uses it over HTTPS (SSH remotes on that host become HTTPS), for the listed repositories only, and the agent is told where it can push. It is read at start, and a missing file stops the start. It is delivered read-only, deleted at stop or revocation, and its host passes the allowlist.

**For one session**: in the start form's *Launch options › Git*, tick the tokens it gets, or add one under **Tokens for this session** (the form sends the file's path, never the token). On the command line: `--git token=HOST` or `token=none`, and `-s 'git.credentials+={…}'` ([syntax](cli.md#options)).

## SSH keys

A token is better: it can be limited to single repositories, and it expires. When the remote only takes SSH, one private key can be copied into the session (off by default; `--git ssh_key=false` leaves it out for one session):

```yaml
git:
  ssh_key: ~/.cactus/git/deploy_key      # the private key, not the .pub
```

It is delivered read-only, used as git's only identity, and deleted with the tokens. **Anything in the container can read it** and use it on any host that accepts it: use a deploy key for one repository, never your personal key.

## Clone mode

The container works on a copy of the repository; the agent's work reaches yours only as branches you approve:

```yaml
git:
  clone: true
  push_branches: ["agent/*"]   # default
```

For one session: `--git clone=true` ([syntax](cli.md#options)), *Launch options › Git › On a copy* in the Web UI, or *On a copy (clone mode)* in the VS Code extension's *Customize…*. For every session: *Settings › Network and git*.

1. **At start**, the last commit and its history are copied to `~/cactus-clones/<id>/<name>` (no remote), which the editor opens. Uncommitted and untracked files (`.env`, `node_modules`) stay behind; the start says so.
2. **The agent commits on a branch** such as `agent/fix-login` and asks for it with `cactus-perm`.
3. **You see the commits and the diff** where the session runs, and answer `y` or `n` (nothing to edit or save for later):

   ```
   PUSH REQUEST 1726560000789  (branch agent/fix-login -> your repository, creates agent/fix-login)
   Reason:
     Task: fix the login bug. Two commits, tests pass.
   Commits (2):
     3f2a9c1 Check the session's expiry before the redirect
     b81e004 Add a test for an expired session
   Files, Diff: ...
   Push it to your repository? [y] yes  [N] no:
   ```

4. **On `y`**, your repository's branch of that name is created or fast-forwarded to the agent's commit. Pushing it to your server is up to you.

A push never moves a branch outside `push_branches`, or one checked out in your repository, so your working tree never changes. A non-fast-forward is refused, and the agent told to rebase or use a new branch.

**At the end** the copy is deleted. Branches never pushed are kept, unreviewed, under `refs/cactus/<session id>/` in your repository (the stop line names them): `git log refs/cactus/<session id>/agent/wip` to look, `git update-ref -d <ref>` to delete. After a crash, `cactus stop <workspace>` does the same. Without `cactus-perm` (`-p none`, `ask_access: false`) the agent cannot ask, so all its branches end up there. The copy costs the size of `.git` once per session.

## Protecting your machine's git

Your machine's git runs its repositories' hooks and some settings. So `.git/hooks` and `.git/config` are read-only in the container, `.git` itself cannot be renamed or removed (git still writes in it), and at the end of each session Cactus lists what was added or changed in the workspace, nested repositories and [linked worktrees](https://git-scm.com/docs/git-worktree) included (their folders may be anywhere on your machine):

```
GIT REVIEW: this session added or changed files that run OUTSIDE ITS CONTAINER: ...
  hook      /home/me/project/tool/.git/hooks/post-checkout
  pushed    origin/agent/fix at 3f2a9c1e0b7d in /home/me/project/.git (or fetched: code others may run)
```

- **Git**: hooks, risky settings (`core.sshCommand`, `core.pager`, aliases, filters, credential helpers, submodule and pack commands, proxies, `interactive`, `tar`, `trailer`, `browser`, `man`, `guitool`, `instaweb`, …), new repositories (also inside `node_modules`, `vendor`, `venv`, `.venv`: one level, two under npm scopes and `src`), a `.git` replaced by another directory, and the `commondir` and `config.worktree` files the read-only mounts cannot cover. A config file with lines the review cannot read as git does is reported whole. Hooks and tool files are compared in full up to 16 MiB, by size beyond.
- **Agent and editor files** that an agent or editor opened outside Cactus runs or obeys: `.claude/`, `.mcp.json`, `.codex/`, `.cursor/`, `.kiro/`, `.gemini/`, `.vscode/`, a `.devcontainer` other than the workspace's own (its `initializeCommand` runs on your machine), `.pre-commit-config.yaml` and lefthook's.
- **The agent's settings** kept for the next session on this workspace: hooks, MCP servers, permissions, instructions, skills.
- **Remote branches that moved**: what the session pushed (or fetched), which your CI, a colleague or another session may run.

Nothing is removed, since a legitimate `git init` or `.vscode/tasks.json` looks the same: review the list first. If the review itself fails, the session still stops and a warning says to check `.git` yourself. **While a session runs, do not run git on your machine in that workspace or a linked worktree, nor open it with an agent or editor outside Cactus**; use the attached editor, or clone mode.

With [live monitoring](reports.md#live-monitoring) on, the review also runs at every check and alerts as soon as something appears; a new repository alone (`git init`, a submodule) raises none. It is kept in the session record and report, and covers a crashed session once `cactus stop <workspace>` or the Web UI's server cleans up.

## Settings from your own git config

Only `user.name` and `user.email` are copied (with `identity: host`). Name others to carry over (`--git host_config=KEY` adds one for a session):

```yaml
git:
  host_config: [pull.rebase, core.autocrlf, fetch.prune, rebase.autostash]
```

They are read from your global git config at start (unset ones skipped), before the session's own settings. Keys that run a command or redirect credentials are refused: `credential.*`, `core.sshCommand`, `core.pager`, `alias.*`, `include.path`, `url.*.insteadOf`, `filter.*`, `diff.*`, `merge.*`, `gpg.*` and the rest the [git review](#protecting-your-machines-git) flags.

## Security

- **The token's scope is the real limit**: the container can read the token or key, and `remotes` only guides an honest agent. Keep tokens narrow and short-lived, and protect your default branches.
- **The workspace is riskier than clone mode**: planted files are only listed afterwards.
- **What VS Code and Cursor forward**: your editor's SSH agent and its git and Docker credential helpers stay reachable from the container, by programs other than git. Keep no keys or credentials there for that editor, or use Kiro ([Security at a glance](security.md#what-it-does-not-protect)).
- **Extensions you add** (`-w ext=`, `extensions`) can ask your editor for an account you are signed in to. The editor asks once (*Accounts › Manage Trusted Extensions* takes it back); Cactus names them at start: add only trusted ones.

### Limits

- **Other ports**: with the allowlist, a git host on a port other than 443 is unreachable.
- **Pushes**: the activity report sees them only in the chat. The review cannot tell a push from a fetch, and misses one that moves no remote branch (`git push <url>`).
- **Two sessions, one repository** are found by their tokens' `remotes`, not the tokens ([Several sessions at once](cli.md#several-sessions-at-once)).

## How it works

A credential helper serves only the listed tokens. Design: [Git](design/container.md#git).
