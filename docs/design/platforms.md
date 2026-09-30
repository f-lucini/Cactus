# Platforms and the Web UI

How a session stays the same on every platform, and what guards the Web UI's server. Steps: [Platforms](../platforms.md), [Container engines](../container-engines.md), [Web UI and VS Code](../ui.md). Part of [Architecture and design](overview.md).

## The same session everywhere

Policies, container, mounts, journal and requests are the same on WSL, Linux, native Windows and macOS. Platform specifics live in one module, and every platform runs both test suites. Three choices make this possible:

- **Only the `docker` CLI**, so any engine it reaches works: Docker Engine, colima, Podman, Docker Desktop.
- **[Files between host and container](overview.md#the-trust-model)**: no port, socket or firewall, which differ most between engines.
- **Paths written by the host**, absolute and in a form every engine accepts (`C:/Users/you/.cactus`), not variables each editor expands its own way.

| What differs | What Cactus does |
|---|---|
| File ownership: mapped on Linux and WSL, anyone's on colima, `0777` on native Windows | Read-only mounts stay read-only. On Windows, where a key cannot look private, git uses HTTPS tokens |
| Windows: the "is it alive" signal ends a process | Processes are checked without signals, and a session stops through a request file |
| Time zone names on Windows | The container gets the host's zone in standard naming |
| Docker contexts (colima, Docker Desktop) | The editor opens on the context the Docker CLI uses |
| Containers reaching the host's loopback (Docker Desktop, colima) | The Web UI's API requires its token |
| Logins on the Windows side of WSL, the macOS Keychain | Windows `~/.claude` and `~/.codex` are read from WSL, the Keychain is not |
| The editor's window on another OS (WSL) | Also closed from Windows, by its title |

Engines also report dropped capabilities differently, though the kernel enforces the same set ([Known differences](../container-engines.md#known-differences)).

## An editor reopening a finished session

At stop, the container and its network are removed, but the workspace's `devcontainer.json` still names that network. An editor that quit with a session window open restores it at its next start, fails with `network cactus-<hash> not found` (Kiro: *Could not establish connection*) and leaves a *Created* container until the next session. Even if it worked, it would lack credentials, managed configuration and journal.

The fix is `window.restoreWindows` in your **user** settings ([steps](../platforms.md#keep-the-editor-from-reopening-a-finished-session)). Cactus does not set it: it applies to all your work, and Cactus changes nothing on your machine beyond what a session needs, except a separate SSH config file and one `Include` line for Kiro.

## The Web UI server

The Web UI and the VS Code extension are front ends to `cactus-ui`, which runs sessions with the same code as `cactus start` and answers requests through the same checks and log. The start form sends its network and git fields as `cactus start --set KEY=VALUE` items. These go into the config data before parsing, so they are checked like the file and the form's command is exact. The server never exposes credentials, and stopping it stops its sessions. It is the one listener Cactus adds, so:

- **Loopback only, its own page only.** It refuses a non-local `Host` and calls from any other page or port, even one the editor forwarded from a container. The page runs only its own scripts and cannot be framed.
- **A token with nothing to type.** Each start writes 32 random bytes to `~/.cactus/api-token`, readable by you only. The extension and `cactus-ui --stop` send it only once the server proves it holds it (an HMAC challenge).
- **A one-time sign-in code for the browser**, traded for the token and kept for that address only, so a container or another user reaching `127.0.0.1` cannot answer your requests.
- **A new page address at every start**, apart from the API's, so nothing cached for an old address reaches the real server.
- **Answers where you clicked.** The extension's approve and deny commands act on the request clicked in its view, or ask which one, so another extension cannot approve for you.
- **Versions checked both ways.** An older server asks to be restarted, an older page to be rebuilt. The extension has no such check: reinstall it after an update.

Not covered: programs running as you can read the token, as they can your SSO cache. On a shared Linux machine, another user can glimpse the one-time code on a browser's command line: mount `/proc` with `hidepid=2`, or do not run the Web UI there.
