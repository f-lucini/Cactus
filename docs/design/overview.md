# How Cactus works

What happens inside, and why it is built this way.

- **What it is for.** Each developer controls their own sessions: the agent's AWS access, what it may ask for, reach and spend. Cactus enforces no policy centrally, in AWS or in the agents' configuration: your organization's guardrails (SCPs, permission sets, managed settings) stay, and Cactus works alongside them.
- **Simple, but secure.** Host and container talk through files in two directories, not a service; the only listener added is the Web UI's, on loopback. The host decides, everything the container writes is hostile input, and what cannot be set up or checked fails closed.

See also [The container and the platforms](container.md) and [How remote sessions work](remote.md).

## Security invariants

What Cactus promises, whatever the agent, editor or platform. A change that breaks one is a bug. A way around one is a vulnerability ([SECURITY.md](../../SECURITY.md)).

- **Your credentials and configuration stay on the host.** Your `~/.aws`, the SSO token cache and Cactus's configuration are never mounted or copied into a container. Exceptions, shared by copying: the agents' logins, and Kiro's own login (its token and the client registration it names, nothing else of the cache), because Kiro's AI runs in the container. That login is scoped to Kiro, not to AWS accounts. The editor attaches over SSH and forwards nothing. Not covered: with `attach: dev-container`, what VS Code's and Cursor's Dev Containers forward from the running editor, its SSH agent and credential helpers ([a known limit of that way](container.md#editors)), which the start lists.
- **Only session profiles, each with its policy, fail-closed.** Each profile the container sees is narrowed by a session policy resolved on the host, or gets no credentials. Credentials exist only while the session runs.
- **The host decides, you approve.** The container can only ask for a policy change, and only you approve it. Checks and reviews advise. The one decision Cactus takes for you is the one you set beforehand, `budget.enforce`.
- **Everything the container writes is hostile input.** It shares with the host the workspace, its agent home, Kiro's login directory (with Kiro), the request directory and the journal's record directory. The host reads them without following symbolic links, with sizes capped.
- **The record comes first.** The analyses read the host's journal, never the agent's transcript, and every prompt and tool call runs only once the host holds its record.
- **The container cannot change its own confinement.** `.devcontainer/`, `.git/config` and `.git/hooks` are read-only. `commondir` and `config.worktree`, which git also reads and the container can create, are reviewed at stop and at every check of live monitoring. `.git` is a mount point, so it cannot be moved aside. No Docker socket or gpg-agent, and no display: `DISPLAY` and `WAYLAND_DISPLAY` lead nowhere. Git uses only the tokens you name, never your git credentials or an SSH agent the editor forwards; with Dev Containers, other programs can still reach what it forwards. Nested workspaces never run together, so no other session's container can change it either.
- **The agent's credentials are never Cactus's.** Revocation, pricing and the analyses use your profiles or the analysis profile.
- **Model calls on session data only in the sandbox, only when enabled.** The report, the review of a request and live monitoring run in the analysis sandbox or as one tool-less Bedrock call, only when you turned them on. The help assistant runs the same way and gets no session data.
- **No hopping, no self-escalation.** The role always denies `sts:AssumeRole*`, `sts:AssumeRoot` and changes to itself or its managed policies (a new policy version). The session policy repeats the AssumeRole deny, unless the policy simulator shows the role already denies assuming any role, not just itself (the shipped template does). A session whose role and policy both allow IAM escalation gets a deny on changing its own role, whatever the guard level, as does one given a grant that allows such changes.

## AWS access

```
the role's policy (ceiling and permissions boundary)  ∩  SCPs, resource policies
  └─ session policy (per session and profile)
       └─ grants you approved (added to the session policy)
```

### Why a dedicated role

A session policy narrows only credentials that `AssumeRole` issues, and IAM Identity Center hands out a permission set's credentials with no way to pass one. So Cactus assumes a dedicated role from your sign-in, with the session's policy, and the agent gets a CloudTrail identity separate from yours. The role denies `sts:AssumeRole*`, its own included, so a session cannot hop. The escalation guard's other denies sit in the session policy, sized to fit its 2,048-character limit.

At start, Cactus asks IAM's policy simulator whether the role already denies `sts:AssumeRole*`, on itself and on a role in another account, and changes to itself and its deny policy. If it does, the session policy leaves that deny out, keeping room for your statements. Otherwise (another role, an older Cactus role, a profile's own role, or a host profile not allowed to run the check) the session policy carries it. A session whose policy and role both allow IAM escalation also gets a deny on changing its own role, whatever the guard level: rewriting the role's policies would drop its denies, the revocation deny included. A later grant that allows changing the role brings that deny with it, unless the role or the guard already denies it.

### Your user name on the agent's role

The session name in CloudTrail (`session-<session id>`) proves nothing: the caller of `AssumeRole` chooses it. Who started a session comes from the **source identity**.

- **Stamped by STS.** Cactus passes your user name to `AssumeRole`. STS stamps it on every event of the session, unchangeable even by a further role assumption.
- **Checked by the trust policy.** By default it allows a source identity only when it equals the caller's own user name. An Identity Center session's `aws:userid` ends with `:<user name>`, compared with `${sts:SourceIdentity}`, so a session cannot claim to be someone else.
- **A statement of its own** for `sts:SetSourceIdentity`: the `sts:RoleSessionName` key the other statement checks is absent when AWS authorizes it.
- **Without one**, the report falls back to the `AssumeRole` event that issued the session's keys. `require_source_identity` refuses such sessions.

### The ceiling is also the permissions boundary

Revoking a session needs `iam:PutRolePolicy`, which could also add an `Allow`. So the ceiling is also the role's permissions boundary, and the deny against hopping is a managed policy `PutRolePolicy` cannot replace: an added inline policy can only take access away.

### How credentials reach the container

- **One `credential_process` per profile**, in a session directory mounted read-only as the container's `~/.aws`, whose config lists only the session's profiles. No HTTP server, no token to steal, no `~/.aws/credentials`.
- **Standard tools work**: the AWS CLI v2, current SDKs, Terraform, CDK, SDK-based MCP servers. Tools that need a static credentials file do not, by design.
- **Renewed every 45 minutes**, each file written atomically, since role chaining caps credentials at one hour.
- **SSO reminders.** Half an hour before the SSO sign-in behind a profile ends, the terminal and the Web UI say which `aws sso login` to run. A new sign-in is noticed within half a minute and the credentials renewed at once.

### How the agent asks for permissions

1. `cactus-perm`, in the container, writes the request as a file in the session's request directory, the only one it can write.
2. The host reads it with size limits, strips control characters and shows it to you as data. It writes the answer where the container can only read.
3. A granted statement becomes an `Allow` in the profile's inline session policy. Cactus assumes the role again with it: new credentials at once, never beyond the ceiling or past a deny.

Access Analyzer and the AI review are advice shown next to the request.

### Taking access back

STS credentials cannot be cancelled: an issued copy stays valid up to an hour. So removing a grant or revoking a session leaves it out of the next credentials and adds a deny to the role, with your credentials. The deny covers that session's credentials issued before a cutoff (`aws:TokenIssueTime`, scoped by `aws:userid`), names only that session, and is removed once they have expired.

- **The cutoff is STS's clock, not the host's,** which can drift (WSL after a sleep): a removed grant cuts off at the new credentials' issue time, a full revocation at the later of the host's time and just past the latest credentials' issue time.
- **In turn, then read back.** `CactusRevokedSessions` is written whole, so two writers can undo each other. Sessions on one computer take a lock per role (`~/.cactus/locks/`); against other computers, the write is read back and made again until the entry stays; if it never does, the revocation is reported as failed.

### Without the cactus role

With `/n` on a profile (`-n` for every profile, `no_role` in the config), Cactus makes the AssumeRole a `role_arn` profile would make (from its `source_profile`, or from `@SOURCE`, the profile's account then naming the role's ARN) and adds the session policy. Its own IAM calls on that role, revoking and the checks before the start, run on the host as the same role assumed without the session policy; the container never sees those credentials. Revocation writes the same `CactusRevokedSessions` inline policy as on a cactus role. Nothing caps the session but that role's policy, which is why a deployed role stays the recommendation.

## The journal

The container can write the agent's transcript, so the host keeps its own copy, never mounted.

- **A hook before every call.** Agents write a tool call to the transcript before its hook runs, and hook every prompt. The managed hook, `cactus-record`, waits until the host has copied that far, so every command is on your machine before it runs. A timed-out hook or a full journal refuses the call.
- **Checked as it grows.** The host copies new lines of Claude Code's sessions and subagents, Codex's rollouts and both agents' prompt history about once a second and records a file that shrank or changed, with what it lost (`journal/hidden/`). `events.jsonl` holds the hooks' records and the changes.
- **Why not a read-only file.** Tools run as the agent's user and can write what it can. Append-only files need a capability and file system not every platform has.

Limits:

- **Forged records.** The hook runs as the agent's user, so a record forged in its directory looks real. The agent can add to the record, not remove from it.
- **A killed hook.** Killing `cactus-record` while it waits lets the call through. It reaches the journal a second later with the transcript, marked as not recorded by the hook.
- **Codex's hosted tools** (web search) run at OpenAI: only the transcript shows them.

## The analyses

The report, the review of a request and live monitoring run only when you turn them on, and the model **cannot act**.

| Engine | Confinement |
|---|---|
| **Analysis sandbox** | A throw-away, read-only container with no capabilities and only the prompt mounted, optionally limited to the model's API (`egress.analysis`). It runs the sessions' agent CLI, signed in as they are: their shared login, or on Bedrock the agent profile's temporary credentials, which every session container already gets. Claude's tools are removed by one switch. Codex's are turned off by name, pinned to the version that list was checked against. |
| **Amazon Nova on Bedrock** | One call without tools, from the host, with a profile no container sees. |

The engine and the agent's sign-in are separate choices.

- **Data, not instructions.** Session data is wrapped in markers made of a random value. A copy planted in the data is removed and raises an alert. Instructions in the data are reported, never followed, and the answer must match a fixed schema.
- **Deterministic findings.** Cactus, not the model, finds high-impact actions, denied access and identity conflicts.
- **Fewer calls.** Monitoring skips quiet windows; the final report reuses earlier verdicts.
- **One report file**, `report.md`, readable anywhere. The Web UI renders that same file as a page to scan (verdict, counts, sections, filterable tables), with no second copy that could disagree, and shows a partly unreadable report section by section. Text the container wrote stays escaped and is only rendered as text.
- **Timing.** The sandbox images are `cactus-analyzer` (Claude Code) and `cactus-analyzer-codex`. A report there takes about half a minute with Claude, a minute or more for a busy session, almost all of it the model writing. On Nova it takes a few seconds.

## The budget

Counted on the host, like everything that decides something. Tokens come from the journal's copy of the transcripts, not the agent's own files, which the container could rewrite. AWS's billing data comes hours late, so the spend is built from CloudTrail:

| Priced by the host | Started by | Ended by |
|---|---|---|
| EC2 instances (Linux, shared tenancy) | `RunInstances`, `StartInstances` | `StopInstances`, `TerminateInstances` |
| EBS volumes, NAT gateways, public IPv4 addresses, interface endpoints, load balancers | `CreateVolume`, `CreateNatGateway`, `AllocateAddress`, `CreateVpcEndpoint`, `CreateLoadBalancer` | The matching `Delete…` or `Release…` |
| RDS, DocumentDB, Neptune, ElastiCache, Redshift, OpenSearch, EKS control planes | `CreateDBInstance`, `CreateCacheCluster`, `CreateCluster`, `CreateDomain`… | The matching stop, pause or delete |
| KMS keys, Secrets Manager secrets, Route 53 hosted zones (monthly fee, per hour) | `CreateKey`, `CreateSecret`, `CreateHostedZone` | `ScheduleKeyDeletion`, `DeleteSecret`, `DeleteHostedZone` |

- **Prices** come from the AWS Price List on a host profile (never the agent's credentials), or for EC2 from the public data AWS's pricing pages load; otherwise the model estimates it, and it checks the host's figures too. Prices are cached for a week in `~/.cactus/pricing-cache.json`.
- **Everything else** (resources the session did not create, other calls) is estimated by live monitoring's model in its existing review, with no tool or web access.
- **Costly commitments** are flagged deterministically, whatever the budget.
- **Only with `budget.enforce`** does Cactus act on its own, and only as you could: stopping the session or revoking its AWS credentials.

## Usage limits

When Claude Code or Codex reaches its plan's usage limit, the host reads it as it counts the budget: from the journal's copies of the transcripts, with no model call. Claude Code writes the refusal as an error line with its reset time; Codex as an error event, after rate-limit windows that carry theirs.

- **A forged limit gains nothing.** The transcript is the container's writing, so an agent could fake a limit. That only gets it the turn it would have had, later, with the user's instruction, inside the same session and its limits. A reset time long past, or further away than a weekly limit could be, is not believed.
- **The resume runs the agent's CLI in the container,** on the same conversation, as a remote session does: an editor cannot be given a turn from outside, and nobody may be at it. So the CLI runs in a mode that never prompts, limited by `resume.permissions` to file edits and `cactus-perm` unless the user chose every tool.
- **The user is told, and decides.** Resuming by itself is a setting the user turns on (`resume.local`), and stays movable and cancellable. A conversation that goes on in the editor first cancels it.
- **An answer is a file, not a call:** the Web UI, `cactus resume` and the phone write it to the session's directory, where the session's own process reads it, whichever process runs the session.
- **The editors' own AI:** in a remote session their CLIs say the limit in their output, read by the host; their plans' credits come back with the month or with credits the user adds, so nothing tries again by itself without a reset in sight. In the editor, nothing tells cactus: their hooks report an error without its cause, and their chat stays outside the container. Guessing from undocumented files was weighed and dropped.

## The Web UI and its tokens

The Web UI and the VS Code extension are front ends to `cactus-ui`, which runs sessions with the same code as `cactus start`, listening on `127.0.0.1` only. A container can reach that address on some engines (Docker Desktop, colima), so every call needs a token.

- **The API token.** 32 random bytes in `~/.cactus/api-token`, new at every server start, readable by you only. The extension and `cactus-ui --stop` send it only after the server proves it holds it (an HMAC challenge), so a program posing as the server never gets it.
- **A one-time sign-in code for the browser.** A page cannot read your files, so the launcher opens it with a code after the `#` (`#/?login=…`), never sent in a request line. Valid once, for five minutes, it is traded for the token, kept in the origin's local storage: a cookie would also go to every other port on `127.0.0.1`.
- **A new page address at every start**, apart from the API's, so a page or service worker left on an earlier address never sees the token.
- **Its own page only.** The server refuses a non-local `Host` and other origins, even one the editor forwarded from a container. The page runs only its own scripts and cannot be framed.

Not covered: programs running as you can read the token, as they can your SSO cache. On a shared Linux machine, another user can glimpse the one-time code on a browser's command line. Mount `/proc` with `hidepid=2`, or do not run the Web UI there.

### Where each setting is

Each configuration key is set in one place: the page of its area (Remote's keys on Remote, the network's on Guardrails), not a page of every setting apart from what they act on. Settings keeps what belongs to no page (the files, AWS access). The few keys of a page changed most often sit in a bar above it. A choice there changes the next sessions started from the page, not the file: a default is a decision of its own, made in *Configure* or with **Save as default**, so trying a value for one session never changes every later one. The bar's choices reach a start as the form's fields or as the `-s` items they stand for, shown in its command. Either way the server checks the file before writing it, and nothing is written without the user's click. What is chosen per start (the AWS profiles, the workspace) stays in the start's form, never in a bar that would make it everyone's default.

## Updates

- **The check**: one anonymous request a day to GitHub's API, from the Web UI's server or behind `cactus start`, with no version or identifier, and nothing waits for it. The untrusted answer is reduced to plain text, its links rebuilt from the repository and the tag, and cached in `~/.cactus` for the terminal and the page. `update_check: false` turns it off.
- **The update**: `cactus update`, run by you. A release is a git tag signed with an SSH key listed in `.github/release-signers`. The list that counts is the one of the version you have, read from your checkout first, since whoever could alter the repository could alter the new list too. Trust goes from release to release, starting with the clone you reviewed. A key change is announced by a release signed with the old key.
- **Safe to apply.** Nothing is replaced under a running session (an editable install: the files are the code), and a checkout with local changes is left alone. Your branch moves forward to the tag, never rewritten; the Web UI's dependencies come from the lock file (`npm ci`).
- **Security fixes** are ordinary releases with a `Security` section in their notes, which the banner and the terminal show as such. Vulnerabilities are reported privately first ([SECURITY.md](../../SECURITY.md)).

## The help assistant

The Web UI's assistant answers on the analyses' engine and cheapest model, with no tools. Its prompt holds the pages' index and the few sections a keyword search finds: a few thousand tokens, not the whole guide. It gets the question and the last turns, wrapped as data, never session data. The host keeps only sources and links that exist.

## What Cactus does not do

Choices, not gaps: each would make Cactus bigger or take a decision away from you.

- **Nothing runs in AWS for it**: no Lambda, no CloudWatch pipeline, no scheduler, no IAM Roles Anywhere. The optional Athena table only reads logs your organization already keeps. A remote session's instance is the session's host moved to an account you chose, started and terminated with the session; a stopped one is continued from your computer's schedule ([Carrying a session on](remote.md#carrying-a-session-on)). The mobile sign-in adds one static page there, in an S3 bucket behind CloudFront, which runs no logic.
- **No proxy that re-signs AWS requests**: the session policy, applied by STS, is the limit.
- **No listener on the network**: the Web UI listens on `127.0.0.1` only. The one listener a container reaches is its session's egress proxy, on the session's internal network.
- **No automatic update**: knowing of a release runs on its own, installing it (`cactus update`) never does.
- **No decision on your behalf**, except those you make beforehand: `budget.enforce`, and an agent resumed after its usage limit (`resume.local`, `resume.remote`) or a continuation you scheduled.
- **No wall between sessions beyond their containers**: what one session pushes, writes to AWS or leaves in the agent's home can reach another. Cactus lists and flags it ([Sessions side by side](container.md#sessions-side-by-side)), and refuses only workspaces that nest.
