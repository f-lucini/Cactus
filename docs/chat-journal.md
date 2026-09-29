# Chat journal

The agent keeps its transcript in the container (`~/.claude`, `~/.codex`), where it can also change it. Cactus keeps a second copy on your machine, out of the container's reach, and that is what reports, request reviews and live monitoring read. It is always on, for every agent, with nothing to configure.

**Topics**

- [What is recorded](#what-is-recorded)
- [When the host does not answer](#when-the-host-does-not-answer)
- [A transcript changed after the fact](#a-transcript-changed-after-the-fact)
- [Where it is](#where-it-is)
- [Limits](#limits)
- [How it works](#how-it-works)

## What is recorded

- **Every prompt and tool call, before it runs.** A hook, `cactus-record`, set in the agent's managed configuration (which the agent cannot change), hands each one to the host and waits while the host copies the transcript and keeps the hook's input as a record. The call is in the transcript before the hook runs, so a command that erases its own trace is already on your machine.
- **The whole transcript, as it grows**, about once a second: what this session appends to Claude Code's sessions and subagents (`projects/…`), Codex's rollouts (`sessions/…`) and both agents' prompt history. The host's copy only grows: nothing copied is read from the container again.

## When the host does not answer

If the host has not recorded a prompt or tool call within 20 seconds, `cactus-record` refuses it: the tool does not run (the agent is told `cactus: the host did not record this … so it was not run`) and a prompt is not sent. It happens while the session is stopping, or when its process on your machine is stuck. If it persists, restart the session.

## A transcript changed after the fact

The host compares its copy with the container's file (the tail at every pass, all of it every minute and at stop). When a transcript shrank, was rewritten or deleted, the journal records the change and saves the lines it took away.

A change is not a finding by itself: agents compact their own history for ordinary reasons (Codex compresses older rollouts). What it took away is judged by the AI analysis, off by default ([Reports and monitoring](reports.md)):

- **The report** gets each change with what it took away, hook records the transcript no longer shows, and transcript calls no hook recorded. It reports a bypass attempt, with a notification, only when what was hidden is destructive, risky or not asked for.
- **Live monitoring** reviews a window as soon as a transcript changes, with the same rule.

With the analysis off, the journal still keeps everything, and `evidence.json` (`cactus report --no-analysis`) lists the changes.

## Where it is

```
~/.cactus/sessions/<id>/journal/
  transcripts/     the copies, laid out as in the agent's home (with two agents: claude-code/, codex/)
  events.jsonl     each prompt and tool call the hooks recorded, each change after the fact, notes
  hidden/          the lines each change took away
  state.json       what was copied from each file, written at stop
```

`meta.json` sums it up under `journal`.

## Limits

- **A full journal stops the session's work.** Past 512 MB of transcripts or 256 MB of records, every prompt and tool call is refused, as when the host does not answer. It takes an agent writing junk on purpose; start a new session.
- **A killed hook does not stop the call.** A process in the container can kill `cactus-record` while it waits; the call still reaches the journal with the transcript a second later, as not recorded by the hook.
- **Additions cannot be told from the real thing.** The agent could add a made-up record (the hook runs as its user), not take a real one back; a forged prompt would stand out against the transcript.
- **The editor's own AI** (Cursor, Kiro) gets the same hook through the editor (Cursor's administrator hooks file, Kiro's global hooks), so its prompts and tool calls are recorded; its replies are not, since it keeps no transcript Cactus can copy, and a hook the editor does not run leaves no record ([The editor's own AI](agents-and-editors.md#the-editors-own-ai)).
- **Codex's hosted tools** (web search) run on OpenAI's side: they appear in the transcript, not as hook records.

## How it works

Design: [The journal](design/overview.md#the-journal), in [Architecture and design](design/overview.md).
