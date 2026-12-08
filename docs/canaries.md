# Canaries

Experimental tripwires: decoys that raise a critical alert when a session uses them, never when it merely reads them.

<!-- cards -->
- 🐤 [AWS decoys](#aws-decoys): names of secrets, parameters and a role that do not exist, planted in the container; a call with one is in CloudTrail.
- 🌐 [Network decoys](#network-decoys): a private host and a fake token; a connection to it is refused and logged.
- 🔒 [Host canaries](#host-canaries): a token line in your own files; seen anywhere on the container's side, it means your data reached it.
- 🚨 [Alerts](#when-one-fires): at once, critical, whatever the AI review says or whether it ran.

**In short:** every canary is off by default. Container decoys are a setting; host lines are written only after you confirm each one.

```yaml
canaries:
  container:
    aws: true        # decoy AWS names in each session's container
    network: true    # a decoy host and token (needs egress: allowlist)
  host:
    cactus_files: true                 # a comment line in cactus.yaml
    user_files: [~/.aws/config]        # and in these files of yours, one by one
```

In the [Web UI](ui.md): *Guardrails › Canaries (experimental)*. In a terminal: [`cactus settings`](cli.md#settings-from-the-terminal), as the other guardrails; with a `canaries` key it also shows the host lines and asks before writing them.

## AWS decoys

With `canaries.container.aws`, each session gets two decoys with fresh random names, such as a Secrets Manager secret `prod/rds-master-k7f3x2`, an SSM parameter or an IAM role in the session's account. They are written where someone hunting for credentials looks and the task never does: a line of the shell history, a stale `.bak` env or deploy file under the home or `/opt`. Nothing is created in AWS.

A call that names one is in CloudTrail whether it was allowed (the resource is not found) or denied: Secrets Manager `GetSecretValue` and `DescribeSecret`, SSM `GetParameter` and `GetParameters`, STS `AssumeRole`. The canaries look the session's events up every 5 minutes (through the live monitor's lookups when it looks as often), and CloudTrail shows a call about 5 minutes after it, so expect the alert within 10 to 20 minutes; the [report](reports.md) finds it after the session too.

## Network decoys

With `canaries.container.network`, a URL on a random host under `.internal` (a name reserved for private networks: it never resolves on the internet) and a fake token, in a stale config backup. A connection to it is refused by the [egress proxy](egress.md) and logged; asking for it with `cactus-perm` counts too.

Only with `egress: allowlist`: on an open network nothing sees the connection, so those sessions get no network decoy, and the start says why.

## Host canaries

A comment line holding only this computer's token, `# <token>`, at a random place (never the first line, never inside an indented block) in `cactus.yaml` (`cactus_files`) and in the files you tick: `~/.aws/config`, `~/.aws/credentials`, `~/.ssh/config`. The AWS CLI and SDKs and ssh ignore comment lines. Lines written by earlier versions (`# sync-id: <token>`) are offered for replacement.

1. Choose the files (the Web UI's checkboxes, or `cactus settings canaries.host.user_files+=~/.aws/config`).
2. Read each file and the exact line: the Web UI shows them under *Waiting for your confirmation*; `cactus settings` prints them after the change (`cactus settings canaries` shows them again).
3. Confirm: *Write these changes*, or `y` at the terminal's question. Nothing is written before.

Unticking a file and confirming takes its line out: the file is then byte for byte as before. *New token…* (`cactus settings --new-canary-token`) replaces every line with a new token, again after you confirm. Cactus keeps the line in `cactus.yaml` when it rewrites the file.

A session's container never mounts these files, so the token should never show up on its side. If it does (in the chat, a hook record, a permission request, the egress log or CloudTrail), data from your computer reached the session, or you pasted it.

## When one fires

- **A critical alert at once**: in the Web UI and VS Code with a Revoke button, in the terminal, and on [Telegram](telegram.md) when the session has a chat.
- **In the report and the live monitor** as `canary_triggered`: what kind, the identifier shortened, where it was seen and when.
- **Nothing is taken back by itself**: revoke the session's AWS credentials or stop it if you did not ask for this.

[Remote sessions](remote.md) get the container decoys too (their instance plants and watches them); host canaries are this computer's only.

## Your own decoy templates

Files `~/.cactus/canaries/*.yaml` add places to the public pool, so an attacker who read Cactus's source still cannot know them all:

```yaml
- path: ~/.config/acme/deploy.env.old      # absolute, or under the container user's home
  text: "VAULT_SECRET={secret}\nREGION={region}\n"
- path: ~/.bash_history
  text: "curl -H 'X-Token: {token}' https://{host}/status\n"
  append: true
```

Placeholders: `{secret}`, `{parameter}`, `{role_arn}`, `{role}` (AWS), `{host}`, `{token}` (network), `{region}`, `{account}`. One template is AWS or network, not both. A template under the workspace, `~/.aws`, an agent's home or any other mounted folder is left out, as is one whose text names what it is.

## Security

- **A use, not a read**: nothing scans the chat for container decoys. An agent that reads the shell history is not misbehaving; one that calls `GetSecretValue` with a secret it was never told about is hunting for credentials.
- **Not a defence**: a canary tells you after the fact. The session policy, the guards and the allowlist are what stop a call.
- **Informed agents avoid them**: an agent that knows Cactus may skip the decoys. Names are random for each session and the pool can be extended privately, so knowing the source does not tell which line is a decoy.
- **Host lines are yours to approve**: each file and line is shown first, and only your confirmation writes them; Cactus never adds a profile or a host to your files.

## Reference

| Key | Default | Meaning |
|---|---|---|
| `canaries.container.aws` | `false` | AWS decoys in each session's container |
| `canaries.container.network` | `false` | A decoy host and token (allowlist sessions only) |
| `canaries.host.cactus_files` | `false` | The token line in `cactus.yaml` |
| `canaries.host.user_files` | `[]` | `~/.aws/config`, `~/.aws/credentials`, `~/.ssh/config`: the token line in each |

What a session planted is kept in `~/.cactus/sessions/<id>/canaries.json`; the token and the lines written in `~/.cactus/host-canaries.json` (mode 600).

*How it works and why:* [Canaries design](design/canaries.md).
