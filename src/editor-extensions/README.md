# Editor extensions shipped with Cactus

## Open Remote - SSH 0.3.3 (Kiro)

Kiro attaches to a session's container with a build of [Open Remote - SSH](https://github.com/jeanp413/open-remote-ssh) by jeanp413 (MIT, see the `LICENSE.txt` and `NOTICE` inside each `.vsix`) with extension hardening: the SSH library updated, host keys verified against the `known_hosts` files as OpenSSH does, hardened local listeners, remote install script and `ProxyCommand` handling, the server archive checked when its publisher has a checksum, the connection token kept out of the log, and shipped dependencies with no known advisory. Its changelog lists them.

Two files, the same code under two extension ids:

| File | Extension id | Use it |
|---|---|---|
| `open-remote-ssh-0.3.3.vsix` | `jeanp413.open-remote-ssh` | By default: Kiro lets this id use the remote resolver API with no setting, so it replaces the upstream release as it is |
| `cactus.open-remote-ssh-0.3.3.vsix` | `cactus.open-remote-ssh` | To keep it apart from the upstream release (below) |

The `ssh-remote` authority and every `remote.SSH.*` setting are the upstream's. Cactus accepts either id, version 0.3.3 or later, and warns at the start of a Kiro session when Kiro has neither. Installed from a file, the extension is pinned: Kiro does not replace it with a marketplace release on its own.

**The default id.** `./install.sh --ide kiro` installs it, or from this folder:

```bash
kiro --install-extension open-remote-ssh-0.3.3.vsix
```

**Cactus's own id.** Kiro gives the remote resolver API only to the ids its `product.json` lists, so another id needs to be allowed:

1. Uninstall the other one, so that only one extension provides the `ssh-remote` remote: `kiro --uninstall-extension jeanp413.open-remote-ssh`.
2. `kiro --install-extension cactus.open-remote-ssh-0.3.3.vsix`.
3. In Kiro's `argv.json` (`%USERPROFILE%\.kiro\argv.json` on Windows, `~/.kiro/argv.json` elsewhere; **Preferences: Configure Runtime Arguments** opens it), add the id:

   ```json
   "enable-proposed-api": ["cactus.open-remote-ssh"]
   ```

4. Quit Kiro and start it again: it reads `argv.json` only at startup.
