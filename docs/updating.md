# Updating

Cactus tells you when a release is out; you install it once you have seen what changes and its signature checks out.

**In short:** stop your sessions, run `./install.sh --update` in the Cactus folder, answer `y`, then restart the Web UI (`cactus-ui --stop && cactus-ui`) and [rebuild the VS Code extension](ui.md#updating).

## Knowing a release is out

- **Web UI**: a banner, *Cactus 0.3.0 is available* (red: *fixes a security issue*). **What's new** opens *Updates*: each newer release, its changes and notes. **Dismiss** hides it until the next one.
- **Terminal**: `cactus start` prints one line; `./install.sh --update --check` asks GitHub now.

The check runs daily, from the Web UI's server or behind `cactus start`, never blocking them. `update_check: false` (*Settings › Advanced*) turns it off; **Check now** and `--check` still work.

## Installing it

```bash
cd ~/cactus                 # the folder you installed Cactus from
./install.sh --update       # -y: do not ask; -c PATH: another configuration file
```

1. **Refuses** while a session runs (its code would change under it) or your checkout has local changes.
2. **Fetches the release tags** from the repository you cloned. Refuses a tag that changed since your last fetch, or a release that does not follow from your commit (your own commits, another branch): merge or rebase that one [by hand](#by-hand).
3. **Checks** that the newest tag is signed, under its own name, by a key in `.github/release-signers` **of the version you have now**.
4. **Shows** the version, changes, commit count and notes, and asks.
5. **On `y`**, moves your branch to the release, reinstalls the Python package and, if you installed the Web UI, its server's packages and its page (`npm ci --ignore-scripts`; Node.js 20.19 or 22.12 and later, else it says so and leaves the page as it was).
6. **Warns**, with the code just installed, when the release changes a template you may have deployed in AWS (the [Athena table](aws-setup.md#the-athena-table), the sign-in companion's hosting, the [cactus role](aws-setup.md#a-cactus-role)): what you deployed stays as it was until you deploy it again, and the warning says how. Updating from 0.2.0 or earlier, which does not warn: run `cactus setup` again where you deployed the Athena table, so it reads the regions AWS opened since.

Container images rebuild when next needed. Not installed from a git checkout? Update it the way you installed it.

## By hand

```bash
git fetch --tags origin
git show HEAD:.github/release-signers > /tmp/cactus-signers        # the signers of the version you have
git -c gpg.ssh.allowedSignersFile=/tmp/cactus-signers verify-tag v0.3.0
git log --oneline HEAD..v0.3.0                                      # what changes
git merge --ff-only v0.3.0
venv/bin/pip install -e .                                           # '.[ui]' with the Web UI
(cd ui/web && npm ci --ignore-scripts && npm run build)             # with the Web UI
```

**Going back**: `git checkout v0.2.0`, then the last two commands. An older release warns about config keys it does not know.

## From a version that assumed a role

Sessions now scope your own credentials with `sts:GetScopedCredentials` by default ([Setting up AWS](aws-setup.md)); the cactus role is optional, for the profiles you name it for ([A cactus role](aws-setup.md#a-cactus-role)). After updating, choose:

- **To keep the role** where you deployed it: keep `role_name` (no longer defaulting to `CactusAgentRole`: write it) and `roles` in the configuration; the deployed role and its trust work as they are. Your permission set keeps `sts:AssumeRole`, `sts:SetSourceIdentity` and the role's inline-policy actions for revocation. `readonly` is AWS's `ReadOnlyAccess` there, as before.
- **To move to scoped credentials**: remove `role_name` and `roles`. Your permission set needs `sts:GetScopedCredentials` ([Your permissions](aws-setup.md#your-permissions)); without it a start stops with *sts:GetScopedCredentials was refused*. The default session policy is `readonly`, Cactus's compact read-only policy, instead of AWS's `ReadOnlyAccess`, which is far over the 2,048 characters a scoped session takes: a config that names `ReadOnlyAccess` or `ViewOnlyAccess` stops at start, name `readonly`. Grants saved with *Always* share those characters; a start that says they no longer fit names them. The role stacks `cactus setup` deployed (`cactus-<role name>`, and their StackSets in the management account) are then unused: delete them in CloudFormation (a StackSet's instances first).
- **Either way**: `no_role` and `remote.instance_profile` / `remote.credentials` are ignored, with a warning that names them: remove them, and the remote instances' role stack (`cactus-remote`), which nothing uses. `-r ROLE`, `-p PROFILE:ROLE`, `-n` and `/n[@SOURCE]` work as before ([Other roles](aws-setup.md#other-roles-not-recommended)), except that `-n` on a profile with no `role_arn` scopes its credentials instead of handing them over unchanged; `-p PROFILE=POLICY` is unchanged. `cactus setup` no longer deploys the role: [A cactus role](aws-setup.md#a-cactus-role) says how. The Athena stack (`cactus-athena-audit`) and the companion's (`cactus-companion`) are still used.
- **Sessions recorded before** can still be scanned: their events are found by the keys they recorded.

## Security

- **Signers come from the version you have**: whoever could change the repository could change the new list too. Trust goes from release to release, starting with the clone you reviewed.
- **A bad signature changes nothing**: report it ([SECURITY.md](../SECURITY.md)). A version from before signed releases lists no signers: you are warned and decide. `-y` skips the question, never the check, and installs nothing it cannot verify.
- **What the check sends**: one anonymous HTTPS request to `api.github.com` for the releases of the repository you cloned (a fork checks its own), or of [f-lucini/Cactus](https://github.com/f-lucini/Cactus) otherwise. No version, identifier or account data; your network sees you contacted GitHub. `HTTPS_PROXY` applies.
- **The answer is untrusted**: shown as plain text; the *Updates* page builds its links from the repository and the tag, never from the answer.

*How it works and why:* [Updates](design/overview.md#updates). How a release is made: [Releases](development.md#releases).
