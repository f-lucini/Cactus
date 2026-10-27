# Security policy

Cactus is, at this stage, a personal project, offered without any guarantee of support. Security reports are taken seriously all the same: a way around the limits Cactus sets for a coding agent is a vulnerability.

## Reporting a vulnerability

Report it privately on GitHub: the repository's **Security** tab → **Report a vulnerability**. Please include:

- what an agent, a container, a web page or another local user can do that it should not (the [security invariants](docs/design/overview.md#security-invariants) say what Cactus promises);
- the steps or a proof of concept, and the Cactus version (`git describe --tags`), platform, agent and editor.

Remove account ids, tokens and anything else of yours first, and test only on your own machine and your own AWS accounts.

## What to expect

- Reports are acknowledged on a best-effort basis, as soon as possible; how soon depends on how many arrive.
- Please keep the issue private until you have had that first acknowledgement, and then while a fix is prepared.
- If a long time passes with no reply, you may open a public issue: say that you sent a private report and are waiting for an answer, without the details of the vulnerability.

A fix is released with a **Security** section in its notes, which the Web UI's update banner and `cactus start` flag, and the GitHub advisory is published then, with credit to you unless you prefer otherwise.

Not vulnerabilities, but welcome as issues: the limits the documentation already lists (for example an allowed host as a way out, see [Network access](docs/egress.md#security), or what passes between sessions through a shared repository, an AWS resource or the agent's home, see [Sessions side by side](docs/design/container.md#sessions-side-by-side)), an agent misusing permissions you granted, and hardening ideas. A flaw in Claude Code, Codex, an editor or Docker goes to its vendor.

## Supported versions

Only the latest release gets security fixes. Update with `./install.sh --update` ([Updating](docs/updating.md)).
