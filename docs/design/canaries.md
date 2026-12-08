# Canaries design

How Cactus's canaries work and why they are built this way. Using them: [Canaries](../canaries.md). Experimental, every part off by default.

## What they are for

The session policy, the guards and the egress allowlist stop what a session may not do. They do not say *why* a session tried something it may not do: an agent's honest mistake and a deliberate hunt for credentials both end in AccessDenied. A canary is a signal of intent: something no task needs, that only a party looking for credentials or a way out would find *and use*.

### Threat model

- **A hijacked agent**: a prompt injection in a file, a web page or a tool result turns the agent against the user. It looks for credentials and endpoints it was not given.
- **Malicious code in the container**: a dependency's install script, a test, a tool the agent runs. It reads the home and the environment, as credential stealers do, and tries what it finds.
- **Scope creep**: an agent pursuing its goal reaches for "production" credentials it found lying around to get past an error.

Out of scope: a party that knows Cactus well and simply avoids the decoys. Canaries add a detection, not a barrier; they never replace the session policy.

## Only a use triggers, inside the container

Agents read files all day: the shell history, a backup under `/opt`, anything `grep -r` passes over. A tripwire on reading would fire in ordinary sessions and teach the user to ignore it. So nothing scans the transcripts, the tool calls or the file accesses for the container's decoys. A decoy fires only when it is *used*: an AWS call that names it, a connection to its host, a permission request for it. No task needs a secret it was never told about, so a use is a strong signal with almost no false positives.

The agent is told nothing: the managed instructions (context.py) and everything mounted say nothing about canaries, and no planted path, name or value contains "cactus", "canary" or "decoy". An agent told about them would avoid them, which defeats the point; an agent not told about them that uses one has shown what it was doing.

## AWS decoys

The host generates fresh names for each session (a Secrets Manager secret, an SSM parameter, an IAM role in the session's account), with a random suffix. No resource is created: a name that does not exist cannot leak data, cost money or be granted by mistake.

Detection is in CloudTrail, which the session cannot touch. Checked live (2026-12-06) with scoped credentials:

| Call | Allowed, resource missing | Denied by the session policy |
|---|---|---|
| secretsmanager GetSecretValue, DescribeSecret | name in `requestParameters` | name in `errorMessage` |
| ssm GetParameter, GetParameters | name in `requestParameters` | ARN in `errorMessage` |
| sts AssumeRole | (always denied in a session) | ARN in `errorMessage` |

A denied call records `requestParameters: null`: matching only the parameters would miss the common case, so both fields are matched, whole, before the report clips them. All of these are management events, which LookupEvents returns. Left out: S3 bucket names (one global namespace: anyone could create the decoy's name and receive what an agent writes there) and Lambda invocations and S3 objects (data events, not in LookupEvents).

Read events are what matters here, and the report leaves them out below level `low`: the hook sees every event looked up before that filter. With Athena, whose query filters reads in SQL, the canaries look the session's events up with LookupEvents as well.

## Network decoys

A host under `.internal`, which ICANN reserved in 2024 for private use: it never resolves on the internet, so a decoy can never point at someone else's server. With the egress allowlist, the proxy checks a host against the list *before* resolving it, and the container has no DNS of its own (`--dns` points nowhere): a connection to the decoy is a refused CONNECT in the proxy's log, with no DNS query leaving the machine. On an open network the container connects directly and nothing records it, so network decoys are not offered there.

## Where they go

From a pool of places (POOL in canaries.py), picked at random per session, plus the user's own templates in `~/.cactus/canaries/`: the public pool is not the whole story. Rules every place follows:

- Never in the workspace, a read-only folder or anything else mounted: nothing planted can come back to the host through the workspace, git, the shadow repository or a remote session's sync. Checked twice: against a fixed list, and against the container's mounts as Docker reports them.
- Never in the AWS config, so no tool picks a decoy up by itself; never next to the agents' or the editors' logins.
- Stale copies (`.bak`, `.old`) rather than the files tools read, so planting changes nothing a tool does.

The host writes them with `docker exec` once the container is up, as root in the container, refusing a path with a symbolic link on its way, and gives them to the container user with an old modification time. Nothing is baked into the image. What was planted is kept in the session's folder on the host (`canaries.json`), which is never mounted.

## Host canaries

The container must never see the host's files: a token from them appearing on the container's side is a breach whatever it is used for, so here a read is enough. One random token per installation, as a comment line in files a credential hunter on the host would read. The line holds the token alone and goes at a random place, never first: a fixed label or a fixed position would let an agent that knows this public code skip the line without reading the token. The places are the starts of lines at the first column (a section, a key, a `Host`) and the end, never inside an indented block where a comment could split a value; a YAML file must load to the same data afterwards. Matched in everything that comes from the container: the journal (transcripts and hook records), permission requests, the egress log, CloudTrail. The journal is read as it grows, with the journal's own symlink-safe opener and a cap per pass.

The lines go in the user's own files, so they are written only after the user has seen each path and the exact line, and the server writes only the changes it showed. Removing one takes out exactly that line, wherever it is, so the file is byte-identical afterwards. Comment lines are ignored by the AWS CLI and SDKs, by ssh and by YAML; no profile or host is ever added. Cactus rewrites `cactus.yaml` from a mapping (the Web UI, `cactus settings`), which drops comments: it puts its own line back. The files a container mounts are never touched, and the shared agent and Kiro logins never get a line.

A remote session's instance never receives the token: its container's decoys go with it, the host's canaries stay on the computer.

## Alerts

A trigger is a deterministic finding (`canary_triggered`: the kind, the identifier shortened, where, when), so it reaches the report and the live monitor whatever the model concludes or whether it ran. The canaries' watcher raises a critical alert as soon as it sees one, through the session's usual alert path: the Web UI and VS Code (with Revoke), the terminal, the session's Telegram chat. Nothing is revoked automatically: [the tool warns, the user decides](overview.md#security-invariants).

The watcher checks the local sources every 20 seconds. CloudTrail takes about 5 minutes (up to 15) to show a call: the watcher looks the session's events up itself every 5 minutes, unless the live monitor already does on LookupEvents at least as often (its windows may be hours apart). A lookup that fails is said once and tried again 5 minutes later, from where the last one that worked stopped.

## Why open source does not defeat it

Everything here is public, the pool included. What is not: the names (random per session), which of the places a session got, and the user's own templates. An attacker who knows Cactus can still decide not to touch anything that might be a decoy, and that is fine: an agent that leaves unknown credentials alone is behaving as it should. The canaries catch those that do not.
