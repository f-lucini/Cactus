# Updating

Cactus tells you when a release is out; you install it once you have seen what changes and its signature checks out.

**In short:** stop your sessions, run `cactus update`, answer `y`, then restart the Web UI (`cactus-ui --stop && cactus-ui`) and [rebuild the VS Code extension](ui.md#updating).

## Knowing a release is out

- **Web UI**: a banner, *Cactus 0.3.0 is available* (in red: *fixes a security issue*). **What's new** opens the *Updates* page (also in the sidebar): each newer release, its changes, notes and how to install. **Dismiss** hides it until the next release.
- **Terminal**: `cactus start` prints one line. `cactus update --check` asks GitHub now and lists what is new.

The check runs daily, from the Web UI's server or in the background of `cactus start`, never blocking them. `update_check: false` (*Settings › Advanced*) turns it off; **Check now** and `--check` still work.

## Installing it

```bash
cactus update
```

1. **Refuses** while a session runs (its code would change under it) or your checkout has local changes.
2. **Fetches the release tags** from the repository you cloned. It refuses a tag that changed since your last fetch, or a release that does not follow from your commit (your own commits, another branch): merge or rebase that one [by hand](#by-hand).
3. **Checks** that the newest tag is signed by a key in `.github/release-signers` **of the version you have now**.
4. **Shows** the version, changes, commit count and notes, and asks.
5. **On `y`**, moves your branch to the release, reinstalls the Python package and, if you built the Web UI, rebuilds it with `npm ci` (the lock file's exact versions).

Container images rebuild when next needed. Not installed from a git checkout? Update it the way you installed it.

## By hand

```bash
git fetch --tags origin
git show HEAD:.github/release-signers > /tmp/cactus-signers        # the signers of the version you have
git -c gpg.ssh.allowedSignersFile=/tmp/cactus-signers verify-tag v0.3.0
git log --oneline HEAD..v0.3.0                                      # what changes
git merge --ff-only v0.3.0
venv/bin/pip install -e '.[ui]'
(cd ui/web && npm ci && npm run build)
```

**Going back**: `git checkout v0.2.0`, then the last two commands. An older release loads a newer configuration, warning about keys it does not know.

## Security

- **Signers come from the version you have**: whoever could change the repository could change the new version's list too. Trust goes from release to release, starting with the clone you reviewed.
- **A bad signature changes nothing**: report it ([SECURITY.md](../SECURITY.md)). A version from before signed releases lists no signers: you get a warning and decide. `-y` skips the question, never the check.
- **What the check sends**: one anonymous HTTPS request to `api.github.com` for the releases of the repository you cloned (a fork checks its own), or of [f-lucini/Cactus](https://github.com/f-lucini/Cactus) when not cloned from GitHub. No version, identifier or account data; your network sees you contacted GitHub. `HTTPS_PROXY` applies.
- **The answer is untrusted**: shown as plain text; the *Updates* page builds its links from the repository and the tag, never from the answer.

## How it works

Design: [Updates](design/overview.md#updates). How a release is made: [Releases](development.md#releases).
