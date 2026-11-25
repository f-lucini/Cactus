# Git security

Git works in the container out of the box, and pushes with a token you give it. Your own git access stays on your machine.

<!-- cards -->
- 🌿 [Identity](#identity): your name and email, another, or none.
- 🔐 [Tokens and keys](#pushing-and-private-repositories): one per host, limited to the repositories you list.
- 🧱 [Clone mode](#clone-mode): the agent works on a copy; branches come back only when you approve.
- 🔍 [Review](#protecting-your-machines-git): what the session changed that runs outside the container.

**In short:** git works with no setup. To push, add a dedicated token to `git.credentials`. While a session runs, keep your machine's git out of its workspace, or use [clone mode](#clone-mode).

Git reads only a read-only config Cactus writes for the session, plus the repository's `.git/config` (also read-only: [why](#protecting-your-machines-git)), so `git config --global` and `git config` in the workspace fail. Never your `~/.gitconfig`, credential helpers, SSH agent or editor account: a push uses the session's token or fails. A token can come from [your own git](#your-own-gits-credential-off-by-default), host by host, when you ask for it.

## Identity

```yaml
git:
  identity: host        # default: user.name and user.email from your global git config
# identity: none        # commits fail until the agent passes one
# identity: {name: Jane Doe, email: jane.doe@example.com}
```

One session: `--git identity=…` ([syntax](cli.md#options)).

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

1. **Create a token for the agent**, not your own: GitHub, fine-grained, only the needed repositories (*Contents: read and write*), short expiry; GitLab, a project or group token.
2. **Save it where only you can read it:** `mkdir -p ~/.cactus/git; (umask 077; printf '%s\n' '<token>' > ~/.cactus/git/github.token)`.
3. **Add the entry** (or *Guardrails › Git*) and start. The start line shows `Git: <identity>; HTTPS tokens for github.com (acme/*, acme-tools/cli)`.

Git uses it over HTTPS (SSH remotes on that host become HTTPS), for the listed repositories only; the agent is told where it can push. It is read at start (a missing file stops the start), delivered read-only, deleted at stop or revocation, and its host passes the allowlist.

**One session**: *Options › Git*, ticking the tokens it gets or adding one under **Tokens for this session** (the form sends the file's path, never the token; a token typed but not added with **Add** holds the start back, as it holds back *Save* in *Guardrails › Git*), or `--git token=HOST|none`, `-s 'git.credentials+={…}'`.

### Your own git's credential (off by default)

Instead of a token file, an entry can take the credential your computer's git already has for that host:

```yaml
git:
  credentials:
    - host: github.com
      from_host: true                        # instead of token_file
      remotes: ["acme/app"]
```

At start Cactus asks your git for it (`git credential fill`), never interactively, and delivers it like a token file: for that host only, for the listed `remotes`, deleted at stop. In the Web UI, tick *From your git* when adding a token. Where your git keeps it:

| Platform | Usual helper | Without asking? |
|---|---|---|
| WSL | `store` in WSL, or Git Credential Manager of Git for Windows: when your WSL git has nothing, Cactus asks `git.exe` on your Windows PATH, then the manager where Git for Windows installs it (or point your WSL git's `credential.helper` at `git-credential-manager.exe`) | Yes once you signed in with git, in WSL or on Windows; Cactus tells it never to open a window |
| Linux | `store`, `cache`, `libsecret` (GNOME Keyring), Git Credential Manager, `gh auth git-credential` | `libsecret` needs an unlocked keyring (a desktop session); `cache` only while its daemon holds it |
| macOS | `osxkeychain` (Apple's and Homebrew's git) | Needs the login keychain unlocked (a desktop session); over SSH it fails |

When your git has nothing it can give without asking, the start stops and says so: sign in to the host with git once (on WSL, in WSL or with Git for Windows), or use a token file.

> **Warning** This is usually your personal credential, with all your access: everything in the container can read it, and on a remote instance it sits in memory until the session ends. Keep `remotes` narrow, and prefer a [dedicated token](#pushing-and-private-repositories) where the host offers one.

## SSH keys

A token is better: it is limited to repositories, and expires. When the remote only takes SSH, one private key can be copied in (off by default; `--git ssh_key=false` leaves it out for one session):

```yaml
git:
  ssh_key: ~/.cactus/git/deploy_key      # the private key, not the .pub
```

It is delivered read-only, used as git's only identity, and deleted with the tokens. **Anything in the container can read it** and use it wherever it is accepted: use a deploy key for one repository, never your personal key.

## Clone mode

The container works on a copy of the repository; the agent's work reaches yours only as branches you approve:

```yaml
git:
  clone: true
  push_branches: ["agent/*"]   # default
```

One session: `--git clone=true`, *Options › Git › On a copy*, or *On a copy (clone mode)* in the VS Code extension's *Customize…*. Every session: *Guardrails › Git*.

1. **At start**, the last commit and its history are copied to `~/cactus-clones/<id>/<name>`, which the editor opens. Uncommitted and untracked files (`.env`, `node_modules`) stay behind; the start says so.
2. **The agent commits on a branch** such as `agent/fix-login` and asks for it with `cactus-perm`.
3. **You see the commits and the diff** and answer `y` or `n` (nothing to edit or save for later):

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

4. **On `y`**, your repository's branch of that name is created or fast-forwarded. Pushing it to your server is up to you.

Never a branch outside `push_branches` or one checked out, so your working tree never changes; a non-fast-forward is refused, and the agent told to rebase or use a new branch.

**At the end** the copy is deleted; branches never pushed are kept, unreviewed, under `refs/cactus/<session id>/` (the stop line names them; `git log` to look, `git update-ref -d` to delete). After a crash, `cactus stop <workspace>` does it. Without `cactus-perm` (`-p none`, `ask_access: false`) every branch ends up there. The copy costs the size of `.git` once per session.

## Protecting your machine's git

Your machine's git runs a repository's hooks and some settings. So `.git/hooks` and `.git/config` are read-only in the container, `.git` cannot be moved, and at stop Cactus lists what the session added or changed, nested repositories and [linked worktrees](https://git-scm.com/docs/git-worktree) included:

```
GIT REVIEW: this session added or changed files that run OUTSIDE ITS CONTAINER: ...
  hook      /home/me/project/tool/.git/hooks/post-checkout
  pushed    origin/agent/fix at 3f2a9c1e0b7d in /home/me/project/.git (or fetched: code others may run)
```

| What is reviewed | Examples |
|---|---|
| Git | Hooks; settings that run commands (`core.sshCommand`, `core.pager`, aliases, filters, credential helpers, proxies…); new repositories (also inside `node_modules`, `vendor`, `venv`); a replaced `.git`; `commondir`, `config.worktree` |
| Agent and editor files run outside Cactus | `.claude/`, `.mcp.json`, `.codex/`, `.cursor/`, `.kiro/`, `.gemini/`, `.vscode/`, another `.devcontainer` (its `initializeCommand` runs on your machine), `.pre-commit-config.yaml`, lefthook's |
| The agent's settings kept for the next session | Hooks, MCP servers, permissions, instructions, skills |
| Remote branches that moved | What the session pushed or fetched, which CI or others may run |

A config file the review cannot read as git does is reported whole; hooks and tool files are compared in full up to 16 MiB, by size beyond. Nothing is removed (a legitimate `git init` or `.vscode/tasks.json` looks the same): review the list. A failed review warns you to check `.git` yourself.

With [live monitoring](reports.md#live-monitoring) it also runs at every check and alerts at once; a new repository alone (`git init`, a submodule) raises none. It is kept in the session's report, and covers a crashed session once `cactus stop <workspace>` or the Web UI's server cleans up.

> **Warning** While a session runs, do not run git on your machine in its workspace or a linked worktree, nor open it with an agent or editor outside Cactus. Use the attached editor, or clone mode.

## Settings from your own git config

Only `user.name` and `user.email` are copied (`identity: host`). Name others to carry over (`--git host_config=KEY` adds one for a session):

```yaml
git:
  host_config: [pull.rebase, core.autocrlf, fetch.prune, rebase.autostash]
```

They are read from your global git config at start (unset ones skipped), before the session's own settings. Keys that run a command or redirect credentials are refused (`credential.*`, `core.sshCommand`, `core.pager`, `alias.*`, `include.path`, `url.*.insteadOf`, `filter.*`, `diff.*`, `merge.*`, `gpg.*`, and the rest the [review](#protecting-your-machines-git) flags).

## Security

- **The token's scope is the real limit**: the container can read the token or key; `remotes` only guides an honest agent. Keep tokens narrow and short-lived, and protect default branches.
- **The workspace is riskier than clone mode**: planted files are only listed afterwards.
- **With Dev Containers**, your SSH agent and (VS Code) credential helpers stay reachable by programs other than git. Attach over SSH, the default ([why](agents-and-editors.md#with-dev-containers)).
- **Extensions you add** can ask your editor for an account you are signed in to; the editor asks once (*Accounts › Manage Trusted Extensions* takes it back). Cactus names them at start: add only trusted ones.
- **Limits**: with the allowlist, only port 443. The report sees pushes only in the chat; the review cannot tell a push from a fetch, and misses `git push <url>`. Two sessions on one repository are found by their tokens' `remotes` ([Several sessions](cli.md#several-sessions-at-once)).

*How it works and why:* a credential helper serves only the listed tokens: [Git](design/container.md#git).
