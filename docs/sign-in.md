# Agent sign-in

The agent in the container, Claude Code or Codex ([Agents and editors](agents-and-editors.md)), needs a model. Choose one mode per user with `auth:` in the configuration, or in the Web UI's **Settings → Agent, editor and the container**.

| Mode | You do | The container gets |
|---|---|---|
| `login` (default) | Sign in once from any session: a claude.ai plan (Pro, Max, Team, Enterprise) or a Claude Console account for Claude Code; a ChatGPT plan or an OpenAI API key for Codex | The login, kept on your machine and copied into each workspace, so every later session is signed in |
| `bedrock` | Prepare an AWS profile for the agent on Amazon Bedrock, and name it | That profile, with short-lived credentials renewed with the session and deleted at stop |

**Topics**

- [Signing in with claude.ai](#signing-in-with-claudeai)
- [Signing in to Codex](#signing-in-to-codex)
- [Kiro's own AI](#kiros-own-ai)
- [Using Amazon Bedrock](#using-amazon-bedrock)
- [The analysis login](#the-analysis-login)
- [How it works](#how-it-works)

## Signing in with claude.ai

```yaml
auth: login
```

In the first session, click the Claude icon in the editor's sidebar and sign in. Cactus keeps the login in `~/.cactus/claude-auth/` and copies it into every workspace; a token refreshed in one container reaches the others within a second. A login already on your machine is picked up at the next start: `~/.claude` (or `$CLAUDE_CONFIG_DIR`) and, on WSL, `%USERPROFILE%\.claude`. On macOS the login is in the Keychain, which Cactus does not read: sign in once in a session.

> **Note** Every session shares this login. Use an account you are willing to use in every project you run with Cactus.

## Signing in to Codex

```yaml
agent: codex
auth: login
```

In the first Codex session, choose **Sign in with ChatGPT** in the Codex panel, or, with `agent_cli: true`, run `codex login --device-auth` (or `codex login --with-api-key`) in the container's terminal. The login is kept in `~/.cactus/codex-auth/auth.json` and shared like Claude's. A login on your machine is picked up too: `~/.codex/auth.json` (or `$CODEX_HOME`) and, on WSL, `%USERPROFILE%\.codex\auth.json`; the start says which one it used.

With `egress: allowlist`, Codex reaches `chatgpt.com`, `auth.openai.com` and `api.openai.com`.

With both agents, each keeps its own login; the start says which one is missing. Cursor's own account is not needed in the container; Kiro's is ([Kiro's own AI](#kiros-own-ai)).

## Kiro's own AI

With `ide: kiro`, Kiro's AI (agent, specs, chat) runs in the container once you trust the remote host ([Kiro](agents-and-editors.md#kiro)). Its login is shared like Claude's:

- Picked up from your machine at the next start: `~/.aws/sso/cache/kiro-auth-token.json` (on WSL also `%USERPROFILE%\.aws\sso\cache`) and, for an IAM Identity Center (Kiro Enterprise) sign-in, the client registration it names (`<hash>.json`), which Kiro needs to refresh it. Nothing else there is read (not your AWS CLI's SSO tokens). Otherwise, sign in to Kiro once in a session window.
- Kept in `~/.cactus/kiro-auth/` and put at `~/.aws/sso/cache` in the container, the only writable place under its read-only `~/.aws`. A refreshed token goes back to the shared copy, never to your machine's file.

> **Note** The login is readable in the container, like the agents' logins: the agent could use your Kiro account. An Identity Center token is scoped to Kiro (Amazon Q / CodeWhisperer) and gives no access to your AWS accounts. The journal records Kiro's prompts and tool calls, not its replies ([The editor's own AI](agents-and-editors.md#the-editors-own-ai)).

With `egress: allowlist`, Kiro reaches `runtime.<region>.kiro.dev` and its sign-in service; an Identity Center token refreshes on `oidc.<region>.amazonaws.com`.

## Using Amazon Bedrock

```yaml
auth:
  mode: bedrock
  agent_profile: agent-bedrock            # host profile prepared for the agent, copied into the container
  region: us-east-1                       # optional: default is the agent profile's region
  model: us.anthropic.claude-sonnet-4-6   # optional: pins the model
analysis:
  profile: ai-platform                    # host profile for the analyses on Nova, stays on your machine
```

(`claude_profile`, the old name, still works.) Cactus enables or subscribes nothing in Bedrock. Before the first session:

1. **Prepare the agent profile** in `~/.aws/config`, dedicated to the agent: an SSO profile, a role profile (`role_arn`) or a `credential_process` whose credentials expire; long-term access keys are refused. Allow it to invoke the models and nothing more: it reaches the container with all of its permissions.
2. **Make sure the models answer in that account** (model access and, for Anthropic's models, the Marketplace subscription and use-case form). A quick check:

   ```bash
   aws bedrock-runtime converse --profile agent-bedrock --region us-east-1 \
     --model-id us.anthropic.claude-sonnet-4-6 --messages '[{"role":"user","content":[{"text":"hi"}]}]'
   ```

3. Set `auth` as above and start a session.

The profile appears in the container's `~/.aws/config` under its own name. **Claude Code** uses it through `AWS_PROFILE` in its managed settings (no login prompt); **Codex** through its built-in `amazon-bedrock` provider (OpenAI's models on the Bedrock Mantle endpoint `bedrock-mantle.<region>.api.aws`), set in `/etc/codex/requirements.toml`; `auth.model` sets its model, otherwise Codex picks its default.

The profile is not one of the session's AWS profiles: it keeps working after you revoke the session's access, and a session with `-p none` still gets it (and only it).

**The analyses on Nova.** With `auth: bedrock`, `analysis.engine` defaults to `bedrock`: the analyses run on Amazon Nova from your machine with `analysis.profile`, which never reaches the container and must differ from `agent_profile`. Models and permissions: [Analyses on Bedrock instead of Claude](reports.md#analyses-on-bedrock-instead-of-claude).

Not supported yet: Google Vertex AI, Microsoft Foundry, an Anthropic API key in the container, LLM gateways.

## The analysis login

With `auth: login` the analyses run in a sandbox on the login your sessions share, Claude's or Codex's, following the session's agents; for a session with no agent, `analysis.engine` (`claude` or `codex`) picks the CLI, or else the agent the configuration names (Claude Code when it names none) ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)).

For Claude on another account, put a token in `~/.cactus/analyzer-token` (mode `0600`): the output of `claude setup-token`, or an Anthropic API key; the file wins when it exists. Codex uses its shared login only. To spend no Claude or OpenAI tokens, use `analysis.engine: bedrock` with `analysis.profile`.

## How it works

[Signing in once](design/container.md#signing-in-once), in [Architecture and design](design/overview.md).
