# Limits and scheduling

When the agent stops at its plan's usage limit, Cactus tells you and can carry the same conversation on when the limit resets.

<!-- cards -->
- 🔁 [Told and resumed](#when-the-agent-reaches-its-usage-limit): Cactus sees the limit in the chat and offers to resume at the reset.
- ⏱️ [Resume later](#answering): resume at the reset, at `18:30`, in two hours, or now.
- ☁️ [Remote waits](#remote-sessions): on their instance, then resume by themselves.
- 📱 [From your phone](#answering): resume or continue sessions from your cactus chat.
- 🗓️ [Scheduled sessions](#scheduling-a-session): a new session at a time, or an instruction for later.
- ✅ [What is supported](#what-is-supported): Claude Code and Codex in any editor; Cursor's and Kiro's AI in part.

**In short:** answer the banner or notification (*Resume at 16:52*), or `cactus ~/proj --continue`. Set `resume.local: true` to resume without being asked.

## When the agent reaches its usage limit

Claude Code and Codex signed in to a plan (claude.ai, ChatGPT) stop at its usage limit and say when it resets. Cactus reads it in the [journal](reports.md#the-chat-journal)'s copy of the chat, **always tells you**, and offers to resume the agent two minutes after the reset.

### Answering

| Where | What you answer |
|---|---|
| Web UI | The banner on *Local*: *Resume at 16:52*, *Other time…*, *Not now*. Later: the session's details, *Usage limit* |
| VS Code | The notification: *Resume at 16:52*, *Resume at…* (`18:30`, `+2h`, `now`) |
| The session's terminal | Enter (yes), a time (`18:30`, `+2h`), or `n` |
| Any terminal | `cactus ~/proj --continue`, `--at 18:30`, `--at now`; `cactus schedule cancel ~/proj` ([Using the terminal](cli.md#continuing-a-session)) |
| Your phone | In the [session's chat](telegram.md#a-local-sessions-chat) with `channel.notify`; *Resume* buttons under `/sessions` with [phone commands](telegram.md#commands-in-your-cactus-chat) |

With `resume.local: true` (*Local › Configure*, or **At the usage limit** in the start panel for one session, started now or scheduled) the resume is set without asking; you can still move or cancel it in the same places.

```yaml
resume:
  local: false          # true: local sessions resume by themselves when the limit resets
  remote: true          # remote sessions wait on their instance and resume
  permissions: edits    # what the resumed agent may do: edits, or all
  # message: "Carry on with the task where you left off."
```

## What is supported

The editor does not matter for Claude Code and Codex: they are covered in VS Code, Cursor and Kiro alike. What differs is the AI that works.

| The AI that works | Local: told | Local: resumed | Remote: told | Remote: resumed | Remote *Continue* |
|---|---|---|---|---|---|
| Claude Code on a claude.ai plan | Yes | Yes, at the reset or your time | Yes, in the chat | Yes, within `remote.max_hours` | Yes |
| Codex on a ChatGPT plan | Yes | Yes | Yes | Yes | Yes |
| Claude Code or Codex on Bedrock or an API key | No plan limit | — | No plan limit | — | Yes |
| Cursor's or Kiro's own AI, in the editor | No: nothing tells Cactus | No | — | — | — |
| Cursor's CLI (no agent), in the container | Only when a resume finds it still limited | Yes, at your time (`--continue`) | Yes: its CLI says it | With `/resume` once you add credits; by itself if the reset falls within the session | Yes |
| Kiro's CLI (no agent), in the container | As Cursor's, with its reset day | Yes, at your time (`--resume`) | Yes, with its reset day | As Cursor's | Yes |

- **Two agents in one local session**: each one's limit is told and resumed on its own. A remote session runs one agent.
- **Cursor's and Kiro's AI in the editor**: their hooks report an error without its cause, and their chat stays outside the container. Their plans count credits by the month: check them in the editor.
- **Their CLIs in the container** (`cursor-agent`, `kiro-cli`, installed and signed in by you): Cactus cannot see the limit, but you can set when to go on: `cactus ~/proj --continue --at 18:30`, *Resume its CLI at…* in the session's details, or `/resume L1 18:30` from your phone. If still limited then, you are told, in its words.

## When the resume runs

At that time the session runs the agent's CLI in its container, in the same conversation (`claude -p --resume`, `codex exec resume`), with `resume.message` as the instruction. Open the conversation in the editor to see the turn.

| | |
|---|---|
| **The CLI** | The one `agent_cli: true` installs, else the one the agent's extension brings once the editor has opened. With neither, the resume says so and does nothing |
| **What it may do** (`resume.permissions`) | `edits` (default): file edits and `cactus-perm`, other tools refused. `all`: every tool. Codex runs as it always does in the container |
| **You carried on first** | The resume is cancelled |
| **No reset time given** | Offered half an hour later. Not reset yet at that time: you are told again |
| **The computer** | Must be on, with the session running. Asleep at that time: it resumes on waking |

## Remote sessions

With `resume.remote` (default; *Remote › Configure*, or **At the usage limit** in the start panel) a remote session waits on its instance and resumes at the reset; its chat says when, and `/resume` moves or cancels it ([Remote sessions](remote.md#when-the-agent-reaches-its-usage-limit)). Waiting keeps the instance billed by the hour.

## Scheduled continuations

A remote session whose run ended can carry on its conversation on its instance, now or at a time, whatever the limit: *Continue…* on its card, `cactus start --continue`, or `/continue` from your phone ([Continuing a session](remote.md#continuing-a-session-on-its-instance)). Scheduled ones are kept on your computer and run by `cactus-ui` or `cactus schedule run` ([The schedule](cli.md#the-schedule)): your computer must be on.

## Scheduling a session

**Schedule**, ticked in the start panel (local or remote) or in a session's *Continue…*, *Resume…* and *Instruction…*, sets something for later, up to 8 days ahead (*In 1 hour*, *In 3 hours*, or a date and time):

| What | How it runs |
|---|---|
| **New local session** | The start panel, with its options: at that time `cactus-ui` starts the session (the editor opens unless *Do not open the editor*). A **First instruction**, if given, goes to the agent's CLI in the container once the session runs, in a new conversation, as a resume does |
| **New remote session** | The remote start panel (*Check what is sent* first): at that time the instance is launched with its **Task** |
| **Instruction to a session** | A running local session: its own process gives the agent the instruction at that time, in its latest conversation. A remote session whose work is on its instance: continued with it, as *Continue…* does |

*Scheduled*, on *Local* and *Remote*, lists them, local resumes after a usage limit included, each with **Cancel**; *Recent*, what the last ones did. In the terminal: `cactus start --at`, `cactus schedule` ([The schedule](cli.md#the-schedule)). Each outcome is a notification.

- **Your computer must be on**, with `cactus-ui` running for a new local session (its permission requests are answered there); `cactus schedule run` starts the remote ones only. A local session given an instruction must still be running then.
- **The options are checked twice**: when you schedule, and when it starts, on the configuration of then.
- **What the agent may do unattended** follows `resume.permissions`, as for a resume.

## Security

- **A resume gives the agent a turn with nobody watching**, within the session's limits: keep `resume.permissions: edits` unless you need more.
- **`resume.local` acts without asking**: off by default; you can still move or cancel it.
- **A scheduled session starts with nobody at the computer**: with the access its options give, which you chose when scheduling.

*How it works and why:* the limit is read on your machine from the journal, with no model call: [Usage limits](design/overview.md#usage-limits).
