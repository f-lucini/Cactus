# Updating

Cactus tells you when a new release is out. Installing it is always your step, once you have seen what changes, and only after the release's signature has been checked.

**Topics**

- [Knowing a release is out](#knowing-a-release-is-out)
- [Installing it](#installing-it)
- [By hand](#by-hand)
- [Going back](#going-back)
- [What the check sends](#what-the-check-sends)
- [How it works](#how-it-works)

## Knowing a release is out

- **Web UI**: a banner at the top of every page, *Cactus 0.3.0 is available*, or *fixes a security issue* in red. **What's new** opens the Updates page (also at the bottom of the sidebar): each newer release with its main changes, a link to its notes on GitHub, and how to install it. **Dismiss** hides the banner until the next release.
- **Terminal**: `cactus start` prints one line when a newer release is known. `cactus update --check` asks GitHub now and lists the newer releases with their main changes.

The check runs once a day, from the Web UI's server or in the background of `cactus start`; neither waits for it. To turn it off, set `update_check: false` (**Settings → Advanced**). **Check now** and `cactus update --check` still work when it is off.

## Installing it

Stop your sessions, then:

```bash
cactus update
```

1. It refuses while a session is running (its code would change under it) or while your checkout has local changes.
2. It fetches the release tags from the repository you cloned. A release tag that changed since you last fetched it is refused, and so is a release that does not follow from the commit you have (commits of your own, another branch): bring it in [by hand](#by-hand) then, with a merge or a rebase instead of `--ff-only`.
3. It checks that the newest release tag is signed by a key listed in `.github/release-signers` **of the version you have now**, not of the one being downloaded: whoever could change the repository could change that file too.
4. It shows the version, its main changes, the number of commits and the link to the release notes, and asks.
5. On `y`, it moves your checkout to the release (your branch stays checked out), reinstalls the Python package and, if you built the Web UI, rebuilds it with `npm ci` (the exact versions of the lock file).

Then restart the Web UI if it runs (`cactus-ui --stop && cactus-ui`) and rebuild the VS Code extension if you use it ([The VS Code extension](ui.md#updating)). The container images rebuild themselves at the next session that needs them.

When the signature does not check out, nothing changes: report it ([SECURITY.md](../SECURITY.md)). A version from before releases were signed lists no signers: you get a warning and decide. `-y` skips the question, never the signature check.

Installed another way than from a git checkout? Update it the way you installed it.

## By hand

The same steps, for a release `v0.3.0`:

```bash
git fetch --tags origin
git show HEAD:.github/release-signers > /tmp/cactus-signers        # the signers of the version you have
git -c gpg.ssh.allowedSignersFile=/tmp/cactus-signers verify-tag v0.3.0
git log --oneline HEAD..v0.3.0                                      # what changes
git merge --ff-only v0.3.0
venv/bin/pip install -e '.[ui]'
(cd ui/web && npm ci && npm run build)
```

## Going back

Check out the release you had, and reinstall:

```bash
git checkout v0.2.0
venv/bin/pip install -e '.[ui]'
(cd ui/web && npm ci && npm run build)
```

A newer configuration file still loads in an older release: keys it does not know produce a warning.

## What the check sends

One anonymous HTTPS request to `api.github.com` for the releases of the repository your checkout was cloned from (a fork checks its own). It carries no version, no identifier and nothing about your accounts or sessions; your network sees that you contacted GitHub. Your machine's `HTTPS_PROXY` applies. The answer is shown as plain text, and the links on the Updates page are built by Cactus from the repository and the release, never taken from the answer. When Cactus cannot tell which GitHub repository it comes from, nothing is sent, and `cactus update --check` says so.

## How it works

Design: [Updates](design/overview.md#updates), in [Architecture and design](design/overview.md). For maintainers, how a release is made: [Releases](development.md#releases).
