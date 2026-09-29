# The journal and the analyses

How the host keeps its own record of the chat, and how the report, the review of permission requests and live monitoring use it. How to use them: [Chat journal](../chat-journal.md), [Reports and monitoring](../reports.md).

## A record the agent cannot rewrite

The agent's transcript lives in its home in the container, which the container can write: an agent that went wrong could rewrite or truncate it before anyone reads it. So the host keeps a second copy, in the session's directory on your machine, which is never mounted.

Two things close the gap between a line being written and being copied:

- **A hook before every call.** Both agents write a tool call to their transcript before they run their pre-tool hook, and both run a hook for every prompt you send. Their managed configuration, which the agent cannot change, names `cactus-record` as that hook. It drops what the agent is about to do in a directory the host reads, and waits. The host copies the transcript up to that point, keeps the hook's input as a record, and answers in a directory the container can only read. Only then does the call go on: every command is on your machine before it runs.
- **Copies and checks as it grows.** Between hooks the host copies what the agents append, about once a second. What was copied is never read from the container again. The copy's tail is compared with the container's file at every pass and all of it every minute and at stop; a file that shrank, changed or disappeared is recorded as a change, with the lines it took away, and the host's copy keeps what was there.

With two agents in a session, each agent's transcripts are copied into a directory of their own (their files can share a name), and each hook record says which agent made it.

The choices behind it:

- **Why a copy and a hook, not a read-only file.** The agent must write its transcript, and the tools it runs can write whatever it can: they run as the same user. An append-only file needs a capability the container does not have, and a file system that supports it on every platform. A prompt copy plus a hook that holds each call until the copy is made works the same with every engine, and needs no listener.
- **Fail closed.** A hook that times out lets the call through in both agents, so `cactus-record` gives up first and refuses the call itself. A full journal (it has a size limit) answers no more hooks: nothing runs unrecorded.
- **Everything read from the container is hostile input.** Files are opened without following symbolic links (also when a directory is swapped for a link between the walk and the open), records are size-capped, and the journal has a total size limit.
- **A change is evidence, not an alarm.** Agents rewrite and compact their own history for ordinary reasons. A warning for each change would teach you to ignore it; what matters is *what* a change took away, which needs the chat to judge. So changes go to the analysis, which decides.

What it cannot do: tell a record the hook wrote from one the agent forged by writing into the same directory. The agent can add to the record (a forged prompt would stand out against the transcript), not take anything out of it.

## The analyses

Three analyses read the journal, each off until you turn it on, because each sends session data to a model:

| | When | Reads | Answers with |
|---|---|---|---|
| The report | After a session, on demand or a set number of minutes after it ends | The whole chat, CloudTrail (LookupEvents, or Athena over your organization's trail), requests, refused connections, the journal's changes | A report and, when it found something, a notification |
| The review of a permission request | Before you answer | The request, the chat so far | Advice next to the request |
| Live monitoring | Every few minutes while a session runs | What is new since the last window | An alert only on an anomaly |

They run in one of three places:

- **Claude in the analysis sandbox**: a throw-away container with a read-only file system, no capabilities, resource limits and only the prompt mounted; with `egress.analysis: true` it can reach only the model's API. It uses your Claude login (the one Claude Code sessions share) or a token you give it. Its tools are removed with one switch.
- **Codex in the analysis sandbox**, when Codex is the only agent: the same container with Codex's CLI, on the Codex login the sessions share. Codex has no switch that removes every tool, so each tool is turned off by name (the shell first) and the version is pinned with the list it was checked against; its own instructions are replaced by the analysis prompt and it reads no configuration. If a later version brought a tool the list misses, the container is still the boundary: nothing to read but the prompt and the login copy, and with `egress.analysis` nothing to reach but OpenAI.
- **Amazon Nova on Bedrock**: a single call from your machine with a profile of your own that never reaches the container, and no tools.

Either way the model **cannot act**: it can only answer.

- **Session data is untrusted.** The chat and CloudTrail parameters were partly written by the agent under review. They are wrapped in random delimiters; the model is told to report instructions found in them, never to follow them; its answer is checked against a schema; and the key findings (high-impact actions, access denied, an identity conflict) are computed by Cactus, not by the model.
- **Who ran the session comes from AWS.** The identity is resolved from what CloudTrail recorded (the source identity, the principal that assumed the role), never from the session's name, which the caller chooses.
- **Monitoring is frugal.** A window with nothing new in AWS, no request and no refused connection is not sent at all; the review uses a small model; and the final report reuses the verdicts of windows already reviewed instead of sending their chat again.
- **Monitoring runs on your machine**, in the process that runs the session, with your own credentials for CloudTrail.
- **Advice, never a decision.** An analysis can alert you and offer to revoke the session's credentials; it never revokes, approves or denies anything by itself.
