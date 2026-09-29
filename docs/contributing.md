# Contributing with Cactus

How to work on Cactus with a coding agent that runs in a Cactus session. For the development setup, tests and conventions, see [Development](development.md).

## Starting the session

Start it on the checkout you work in, the one Cactus runs from included: `cactus ~/cactus`, or **Start a session** in the Web UI. The agent edits, tests and commits there like in any other project.

## The risk

The workspace is writable from the container. When it is the checkout your machine runs Cactus from (an editable install, `pip install -e`), or it contains the Python environment Cactus runs in, the agent can change the code your machine runs next: the session policies, the checks on permission requests, the analyses, or the Web UI page that holds the API token. Nothing of that runs while the session is up, but the next `cactus` command, or the next start of the Web UI server, runs whatever the agent left.

What limits it:

- **Read before you run.** Before the next `cactus` command, review what changed: `git -C ~/cactus status` and `git -C ~/cactus diff`, the commits the agent made included (`git log -p`), and anything outside git (the virtual environment, ignored files).
- **Restart the server after the review**, not before: `cactus-ui --stop && cactus-ui`. A running server keeps the code it started with.
- **Or keep them apart.** A second working tree for the session (`git worktree add ../cactus-dev test`, or a second clone) leaves the code your machine runs out of the agent's reach; merge its commits after reading them.

The git review at stop reports changes to git hooks and config in the workspace ([Git security](git.md)), not changes to the code.

## Inside the session

- **Unit tests:** create a virtual environment in the workspace, install with `pip install -e '.[dev,ui]'`, then run `pytest`. They need no Docker and no AWS. With the network allowlist, keep `egress.packages` on so that PyPI is reachable. A virtual environment made in the container is not the one your machine runs Cactus from: give it another name than your own (`venv-container`), or keep your own outside the checkout.
- **Docker-based tests:** there is no Docker in the container, so the end-to-end tests (`tests/e2e`) and the platform tests run on the host.
- **TypeScript checks:** they need Node. If the container has none, run them on the host.
- **Committing and pushing:** the agent commits in the session with the identity you set for it ([Git security](git.md)). The container has no git credentials of yours: push from the host, or give the session a token scoped to the repository.
- **The API port:** VS Code does not forward port 8420 from the container on its own, so a server started there is not seen by the Web UI's clients on the host. Do not forward it by hand.
