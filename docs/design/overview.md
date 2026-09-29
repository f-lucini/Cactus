# How Cactus works

This section explains how Cactus is put together and why: the parts of a session, what each one is trusted with, and the choices behind them. It describes behaviour, not code; the user guide ([Getting started](../getting-started.md) and the feature pages) says how to use each part.

**Pages in this section**

- How Cactus works (this page): the parts, a session's life, the trust model
- [AWS access](aws-access.md): the role, session policies, renewal, requests and revocation
- [The container](container.md): what the agent's container sees, and what it cannot touch
- [Agents and editors](agents-and-editors.md): how each agent is configured and signed in, how each editor attaches
- [The journal and the analyses](journal-and-analysis.md): the host's record of the chat, reports and live monitoring
- [Platforms and engines](platforms.md): what differs between WSL, Linux, Windows and macOS, and between engines and editors
- [Web UI and API](web-ui.md): the local server, its token and its browser guards

## The parts

```
your machine (the host)                                         container engine
──────────────────────────────────────────────                  ──────────────────────────────────────────
cactus (terminal) or the Web UI server                          session container (tools image)
  ├─ your AWS profiles, SSO login, config: never leave           ├─ the workspace (read-write)
  ├─ assumes the role, writes short-lived credentials ─────────▶ ├─ ~/.aws: the session's credentials (read-only)
  ├─ writes the agent's managed configuration ─────────────────▶ ├─ managed instructions, hooks (read-only)
  ├─ answers permission requests ◀────── two directories ──────▶ ├─ cactus-perm
  ├─ copies the chat, answers the hooks ◀── two directories ───▶ ├─ cactus-record (the agents' hook)
  └─ decides and applies everything                              └─ Claude Code and/or Codex, in the editor's server
                                                                egress proxy (only with egress: allowlist)
your editor (VS Code, Cursor, Kiro) attaches to the container   analysis sandbox (only when an analysis runs)
```

- **The host process** is `cactus start` in a terminal, or the Web UI's server for sessions started from the browser or the extension. It is the only part that holds your AWS access, and it makes every decision: which role, which policy, what a request gets, when credentials are renewed and when the session ends.
- **The session container** runs the agent. It is built from a tools image made once on your machine, so a session starts with nothing to download. It gets the workspace, the session's own files and nothing else of yours.
- **The editor** runs on your machine and attaches to the container: VS Code and Cursor through their Dev Containers extension, Kiro over SSH. What you type goes to the agent's extension, which runs inside the container.
- **The egress proxy** is a second, small container, present only when the session's network is limited to an allowlist.
- **The analysis sandbox** is a throw-away container (or a single call to Amazon Bedrock) that runs only when you turned the report, the review of requests or live monitoring on.

## A session's life

1. **Start.** Cactus checks the workspace (not your home or a directory with your credentials), resolves every profile's session policy, and shows you the table of accounts, roles and policies before anything is assumed. A profile whose policy cannot be resolved gets no credentials: the start stops.
2. **Credentials.** For each AWS profile it assumes the role with the session policy, and writes the temporary credentials where the container reads them. It renews them before they expire, for as long as the session runs.
3. **The container.** Cactus writes the container's configuration itself (the mounts, the capabilities it drops, the agent's managed files) and opens the editor on it. The container cannot change that configuration.
4. **Work.** The agent works with what the session allows. When it needs more, it writes a request; you answer on the terminal or in the Web UI, and a grant is applied by renewing the credentials with a wider session policy, never beyond the role.
5. **Record.** Every prompt and every tool call is recorded on the host before it runs, and the transcripts are copied as they grow.
6. **Stop.** Credentials are deleted and taken back in AWS if you asked, the container and its network are removed, the editor's window is closed, and the git state the host would run is compared with the start.
7. **Afterwards.** A report can compare what you asked for with what CloudTrail shows the session did.

## The trust model

Cactus assumes that **the agent may be steered by something it reads** (a file, a web page, a command's output), so every control has to hold even when the agent works against you.

| | Trusted with | Treated as |
|---|---|---|
| The host process | Your AWS access, the decisions | Trusted |
| You | Every approval | The only one who can widen access |
| The container, and everything it writes | The session's credentials, the workspace | Hostile input: requests, hook records and transcripts are size-capped, checked field by field, never followed through a symbolic link |
| The analyses | Session data, to give advice | Untrusted readers of untrusted data: no tools, delimited input, validated output |

Four rules follow from it, and every page of this section applies them:

- **Your configuration and credentials never reach the container.** It gets short-lived credentials made for the session, and copies of what it needs, never your files.
- **Decisions are made on the host, and only you widen access.** The container can ask; it cannot grant, and no check or review approves or denies on its own: the tool warns, you decide.
- **Fail closed.** When something cannot be set up or checked (a policy, the network allowlist, the hook's record), the thing it protects does not happen, rather than happening unprotected.
- **Model calls on session data are opt-in.** They run only when you enabled them, and only in the sandbox or as a single tool-less call.

## Why files and not a network API

The container and the host talk through directories: one the container writes (requests, hook records), one it only reads (answers). Nothing listens on a port for the container, so there is nothing to reach from inside, nothing to authenticate, and it works the same with every container engine and on every platform. The only listener Cactus adds is the Web UI's server, on your machine's loopback, with its own token ([Web UI and API](web-ui.md)).

## Keeping it simple

Cactus adds no service of its own in AWS beyond an IAM role (and, for reports, an optional Athena table), no daemon on your machine beyond the optional Web UI, and no dependency without a need for it. Platform differences are kept in one place in the code, so the same session behaves the same on every platform ([Platforms and engines](platforms.md)).
