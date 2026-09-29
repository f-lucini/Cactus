# How Cactus works

How Cactus is put together and why, beyond what the user guide says. Three pages: this one (the parts, the trust model, AWS access, the journal and the analyses), [The container, agents and editors](container.md), and [Platforms and the Web UI](platforms.md).

## The parts

```
your machine (the host)                                      container engine
────────────────────────────────────────────                 ─────────────────────────────────────────
cactus start, or the Web UI's server                         session container (tools image)
  ├─ your AWS profiles, SSO login, config: never leave         ├─ workspace (read-write)
  ├─ assumes the role, writes 1-hour credentials ────────────▶ ├─ ~/.aws: session profiles (read-only)
  ├─ writes the agents' managed configuration ───────────────▶ ├─ managed rules and hooks (read-only)
  ├─ answers permission requests ◀──── two directories ─────▶ ├─ cactus-perm
  └─ copies the chat, answers the hooks ◀── two directories ─▶ └─ cactus-record, the agents' hook
                                                             egress proxy (allowlist only)
your editor attaches to the container                        analysis sandbox (only when an analysis runs)
```

The host process holds your AWS access and makes every decision; the container gets the workspace and files made for the session, nothing of yours.

## The trust model

Cactus assumes **the agent may be steered by something it reads**, so every control must hold when the agent works against you.

| | Trusted with | Treated as |
|---|---|---|
| The host process | Your AWS access, the decisions | Trusted |
| You | Every approval | The only one who widens access |
| The container and all it writes | The session's credentials, the workspace | Hostile input: size-capped, checked field by field, no symbolic link followed |
| The analyses | Session data, to give advice | Untrusted readers of untrusted data: no tools, delimited input, validated output |

Rules that follow: your configuration and credentials never reach the container; only you widen access, and checks only warn; anything that cannot be set up or checked **fails closed**; model calls on session data are opt-in.

**Files, not a network API.** Host and container talk through directories: one the container writes, one it only reads. Nothing listens for the container, so there is nothing to reach or authenticate, and it works the same on every engine and platform. The only listener Cactus adds is the Web UI's, on loopback ([Platforms and the Web UI](platforms.md#the-web-ui-server)).

## AWS access

```
the role's policy (ceiling and permissions boundary)  ∩  SCPs, resource policies
  └─ session policy (per session and profile)
       └─ grants you approved (added to the session policy)
```

- **Why a role.** A session policy can only be passed when a role is assumed; SSO credentials cannot be narrowed per session. The role also gives the agent an identity of its own in CloudTrail.
- **The ceiling is also the boundary**, so the IAM rights your permission set uses to revoke sessions (an inline deny on the role) can only take access away.
- **No hopping.** The role denies `sts:AssumeRole*`, its own included; every other deny belongs to the session, sized to fit STS's 2048-character inline limit.
- **Who ran it** is the STS source identity, which the session cannot change and CloudTrail stamps on every event; the role's trust accepts only the caller's own name.
- **Checks use your credentials**, never the session's: policy lookups and the escalation check (which raises the guard to `medium` for a profile that can escalate) run on the host.

### Permission requests

A request is a file; the answer is a file the container can only read. Requests are size-limited, stripped of control characters and shown as data. A grant is an `Allow` in the session policy, applied by assuming the role again: it cannot exceed the ceiling or lift a deny. Access Analyzer and the AI review are advice.

### Taking access back

A removed grant or a revoked session is left out of the next credentials, but copies already issued would stay valid for up to an hour. So Cactus also adds a deny to the role for that session's credentials issued before now (`aws:TokenIssueTime`): old copies stop working at once, in AWS. The entry names only that session and expires with it.

## The journal

The agent's transcript lives where the container can write, so the host keeps its own copy, never mounted.

- **A hook before every call.** Agents write a tool call to the transcript before their pre-tool hook, and hook every prompt. The managed hook, `cactus-record`, waits until the host has copied the transcript up to that point: every command is on your machine before it runs. A timed-out hook or a full journal refuses the call.
- **Copies and checks as it grows.** The host copies what is appended about once a second and never reads it back from the container; the copy is compared with the container's file continuously, and a file that shrank or changed is recorded with what it lost.
- **Why not a read-only file.** Tools run as the agent's user and can write whatever it can; append-only files need a capability and a file system not available on every platform.
- **A change is evidence, not an alarm.** Agents compact their history for ordinary reasons; the analysis judges what a change took away.

Limit: a record the agent forges in the hook's directory cannot be told from a real one. It can add to the record, not remove from it.

## The analyses

The report, the review of a request and live monitoring run only when you turn them on, in one of two places, and the model **cannot act**:

- **The analysis sandbox**: a throw-away container, read-only, no capabilities, only the prompt mounted, optionally confined to the model's API (`egress.analysis`). It runs the CLI of the agent whose login the sessions share: Claude with its tools removed by one switch, or Codex with each tool turned off by name and its version pinned to the list it was checked against.
- **Amazon Nova on Bedrock**: one tool-less call from the host, with a profile that never reaches a container.

Session data is wrapped in random delimiters, instructions found in it are reported, never followed, and the answer is checked against a schema. The key findings (high-impact actions, access denied, an identity conflict) are computed by Cactus, not the model, and the identity comes from CloudTrail, not the session's name. Monitoring skips windows with nothing new, and the final report reuses verdicts already given.
