# Platforms and the Web UI

How a session stays the same on every platform, and what guards the Web UI's server. The steps for each platform: [Platforms](../platforms.md), [Container engines](../container-engines.md), [Web UI and VS Code](../ui.md). Part of [Architecture and design](overview.md).

## The same session everywhere

Policies, container, mounts, journal and requests are identical on WSL, Linux, native Windows and macOS; platform specifics live in one module of the code, and every platform runs the unit and end-to-end suites. Three choices make it possible:

- **Only the `docker` CLI**, so any engine it reaches works (Docker Engine, colima, Podman, Docker Desktop).
- **Files between host and container**: no port to publish, socket to share or firewall to open, which is what differs most between engines.
- **Paths written by the host**, absolute and in the form every engine accepts (`C:/Users/you/.cactus` on Windows), instead of variables each editor expands its own way.

| What differs | What Cactus does |
|---|---|
| File ownership: mapped on Linux and WSL, anyone's on colima, `0777` on native Windows | Read-only mounts stay read-only everywhere; on Windows, where a key cannot look private, git uses HTTPS tokens |
| Windows: the "is it alive" signal ends a process | Processes are checked without signals; a session stops through a request file it watches |
| Time zone names on Windows | The container gets the host's zone in standard naming |
| Docker contexts (colima, Docker Desktop) | The editor opens on the context the Docker CLI uses |
| Containers reaching the host's loopback (Docker Desktop, colima) | The Web UI's API requires its token |
| Logins on the Windows side of WSL, the macOS Keychain | Windows `~/.claude` and `~/.codex` are read from WSL; the Keychain is not |
| The editor's window on another OS (WSL) | Also closed from Windows, by its title |

Engines report dropped capabilities differently (Docker lists `ALL`, Podman what it removed); the set the kernel enforces is the same, and the end-to-end tests check it.

## An editor reopening a finished session

At stop the container and its network are removed, but the workspace keeps its `devcontainer.json`, which names that network. An editor that quit with a session window open restores it at its next start and fails with `network cactus-<hash> not found` (Kiro: *Could not establish connection*), leaving a *Created* container until the next session removes it. Even if it worked, that container would have no credentials, no managed configuration and no journal.

The fix is `window.restoreWindows` in your **user** settings ([steps](../platforms.md#keep-the-editor-from-reopening-a-finished-session)). Cactus does not set it for you: it is your editor's setting for all your work, and Cactus changes nothing on your machine beyond what a session needs (the one exception is a separate SSH config file and one `Include` line for Kiro).

## The Web UI server

The Web UI and the VS Code extension are front ends to `cactus-ui`, which runs sessions with the same code as `cactus start` and answers requests through the same checks and log. It never exposes credentials, and stopping it stops the sessions it started. It is the one listener Cactus adds, so:

- **Loopback only, its own page only.** A non-local `Host`, or a call from any other page or port (including one the editor forwarded from a container), is refused; the page runs only its own scripts and cannot be framed.
- **A token with nothing to type.** Each start writes 32 random bytes to `~/.cactus/api-token` (yours only). The extension and `cactus-ui --stop` send it only after the server proves it holds it (an HMAC challenge).
- **A one-time sign-in code for the browser**, traded for the token and kept for that address only, so a container or another user reaching `127.0.0.1` cannot answer your requests.
- **A new page address at every start**, apart from the API's, so nothing a browser cached for an old address is used with the real server.
- **Answers where you clicked.** The extension's approve and deny commands act on the request clicked in its view, or ask which one, so another extension cannot approve for you.
- **Versions checked both ways.** A server older than the page asks to be restarted; a page older than the server asks to be rebuilt. The extension has no such check: reinstall it after an update.

Not covered: programs running as you can read the token, as they can your SSO cache. On a shared Linux machine another user can glimpse the one-time code on a browser's command line: mount `/proc` with `hidepid=2`, or do not run the Web UI there.
