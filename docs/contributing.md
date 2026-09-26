# Contributing with Cactus

How to work on Cactus with a coding agent that runs in a Cactus session. For the development setup, tests and conventions, see [Development](development.md).

## The rule

A session never runs on the Cactus it is started from. The start is refused when the workspace:

- is the Cactus checkout that runs the session (with an editable install; otherwise the directory the package is installed in), or a folder inside it such as `ui/web` or `api/`;
- contains that checkout, or the Python environment Cactus runs in.

The workspace is writable from the container. On that checkout the agent could change the code your machine runs next: the session policies, the checks, or the Web UI page that holds the API token. A git worktree inside the checkout is allowed, for example one under `.claude/worktrees/`, because the host runs nothing from it.

## Suggested setup

1. Keep one checkout as the Cactus you run, for example `~/cactus`, installed with `pip install -e '.[ui]'`.
2. Give the session a second working tree, next to it:

   ```bash
   cd ~/cactus
   git worktree add ../cactus-dev test     # or a second clone
   ```

3. Start the session on it: `cactus ../cactus-dev`, or **Start a session** in the Web UI.

## Inside the session

- **Unit tests:** create a virtual environment in the worktree, install with `pip install -e '.[dev,ui]'`, then run `pytest`. They need no Docker and no AWS. With the network allowlist, keep `egress.packages` on so that PyPI is reachable.
- **Docker-based tests:** there is no Docker in the container, so the end-to-end tests (`tests/e2e`) and the platform tests run on the host.
- **TypeScript checks:** they need Node. If the container has none, run them on the host.
- **Pushing:** the container has no git credentials of yours. Commit in the session, then push from the host, or give the session a token scoped to the repository ([Git security](git.md)).
- **The API port:** VS Code does not forward port 8420 from the container on its own, so a server started there is not seen by the Web UI's clients on the host. Do not forward it by hand.

## Trying a change on the host

The code in the worktree was written by the agent, so read it before your machine runs it:

1. Stop the session first. While it runs, the agent can still change the worktree.
2. Review the changes: `git -C ~/cactus-dev diff main`.
3. Merge them into the checkout you run, then restart the server: `cactus-ui --stop && cactus-ui`.

To run the worktree's own copy instead, install it in a separate virtual environment. From then on it is the running Cactus, so a new session cannot use it as its workspace.
