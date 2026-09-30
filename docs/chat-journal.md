# Chat journal

The agent keeps its chat transcript in the container (`~/.claude`, `~/.codex`), where it can also change it. Cactus keeps a copy on your machine, out of the container's reach, for reports, request reviews and monitoring. Always on, nothing to configure.

**Topics**

- [What is recorded](#what-is-recorded)
- [When the host does not answer](#when-the-host-does-not-answer)
- [A transcript changed after the fact](#a-transcript-changed-after-the-fact)
- [Where it is](#where-it-is)
- [Limits](#limits)
- [How it works](#how-it-works)

## What is recorded

- **Every prompt and tool call, before it runs.** A hook the agent cannot change, `cactus-record`, waits until your machine records it. A command that erases its own trace is recorded first.
- **The whole transcript, as it grows**, about once a second: Claude Code's sessions and subagents (`projects/…`), Codex's rollouts (`sessions/…`) and both agents' prompt history. The copy only grows.

## When the host does not answer

If your machine has not recorded a prompt or tool call within 20 seconds, `cactus-record` refuses it: the tool does not run (the agent is told `cactus: the host did not record this … so it was not run`), or the prompt is not sent. It happens while the session stops, when its process on your machine is paused, or when that process is gone: then nothing ends the session, and the next start of the Web UI server (or `cactus stop <workspace>`) removes its container and deletes its credentials. Closing the browser is not a reason: the server runs in the background ([Troubleshooting](troubleshooting.md#inside-the-container)).

## A transcript changed after the fact

Cactus compares its copy with the container's file, often and at stop. If a transcript shrinks, is rewritten or deleted, the journal records the change and the removed lines.

A change is not a finding by itself: agents compact their history for ordinary reasons (Codex compresses older rollouts). The AI analysis, off by default, judges what was removed ([Reports and monitoring](reports.md)):

- **The report** sees each change and what it removed, hook records missing from the transcript, and transcript calls no hook recorded. It reports a bypass attempt, with a notification, only if what was hidden is destructive, risky or unasked for.
- **Live monitoring** reviews at once when a transcript changes, with the same rule.

With the analysis off, `evidence.json` (`cactus report --no-analysis`) still lists the changes.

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

- **A full journal stops the session's work.** Past 512 MB of transcripts or 256 MB of records, every prompt and tool call is refused. It takes an agent writing junk on purpose; start a new session.
- **A killed hook does not stop the call.** If a process kills `cactus-record` while it waits, the call still reaches the journal with the transcript a second later, marked as unrecorded by the hook.
- **Added records look real.** The hook runs as the agent's user, so the agent could add a made-up record, but not take a real one back. A forged prompt would stand out against the transcript.
- **The editor's own AI** (Cursor, Kiro) gets the same hook, so its prompts and tool calls are recorded, but not its replies: it keeps no transcript Cactus can copy. A hook the editor does not run leaves no record ([The editor's own AI](agents-and-editors.md#the-editors-own-ai)).
- **Codex's hosted tools** (web search) run on OpenAI's side: they appear in the transcript, not as hook records.

## How it works

Design: [The journal](design/overview.md#the-journal), in [Architecture and design](design/overview.md).
