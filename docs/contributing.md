# Contributing with Cactus

Working on Cactus with an agent in a Cactus session. Setup, tests and conventions: [Development](development.md).

## Starting the session

Start it on your checkout (even the one Cactus runs from): `cactus ~/cactus`, or **Start a session** in the Web UI. The agent edits, tests and commits there as in any project.

## The risk

The workspace is writable from the container. When it is the checkout your machine runs Cactus from (`pip install -e`), or holds the Python environment Cactus runs in, the agent can change the code your machine runs next: session policies, request checks, analyses, the Web UI page that holds the API token. None of it runs during the session, but the next `cactus` command or Web UI server start runs whatever the agent left.

What limits it:

- **Read before you run.** Before the next `cactus` command, review `git -C ~/cactus status`, `git -C ~/cactus diff`, the agent's commits (`git log -p`), and anything outside git (the virtual environment, ignored files).
- **Restart the server after the review**, not before: `cactus-ui --stop && cactus-ui`. A running server keeps the code it started with.
- **Or keep them apart.** A second working tree for the session (`git worktree add ../cactus-dev test`, or a second clone) leaves the code your machine runs out of the agent's reach; merge its commits after reading them.

The git review at stop reports changes to git hooks and config in the workspace ([Git security](git.md)), not changes to the code.

## Inside the session

- **Unit tests:** a virtual environment in the workspace, `pip install -e '.[dev,ui]'`, `pytest` (no Docker, no AWS). With the allowlist, keep `egress.packages` on for PyPI. Name it differently from your machine's own (`venv-container`), or keep yours outside the checkout.
- **On the host:** the end-to-end and platform tests (no Docker in the container), and the TypeScript checks if the container has no Node.
- **Committing and pushing:** the agent commits in the session with the identity you set for it ([Git security](git.md)). The container has no git credentials of yours: push from the host, or give the session a token scoped to the repository.
- **The API port:** VS Code does not forward port 8420 from the container, so a server started there stays unseen by the host's clients. Do not forward it by hand.
