# Web UI and API

How the Web UI's server and the VS Code extension reach your sessions, and what keeps other programs and pages out. How to use them: [Web UI and VS Code](../ui.md).

## One server, the same code as the terminal

The Web UI and the extension are front ends to a small server on your machine (`cactus-ui`). It runs sessions with the same code as `cactus start`, and answers permission requests through the same checks and the same request log as the terminal, so nothing can be done from the browser that could not be done from the terminal. It never exposes credentials. Stopping the server stops every session it started.

## Who may call it

The server is the one listener Cactus adds, so it is guarded on several sides:

- **Loopback only, its own page only.** The API listens on `127.0.0.1`. A request with a non-local `Host`, or coming from any other page (another website, or another port on `localhost` such as a web server in a container that the editor forwarded), is refused, so no page can answer permission requests for you. The page runs only the server's own scripts and cannot be framed by another site.
- **A token with nothing to type.** Every server start writes 32 new random bytes to `~/.cactus/api-token`, readable by you only, and every call needs it. The extension and `cactus-ui --stop` send it only after the server has proved it holds the same token (it answers a random challenge with its HMAC), so whatever else may answer on the API's port is never handed it.
- **A one-time sign-in code for the browser.** The shortcut, `cactus-ui` and the extension open the page with a short-lived code in the address, which the page trades for the token and keeps for that address only. A program that merely reaches `127.0.0.1`, such as a container on Docker Desktop, colima or Podman (they can reach the host's loopback), or another user of the machine, cannot answer your requests.
- **A new address at every start.** The page is served on a port chosen at each start, apart from the API's: whatever a browser kept for an old address (a cached page, a service worker left by something else) is never used with the real server, and a browser on the API's port gets a page without scripts saying how to open the Web UI.
- **Requests are answered where you clicked.** The extension's commands that answer a permission request act on the request you clicked in its view; invoked any other way they ask you which request, so another extension cannot approve one for you.

What it does not protect against: programs running as you on the host can read the token file, as they can read your AWS SSO cache. The token keeps out containers, other users and web pages, not malware in your own account. On Linux another user can see a browser's command line, and with it the one-time code for the second before the page uses it; on a shared machine mount `/proc` with `hidepid=2`, or do not run the Web UI there.

## Builds that match the server

The Web UI is built from its sources (`npm run build`) and served as files; the extension is packaged and installed separately. Either can lag behind the server after an update, and would then simply not show what was added since, such as the choice of agents and editors. Two checks make that visible instead of silent:

- **A server older than the page.** The page names the API revision it needs; a server started before an update reports an older one, and the page asks you to restart it.
- **A page older than the server.** The built page names the revision it was made for; when the server is newer (or the build is from before the check existed), the server shows a notice at the top of the page asking to rebuild it. A rebuild is picked up without restarting the server.

The extension has no such check: reinstall it after an update ([Web UI and VS Code](../ui.md#updating)).
