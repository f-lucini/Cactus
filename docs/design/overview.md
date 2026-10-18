# How Cactus works

What happens inside, and why it is built this way: the parts the user guide does not explain.

**What Cactus is for, today.** It gives each developer control over their own sessions: which AWS access the agent gets, what it may ask for, what it can reach, what it may spend. It does not enforce policies centrally for an organization, neither in AWS nor in the agents' configuration: your organization's guardrails (SCPs, permission sets, the agents' managed settings) stay where they are, and Cactus works alongside them, not instead of them.

**Keep it stupid simple, but secure.** Every choice below follows that rule. Host and container talk through files in two directories, not a service, and the only listener Cactus adds is the Web UI's, on loopback. The host decides, everything the container writes is hostile input, and what cannot be set up or checked fails closed.

Three pages: this one, about AWS access and the session's records, [The container and the platforms](container.md), and [How remote sessions work](remote.md).

## Security invariants

What Cactus promises, whatever the agent, editor or platform. A change that breaks one of them is a bug, and a way around one is a vulnerability ([SECURITY.md](../../SECURITY.md)).

- **Your credentials and configuration stay on the host.** Your `~/.aws`, the SSO token cache and Cactus's configuration are never mounted or copied into a container. The agents' logins are shared between workspaces by copying, and with Kiro, Kiro's own login (its token and the client registration it names, nothing else of the cache), because Kiro's AI runs in the container: it is scoped to Kiro, not to AWS accounts.
- **Only session profiles, each with its policy, fail-closed.** The container sees only the session's profiles, each narrowed by a session policy resolved on the host; a profile whose policy cannot be resolved gets no credentials. Credentials exist only while the session runs.
- **The host decides, you approve.** Session policies are decided on the host; the container can only ask for a change, and only you approve it. Checks and reviews advise; the one decision Cactus takes for you is the one you set beforehand, `budget.enforce`.
- **Everything the container writes is hostile input.** The paths it shares with the host are the workspace, its own agent home, Kiro's login directory (with Kiro), the request directory and the journal's record directory. The host reads them without following symbolic links and with sizes capped.
- **The record comes first.** The analyses read the host's journal of the chat, never the agent's own transcript, and every prompt and tool call runs only once the host holds its record.
- **The container cannot change its own confinement.** `.devcontainer/`, `.git/config` and `.git/hooks` are read-only; what git also reads and the container can create (`commondir`, `config.worktree`) is reviewed at stop and at every check of live monitoring. No Docker socket, gpg-agent or X11 socket; git uses neither your git credentials nor an SSH agent the editor forwards, only the tokens you name. Nor can another session's container change it: workspaces that nest never run at the same time.
- **The agent's credentials are never Cactus's.** Revocation, pricing and the analyses use your profiles or the analysis profile, never the session's.
- **Model calls on session data only in the sandbox, only when enabled.** The report, the review of a request and live monitoring run in the analysis sandbox or as one tool-less Bedrock call, and only when you turned them on. The help assistant runs the same way and is sent no session data.
- **No hopping, no self-escalation.** The role always denies `sts:AssumeRole*` and changes to itself. The session policy repeats the AssumeRole deny unless the policy simulator shows that the role already denies it; a session whose role and policy both allow IAM escalation gets a deny on changing its own role, whatever the guard level.

## AWS access

```
the role's policy (ceiling and permissions boundary)  ∩  SCPs, resource policies
  └─ session policy (per session and profile)
       └─ grants you approved (added to the session policy)
```

### Why a dedicated role

A session policy narrows credentials only when they are issued by `AssumeRole`. IAM Identity Center hands out a permission set's credentials as they are, with no way to pass one. So Cactus assumes a dedicated role from your sign-in, with the session's policy, and the agent gets a CloudTrail identity of its own, separate from yours. The role denies `sts:AssumeRole*`, its own included, so a session cannot hop to another role; the other denies (the escalation guard) belong to the session policy, sized to fit its 2,048-character limit.

### Your user name on the agent's role

The session name in CloudTrail (`session-<session id>`) is chosen by whoever calls `AssumeRole`, so it proves nothing. Who started a session comes from the **source identity**: Cactus passes your user name to `AssumeRole`, STS stamps it on every event of the session, and it cannot be changed afterwards, not even by a further role assumption.

The role's trust policy decides who may set it. By default it allows a source identity only when it equals the caller's own user name: an Identity Center session's `aws:userid` ends with `:<user name>`, and the trust policy compares it with `${sts:SourceIdentity}`, so a session cannot claim to be someone else. `sts:SetSourceIdentity` sits in a statement of its own, because the `sts:RoleSessionName` key the other statement checks is not present when AWS authorizes it. Without a source identity, the report falls back to the `AssumeRole` event that issued the session's keys; `require_source_identity` refuses such sessions altogether.

### The ceiling is also the permissions boundary

Revoking a session needs the right to add an inline policy to the role (`iam:PutRolePolicy`), and that right could also be used to add an `Allow`. The role's ceiling is therefore also its permissions boundary, and the deny against hopping is a managed policy `PutRolePolicy` cannot replace: whatever inline policy is added, it can only take access away.

### How credentials reach the container

One `credential_process` entry per profile, in a session directory mounted read-only as the container's `~/.aws`, with a config that lists only the session's profiles: no HTTP server, no token to steal, no `~/.aws/credentials`. The process is part of the standard credential chain of the AWS CLI v2 and current SDKs, so Terraform, CDK and SDK-based MCP servers work inside the container; tools that need a static credentials file do not, by design.

Role chaining caps credentials at one hour, so the host renews them every 45 minutes, writing each file atomically. Half an hour before the SSO sign-in behind a profile ends, the terminal and the Web UI say which `aws sso login` to run; a new sign-in is noticed within half a minute and the credentials renewed at once.

### How the agent asks for permissions

`cactus-perm`, in the container, writes the request as a file in the session's request directory, the only one it can write; the host reads it with size limits, strips control characters, shows it to you as data and writes the answer where the container can only read. A granted statement becomes an `Allow` in the profile's inline session policy, applied by assuming the role again with it: new credentials at once, never beyond the ceiling and never past a deny. Access Analyzer and the AI review are advice shown next to it.

### Taking access back

STS credentials cannot be cancelled: a copy already issued stays valid until it expires, up to an hour. Removing a grant or revoking a session therefore does two things: the next credentials leave it out, and Cactus adds a deny to the role, with your credentials, for that session's credentials issued before now (`aws:TokenIssueTime`, scoped to the session by `aws:userid`). The deny names only that session and is removed once its credentials have expired.

### Without the cactus role

With `/n`, Cactus makes the AssumeRole a `role_arn` profile would make (from its `source_profile`, or from `@SOURCE`, the profile's account then naming the role's ARN) and adds the session policy. Its own IAM calls on that role, revoking and the checks before the start, run on the host as the same role assumed without the session policy; the container never sees those credentials. Revocation writes the same `CactusRevokedSessions` inline policy as on a cactus role. Nothing caps the session but that role's policy, which is why a deployed role stays the recommendation.

## The journal

The container can write the agent's transcript, so the host keeps its own copy, never mounted.

- **A hook before every call.** Agents write a tool call to the transcript before its hook runs, and hook every prompt. The managed hook, `cactus-record`, waits until the host has copied that far, so every command is on your machine before it runs. A timed-out hook or a full journal refuses the call.
- **Checked as it grows.** The host copies new lines about once a second and records a file that shrank or changed, with what it lost (`journal/hidden/`); `events.jsonl` holds the hooks' records and the changes.
- **Why not a read-only file.** Tools run as the agent's user and can write what it can. Append-only files need a capability and a file system not every platform has.

Limits: the hook runs as the agent's user, so a record forged in its directory looks real (the agent can add to the record, not remove from it); a process that kills `cactus-record` while it waits lets the call through, and it reaches the journal with the transcript a second later, marked as unrecorded by the hook; Codex's hosted tools (web search) run at OpenAI and appear only in the transcript.

## The analyses

The report, the review of a request and live monitoring run only when you turn them on, and the model **cannot act**:

- **The analysis sandbox**: a throw-away, read-only container with no capabilities, only the prompt mounted, optionally limited to the model's API (`egress.analysis`). It runs the sessions' agent CLI, signed in as they are: their shared login, or on Bedrock the agent profile's temporary credentials, which every session container already gets. Claude has its tools removed by one switch, Codex each tool turned off by name, pinned to the version that list was checked against. Which engine runs the analyses and how the agent signs in are separate choices.
- **Amazon Nova on Bedrock**: one call without tools from the host, with a profile no container sees.

Session data is wrapped in markers made of a random value (a copy planted in the data is removed, and raises an alert), instructions in it are reported and never followed, and the answer must match a fixed schema. Cactus, not the model, finds high-impact actions, denied access and identity conflicts. Monitoring skips quiet windows, and the final report reuses earlier verdicts.

The report is one Markdown file, `report.md`: the record, readable anywhere. The Web UI reads that same file back into a page to scan (verdict, counts, what to review, sections, filterable tables) instead of keeping a second, structured copy that could disagree with it; a report it cannot fully read is still shown, section by section. The text the container wrote stays escaped and is only ever rendered as text.

## The budget

Counted on the host, like everything that decides something. Tokens come from the journal's copy of the transcripts, not from the agent's own files, which the container could rewrite. The AWS spend cannot be read from any log in time (AWS's billing data comes hours later), so it is built from CloudTrail:

| Priced by the host | Started by | Ended by |
|---|---|---|
| EC2 instances (Linux, shared tenancy) | `RunInstances`, `StartInstances` | `StopInstances`, `TerminateInstances` |
| EBS volumes, NAT gateways, public IPv4 addresses, interface endpoints, load balancers | `CreateVolume`, `CreateNatGateway`, `AllocateAddress`, `CreateVpcEndpoint`, `CreateLoadBalancer` | The matching `Delete…` or `Release…` |
| RDS, DocumentDB, Neptune, ElastiCache, Redshift, OpenSearch, EKS control planes | `CreateDBInstance`, `CreateCacheCluster`, `CreateCluster`, `CreateDomain`… | The matching stop, pause or delete |
| KMS keys, Secrets Manager secrets, Route 53 hosted zones (monthly fee, per hour) | `CreateKey`, `CreateSecret`, `CreateHostedZone` | `ScheduleKeyDeletion`, `DeleteSecret`, `DeleteHostedZone` |

The on-demand price comes from the AWS Price List on a host profile that may call it (the agent's credentials are never used for it), or for EC2 from the public data AWS's pricing pages load. A resource the session did not create, and every other call, is estimated by live monitoring's model in the review it already makes, with no tool and no web access. Costly commitments are flagged deterministically, whatever the budget. Cactus acts on its own only with `budget.enforce`, and then only as you could: stopping the session or revoking its AWS credentials.

## The Web UI and its tokens

The Web UI and the VS Code extension are front ends to `cactus-ui`, which runs sessions with the same code as `cactus start`. It is the one listener Cactus adds, on `127.0.0.1` only, and a container can reach that address on some engines (Docker Desktop, colima), so every call needs a token:

- **The API token**: 32 random bytes written to `~/.cactus/api-token` at every server start, readable by you only. The extension and `cactus-ui --stop` send it only after the server proves it holds it, with an HMAC challenge, so a program posing as the server on that port never gets it.
- **A one-time sign-in code for the browser.** A page cannot read your files, so the launcher opens it with a code in the address (`#/?login=…`, after the `#`, so it is never sent in a request line). It is valid once, for five minutes, and traded for the token, which the page keeps in that origin's local storage: not a cookie, which the browser would also send to every other port on `127.0.0.1`.
- **A new page address at every start**, apart from the API's, so a page or service worker another program left on an earlier address never sees the token.
- **Its own page only.** The server refuses a non-local `Host` and calls from any other origin, even one the editor forwarded from a container; the page runs only its own scripts and cannot be framed.

Not covered: programs running as you can read the token, as they can your SSO cache. On a shared Linux machine another user can glimpse the one-time code on a browser's command line: mount `/proc` with `hidepid=2`, or do not run the Web UI there.

## Updates

Knowing that a release exists and installing it are kept apart, so that the first can run on its own and the second never does.

- **The check** is one anonymous request to GitHub's API a day, from the Web UI's server or in the background of `cactus start`: no version or identifier is sent, and nothing waits for the answer. The answer is untrusted: reduced to plain text, its links rebuilt from the repository and the tag. It is cached in `~/.cactus`, so the terminal and the page read it without a network call. Turned off with `update_check: false`.
- **The update** is `cactus update`, run by you. A release is a git tag signed with an SSH key, and the keys that may sign are listed in the repository, in `.github/release-signers`. The list that counts is the one of the version you already have, read from your checkout before anything changes: whoever could alter the repository or its tags could alter that list in the new version too. So trust goes from release to release, starting with the clone you reviewed. A key change is announced by a release signed with the old key.
- **Nothing is replaced under a running session** (the package is installed in editable mode, so the files are the code), and a checkout with local changes is left alone. The update moves your branch forward to the tag, never rewrites it, and the Web UI's dependencies are installed from the lock file (`npm ci`).
- **Security fixes** are releases like the others, marked by a `Security` section in their notes, which the banner and the terminal show as such; vulnerabilities are reported privately first ([SECURITY.md](../../SECURITY.md)).

## The help assistant

The Web UI's assistant answers on the analyses' engine and their cheapest model, with no tools. What it knows of the documentation is what the host puts in its prompt: the pages' index and the few sections a keyword search finds for the question, a few thousand tokens instead of the whole guide. It is sent the question and the last turns, never session data; the question and the documentation are wrapped as data, and the host keeps only the sources and links that exist.

## What Cactus does not do

Choices, not gaps: each would make Cactus bigger or take a decision away from you.

- **Nothing runs in AWS for it**: no Lambda, no CloudWatch pipeline, no IAM Roles Anywhere. The optional Athena table only reads logs your organization already keeps. A remote session's instance is the session's host moved to an account you chose, started and terminated with the session; nothing runs there between sessions.
- **No proxy that re-signs AWS requests**: the session policy, applied by STS, is the limit.
- **No listener on the network**: the Web UI's server listens on `127.0.0.1` only, and the one listener a container reaches is its own session's egress proxy, on the session's internal network.
- **No automatic update**: Cactus says a release exists; you install it with `cactus update`.
- **No decision on your behalf**: checks and reviews advise, you answer. The exception is the one you make beforehand, `budget.enforce`.
- **No wall between sessions beyond their containers**: what one session pushes, writes to AWS or leaves in the agent's home reaches another through the server, the resource or the next start. Cactus lists and flags it ([Sessions side by side](container.md#sessions-side-by-side)); it refuses only workspaces that nest.
