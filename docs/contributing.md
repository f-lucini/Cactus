# Contributing with Cactus

Working on Cactus with an agent in a Cactus session. Setup, tests and conventions: [Development](development.md).

## Starting the session

Start it on your checkout, even the one Cactus runs from: `cactus ~/cactus`, or **Start a session** in the Web UI. The agent edits, tests and commits there as in any project.

## The risk

The container can write the workspace. If that is the checkout your machine runs Cactus from (`pip install -e`), or it holds Cactus's Python environment, the agent can change the code your machine runs next: session policies, request checks, analyses, the Web UI page that holds the API token. None of it runs during the session, but the next `cactus` command or Web UI server start runs whatever the agent left.

What limits it:

- **Read before you run.** Before the next `cactus` command, review `git -C ~/cactus status`, `git -C ~/cactus diff`, the agent's commits (`git log -p`) and what git does not track: the virtual environment, ignored files.
- **Restart the server after the review**, not before: `cactus-ui --stop && cactus-ui`. A running server keeps the code it started with.
- **Or keep them apart.** A second working tree (`git worktree add ../cactus-dev test`) or clone for the session keeps the code your machine runs out of the agent's reach. Merge its commits after reading them.

The git review at stop reports changes to git hooks and config ([Git security](git.md)), not to the code.

## Inside the session

- **Unit tests:** a virtual environment in the workspace, `pip install -e '.[dev,ui]'`, `pytest`. No Docker or AWS needed. Name it differently from your machine's (`venv-container`), or keep yours outside the checkout. With the allowlist, keep `egress.packages` on for PyPI.
- **On the host:** the end-to-end and platform tests, as the container has no Docker, and the TypeScript checks if it has no Node.
- **Committing and pushing:** the agent commits with the identity you set for it ([Git security](git.md)). The container has none of your git credentials: push from the host, or give the session a token scoped to the repository.
- **The API port:** VS Code does not forward port 8420 from the container, so the host's clients cannot see a server started there. Do not forward it by hand.
