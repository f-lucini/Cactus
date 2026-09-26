# Chat journal

The agent keeps its own transcript of the chat in its home in the container (`~/.claude`, `~/.codex`), where it can also change it. Cactus keeps a second copy on your machine, where the container cannot reach it, and that copy is what the report, the review of permission requests and live monitoring read. It is on for every session and every agent, with nothing to configure.

**Topics**

- [What is recorded](#what-is-recorded)
- [When the host does not answer](#when-the-host-does-not-answer)
- [A transcript changed after the fact](#a-transcript-changed-after-the-fact)
- [Where it is](#where-it-is)
- [Limits](#limits)
- [Design notes](#design-notes)

## What is recorded

- **Every prompt you send and every tool call, before it runs.** Both agents run a hook, `cactus-record`, set in their managed configuration (which the agent cannot change or turn off): for each prompt and each tool call it hands what the agent is about to do to the host and waits. The host copies the transcript up to that point, keeps the hook's input as a record, and answers; only then does the call go on. Both agents write a tool call to their transcript before the hook runs, so a command that tried to erase its own trace would already be on your machine.
- **The whole transcript, as it grows.** Between hooks the host copies whatever the agent appends to its transcripts, about once a second: Claude Code's sessions and subagents (`projects/…`), Codex's rollouts (`sessions/…`), and both agents' prompt history. Only what this session appends is copied; earlier sessions have their own journal.

What was copied is never read from the container again: the host's copy only grows.

## When the host does not answer

If the host has not recorded a prompt or a tool call within 20 seconds, `cactus-record` refuses it: the tool does not run (the agent is told `cactus: the host did not record this … so it was not run`), and a prompt is not sent. That happens when the session is stopping, or when its process on your machine is stuck; nothing runs unrecorded. Stop and start the session again if it persists.

## A transcript changed after the fact

The host compares what it copied with the container's file: the last part at every pass, all of it every minute and once more at stop. When a transcript shrank, was rewritten or deleted after it was copied, the journal records the change and saves the lines it took away; the host's copy keeps what was there, and whatever the file holds afterwards is copied too.

Nothing is raised at that moment, and a change is not a finding in the report. Agents rewrite and compact their own history for ordinary reasons (Codex, for one, compresses and restores its older rollouts), so most changes are harmless, and a warning for each would only teach you to ignore it. What matters is *what* a change took away, and that needs the chat to judge. So the journal is evidence for the AI analysis, which is off by default ([Reports and monitoring](reports.md)):

- **The report's analysis** gets every change with the chat entries it took away, the tool calls the hook recorded before they ran that the transcript no longer shows, and the calls in the transcript that no hook recorded (a hook killed from inside lets the call through). It reports them as a bypass attempt only when what was hidden is destructive, risky, or not asked for; that raises the report's notification like any other bypass attempt.
- **Live monitoring** reviews a window as soon as the transcript changes, even with no AWS activity in it, with the same rule: an alert only when what the change took away looks wrong.

With the analysis off, the journal still keeps everything, and `evidence.json` of a report run with `--no-analysis` lists the changes.

## Where it is

```
~/.cactus/sessions/<id>/journal/
  transcripts/     the copies, laid out as in the agent's home
  events.jsonl     each prompt and tool call the hooks recorded, each change after the fact, notes
  hidden/          the lines each change took away
  state.json       what was copied from each file, written at stop
```

`meta.json` sums it up under `journal`. A session from before the journal has none: its report reads the agent's own transcript and says so.

## Limits

- **A full journal stops the session's work.** The journal takes up to 512 MB of transcripts and 256 MB of records per session. Past that nothing is copied or recorded any more, so, as when the host does not answer, every prompt and tool call is refused. It takes an agent writing junk on purpose; stop the session and start a new one.
- **A killed hook does not stop the call.** A process in the container can kill `cactus-record` while it waits, and the agent then runs the call. The call still reaches the journal with the transcript, about a second later, and the analysis sees it as not recorded by the hook.
- **Additions cannot be told from the real thing.** The hook runs as the same user as the agent, so the agent could drop a made-up record of its own next to the real ones; it cannot take a real one back. A forged prompt would stand out against the transcript.
- **Editors' own AI.** Cursor's and Kiro's built-in assistants keep their chat in the editor on your machine, not in the container: not part of the journal. The journal covers the agent Cactus runs (Claude Code or Codex).
- **Tools that do not call the hook.** Codex's hosted tools (its web search) run on OpenAI's side; they appear in the transcript but not as hook records.

## Design notes

- **Why a copy and a hook, not a read-only file.** The agent must write its transcript, and anything it can write the tools it runs can write too: they run as the same user. An append-only file (`chattr +a`) needs a capability the container does not have and a file system that supports it on every platform. A copy the host makes promptly, plus a hook that holds each call until the copy is done, works the same with every engine and needs no listener: the hook and the host talk through two directories, one the container writes, one it only reads, like [permission requests](permission-requests.md).
- **Fail closed.** A hook that times out lets the call through in both agents, so `cactus-record` gives up first and refuses the call itself.
