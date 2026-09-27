# Platforms and engines

What differs between the platforms, the container engines and the editors, and how Cactus keeps a session the same on all of them. The steps for each platform, and the versions tested: [Platforms](../platforms.md), [Container engines](../container-engines.md).

## The same session everywhere

A session behaves the same on every platform: the same policies, the same container, the same mounts, the same journal and requests. What changes is how Cactus reaches the pieces around it (the engine, the editor, the browser, your files), and those differences are kept in one place in the code, so the rest never needs to know which platform it runs on. Every platform runs the unit and the end-to-end suites.

Three things make that possible:

- **Only the `docker` command.** Cactus and the editors talk to the engine through the Docker CLI, so any engine the CLI reaches works: Docker Engine, colima, Podman with the Docker CLI, Docker Desktop.
- **Files for everything between host and container.** Requests, answers, hook records and control messages are files in directories both sides see. There is no port to publish, no socket to share and no firewall to open, which is what differs most between engines.
- **Paths written by the host.** The container's configuration carries absolute host paths, in the form every engine accepts (forward slashes, `C:/Users/you/.cactus` on Windows), instead of variables the editor would expand differently on each platform.

## Where things run

| | WSL | Linux | Windows, native | macOS |
|---|---|---|---|---|
| Cactus, Python, AWS CLI, git | In WSL | On the machine | Windows | macOS |
| Container engine | Docker Engine in WSL (or Docker Desktop) | Docker Engine | Podman's machine on WSL 2, with the Docker CLI (or Docker Desktop) | colima's virtual machine (or Docker Desktop) |
| The editor | On Windows, opened on the WSL path (`\\wsl.localhost\…`) | On the machine | Windows | macOS |
| Projects | WSL's file system | Your home | Your user profile folder | Your home (shared with colima by default) |

Linux containers need a Linux kernel: on Windows and macOS every engine runs them in a virtual machine. WSL 2 is the standard one on Windows, which is why both Windows setups need it.

## Differences Cactus handles

| | What differs | What Cactus does |
|---|---|---|
| File ownership | Linux and WSL map the container user to yours; colima shows every shared file as owned by whoever looks at it; native Windows shows mounted files as mode `0777` | Nothing to set up on colima; read-only mounts stay read-only everywhere. On Windows, where a private key cannot look private, git uses HTTPS tokens instead of an SSH key |
| Checking a process | On Windows, the usual "is it alive" signal ends the process | Windows processes are checked without signalling them, and a session is always stopped by a request file it watches, never by a signal |
| The time zone | Windows names zones its own way | The container gets the host's zone in the standard naming, on every platform |
| The engine's context | colima and Docker Desktop register a Docker context; the editor may pick another one | The editor is opened on the context the Docker CLI uses |
| The editor's command | Windows commands are `.cmd` files | The editor is started through its resolved path |
| Reaching the host's loopback | Containers on Docker Desktop and colima can reach your machine's `127.0.0.1`; on Windows with Podman they cannot | The Web UI's API requires its token, so reaching it is not enough ([Web UI and API](web-ui.md)) |
| Logins already on the machine | On WSL the agents may be signed in on the Windows side too; on macOS Claude Code keeps its login in the Keychain | Cactus also looks at the Windows `~/.claude` and `~/.codex` from WSL; the Keychain is not read, so sign in once in a session |
| The desktop shortcut | Each desktop has its own kind | A Windows shortcut (from WSL too), a Linux application entry, a macOS app in `~/Applications` |
| Opening the browser | WSL has no browser of its own | From WSL the Windows browser is used; elsewhere the default one |
| Closing the editor's window at stop | The window is on another operating system than Cactus (WSL) | Everywhere an extension in the container closes it; on WSL Cactus also closes it from Windows, by its title |

## An editor reopening a finished session

A session's container, and the network it is attached to, are removed when the session stops. The workspace keeps its `.devcontainer/devcontainer.json`, which names that network. So when an editor reopens a session window by itself, at its next start, it tries to start or create the container again, and fails:

```
docker: Error response from daemon: failed to set up container networking: network cactus-<hash> not found
```

(Kiro, which attaches over SSH, fails with *Could not establish connection to cactus-…*.) The container it tried to create stays behind in the *Created* state until the next session on that workspace removes it. Even without that error, a container brought up outside a session would have no credentials, no managed configuration and nobody answering the journal's hooks.

Cactus closes the session's window when it stops. The window is reopened only when the editor quit while it was still open (you closed the editor first, the machine restarted, the window stayed open because the editor never let the closing extension run), and only because the editor restores the windows it had at its last quit. VS Code, Cursor and Kiro share that behaviour and the setting that turns it off, `window.restoreWindows`, which must be in your **user** settings: it applies to the application, so a workspace or a container cannot set it. The steps for each platform are in [Platforms](../platforms.md#keep-the-editor-from-reopening-a-finished-session).

Why Cactus does not set it for you: it is a setting of your editor on your machine, used for all your work, not only Cactus sessions, and Cactus changes nothing of your machine's configuration beyond what a session needs. The one exception is the SSH configuration a Kiro session needs, which Cactus adds as a separate file and one `Include` line.

## Engines

| | Docker Engine | colima | Podman (Windows) | Docker Desktop |
|---|---|---|---|---|
| Licence | Apache-2.0 | MIT | Apache-2.0 | Subscription for larger organizations |
| Runs containers in | The host's kernel (Linux, WSL) | A Linux virtual machine | Its machine on WSL 2 | A Linux virtual machine |
| Reached through | The Docker socket | Its Docker context | A named pipe the Docker CLI uses | Its Docker context |

Engines describe dropped capabilities in different terms (Docker lists `ALL` dropped, Podman what it removed from its default set); the set the kernel enforces in the container is the same, and it is what the end-to-end tests check.

## Editors on each platform

| | WSL | Linux | Windows | macOS |
|---|---|---|---|---|
| VS Code | Supported: every feature tested | Supported | Supported (Podman) | Supported (colima) |
| Cursor | Experimental: attaches, installs the agent's extension, closes at stop | Experimental: the window may stay open at stop (below) | Experimental: as on Linux | Not checked yet |
| Kiro | Experimental: attaches over SSH, closes at stop | Experimental: may stay open at stop | Experimental: may stay open at stop | Not checked yet |

Where a Cursor or Kiro window stays open at stop, it is because the editor had not started its extensions in the container yet (Cursor asks you to sign in first, Kiro to trust the remote host): the closing extension never ran. That is exactly the case where the editor later reopens a finished session, so on those editors `window.restoreWindows: none` matters most.
