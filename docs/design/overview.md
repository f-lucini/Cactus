# How Cactus works

How Cactus is built and why, in three pages: this one, [The container, agents and editors](container.md), and [Platforms and the Web UI](platforms.md).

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

The host, your machine, holds your AWS access and makes every decision. The container gets the workspace and the session's files, nothing of yours.

## The trust model

Cactus assumes **the agent may be steered by something it reads**, so every control must hold against it.

| | Trusted with | Treated as |
|---|---|---|
| The host process | Your AWS access, the decisions | Trusted |
| You | Every approval | The only one who widens access |
| The container and all it writes | The session's credentials, the workspace | Hostile input: size-capped, checked field by field, no symbolic link followed |
| The analyses | Session data, to give advice | Untrusted readers of untrusted data: no tools, marked-off input, checked output |

Checks only warn. What cannot be set up or checked **fails closed**.

**Files, not a network API.** Host and container talk through directories, one each way, so nothing listens for the container. The only listener Cactus adds is the Web UI's, on loopback ([Platforms and the Web UI](platforms.md#the-web-ui-server)).

## AWS access

```
the role's policy (ceiling and permissions boundary)  ∩  SCPs, resource policies
  └─ session policy (per session and profile)
       └─ grants you approved (added to the session policy)
```

- **Why a dedicated role.** IAM Identity Center hands out a permission set's credentials as they are, with no way to pass a session policy, while AWS accepts one when a role is assumed. So Cactus assumes a dedicated role from your sign-in, with the session's policy. The agent also gets its own CloudTrail identity, separate from yours and easy to audit.
- **The ceiling is also the permissions boundary**, so your right to add an inline deny to the role, which revokes sessions, can only take access away.
- **No hopping.** The role denies `sts:AssumeRole*`, its own included. Other denies belong to the session, sized to fit the STS limit of 2048 characters.
- **Who ran it** is the STS source identity on every CloudTrail event. The session cannot change it, and the role trusts only the caller's own name.
- **Checks use your credentials** on the host, never the session's. A profile that can escalate raises the guard to `medium`.

### Permission requests

Requests and answers are files, and the container can only read the answers. Requests are size-limited, stripped of control characters and shown as data. A grant is an `Allow` in the session policy, applied by assuming the role again, so it cannot exceed the ceiling or lift a deny. Access Analyzer and the AI review are advice.

### Taking access back

A removed grant or a revoked session is left out of the next credentials. Copies already issued would last up to an hour, so Cactus also denies that session's older credentials on the role (`aws:TokenIssueTime`), at once. The deny names only that session and expires with it.

## The journal

The container can write the agent's transcript, so the host keeps its own copy, never mounted.

- **A hook before every call.** Agents write a tool call to the transcript before its hook runs, and hook every prompt. The managed hook, `cactus-record`, waits until the host has copied that far, so every command is on your machine before it runs. A timed-out hook or a full journal refuses the call.
- **Checked as it grows.** The host copies new lines about once a second and records a file that shrank or changed, with what it lost.
- **Why not a read-only file.** Tools run as the agent's user and can write what it can. Append-only files need a capability and a file system not every platform has.
- **A change is evidence, not an alarm.** Agents shorten their history for ordinary reasons, so the analysis judges what was lost.

Limit: a record forged in the hook's directory looks real. The agent can add to the record, not remove from it.

## The analyses

The report, the review of a request and live monitoring run only when you turn them on, and the model **cannot act**:

- **The analysis sandbox**: a throw-away, read-only container with no capabilities, only the prompt mounted, optionally limited to the model's API (`egress.analysis`). It runs the CLI of the agent whose login the sessions share: Claude with its tools removed by one switch, or Codex with each tool turned off by name, pinned to the version that list was checked against.
- **Amazon Nova on Bedrock**: one call without tools from the host, with a profile no container sees.

Session data is wrapped in random markers, instructions in it are reported and never followed, and the answer is checked against a schema. Cactus, not the model, finds high-impact actions, denied access and identity conflicts, with the identity from CloudTrail. Monitoring skips quiet windows, and the final report reuses earlier verdicts.

## The budget

A budget is counted on the host, like everything else that decides something. Tokens come from the journal's copy of the transcripts, not from the agent's own files, which the container could rewrite; no model is involved. The AWS spend cannot be read from any log in time (billing data comes hours later), so it is built from CloudTrail. The resources agents start most are priced deterministically: the event names what was created and when it ended, and the AWS Price List gives its on-demand price, on a host profile that may call it (the agent's credentials are never used for it), or for EC2 without one from the public data AWS's pricing pages load. What that does not cover is estimated by live monitoring's model in the review it already makes of each window, which also checks what the host priced; the model gets no tool and no web access, since it reads session data an agent may have written to steer it. Commitments that spend a lot at once (reservations, Savings Plans, Shield Advanced, domains) are flagged deterministically, whatever the budget. Over a limit, Cactus notifies you and offers what fits; it acts on its own only with `budget.enforce`, which you set beforehand, and then only as you could: stopping the session, or revoking its AWS credentials. The agent is told its budget in its managed instructions and can read what is left in a read-only file, so it can stay within it; it cannot change the count.

## The help assistant

The Web UI's assistant answers questions about Cactus on the analyses' engine and their cheapest model (Claude Haiku or Codex at low effort in the analysis sandbox, or Nova Micro on Bedrock), with no tools. Its read-only access to the documentation is what the host puts in its prompt: the pages' index and the few sections a keyword search finds for the question, a few thousand tokens instead of the whole guide. It is sent the question and the last turns of the conversation, never session data. Its guardrails are in its system prompt (Cactus only, from the documentation only, never how to get around a control), the question and the documentation are wrapped as data like the analyses' evidence, and the host keeps only the sources that exist and only links into the documentation.
