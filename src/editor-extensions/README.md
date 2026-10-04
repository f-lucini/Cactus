# Editor extensions shipped with Cactus

## Open Remote - SSH 0.3.2 (Kiro)

`open-remote-ssh-0.3.2.vsix` is the extension Kiro attaches to a session's container with: a build of [Open Remote - SSH](https://github.com/jeanp413/open-remote-ssh) by jeanp413 (MIT, see the `LICENSE.txt` and `NOTICE` inside the `.vsix`) with hardening fixes: `ssh2` 1.17.0 from the npm registry, host keys checked against the `known_hosts` files as OpenSSH does, the connection token left out of the log, and shipped dependencies with no known advisory.

It keeps the upstream extension id, `jeanp413.open-remote-ssh`: Kiro lets only that id use the remote resolver API. The `ssh-remote` authority and every `remote.SSH.*` setting are unchanged, so it replaces the upstream release as it is. Cactus warns at the start of a Kiro session when Kiro has an earlier version.

Install it with `./install.sh --ide kiro`, or from this folder:

```bash
kiro --install-extension open-remote-ssh-0.3.2.vsix
```
