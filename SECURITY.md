# Security policy

Cactus exists to keep a coding agent inside limits you set. A way around those limits is a vulnerability, and we want to hear about it privately first.

## Reporting a vulnerability

**Do not open a public issue, pull request or discussion for a vulnerability**, and keep its details out of commit messages.

Report it privately on GitHub: the repository's **Security** tab → **Report a vulnerability**. Only you and the maintainers see the report, and the fix is prepared in a private fork before anything is public.

Include what you can:

- what an agent, a container, a web page or another local user can do that it should not, and the [security invariant](PROMPT.md) it breaks;
- the steps, or a proof of concept, and the Cactus version (`git describe --tags`), platform, container engine, agent and editor;
- what you think the impact is.

Remove account ids, tokens and anything else of yours first. Test only on your own machine and your own AWS accounts.

If you reported something in public by mistake, report it privately as well: the public copy is then edited down or removed.

## What counts

A vulnerability breaks a promise the documentation makes. For example:

- host credentials or Cactus's configuration reach a container;
- a container, or what it writes (transcripts, requests, hook records), makes the host do something: run a command, follow a link out of its directory, approve a request;
- a session gets AWS permissions nobody approved, or keeps them after they were taken back;
- a container reaches a host the network allowlist refuses, outside the limits listed in [Network access](docs/egress.md#limits);
- the chat journal loses a record without a trace, or the API accepts a call without its token;
- `cactus update` installs a release whose signature does not check out.

Not vulnerabilities, but welcome as issues: the limits the documentation already lists (an allowed service as a way out, a forged journal record), an agent misusing permissions you granted, and hardening ideas. A flaw in Claude Code, Codex, an editor or Docker goes to its vendor; tell us too if Cactus should work around it.

## What happens next

| When | What |
|---|---|
| Within 7 days | We acknowledge the report and say whether it is in scope. |
| As we work on it | We agree on the severity with you and keep you posted. |
| Fix released | A release whose notes have a **Security** section: the Web UI's update banner and `cactus start` flag it as a security fix. |
| Same day | The GitHub security advisory is published, with a CVE when the impact warrants one, and credit to you unless you prefer otherwise. |

We aim to release a fix for a critical or high severity issue within 30 days, and to publish within 90 days of the report in any case, sooner if it is being exploited. Cactus is maintained by a small team: the dates are a commitment to keep you informed, not a contract.

## Supported versions

Only the latest release gets security fixes. Update with `cactus update` ([Updating](docs/updating.md)).
