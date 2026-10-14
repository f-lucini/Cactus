# Agent sign-in

The agent, Claude Code or Codex, needs a model. Choose how with `auth:`, or in the Web UI's **Settings → Agent, editor and the container**.

| Mode | You do | The container gets |
|---|---|---|
| `login` (default) | Sign in once. Claude Code: a claude.ai plan (Pro, Max, Team, Enterprise) or a Claude Console account. Codex: a ChatGPT plan or an OpenAI API key | The login, kept on your machine and shared by every session |
| `bedrock` | Prepare an AWS profile for Amazon Bedrock, and name it | That profile, with short-lived credentials renewed with the session and deleted at stop |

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

Sign in from the Claude icon in the sidebar of the first session. Cactus keeps the login in `~/.cactus/claude-auth/`, and picks up one already on your machine at the next start: `~/.claude` (or `$CLAUDE_CONFIG_DIR`) and, on WSL, `%USERPROFILE%\.claude`. On macOS the login is in the Keychain, which Cactus does not read: sign in once in a session.

> **Note** Every session shares this login: use an account you are willing to use in every project.

## Signing in to Codex

```yaml
agent: codex
auth: login
```

In the first Codex session, choose **Sign in with ChatGPT** in the Codex panel, or, with `agent_cli: true`, run `codex login --device-auth` or `codex login --with-api-key` in the container's terminal. Cactus keeps it in `~/.cactus/codex-auth/auth.json`, and picks up one on your machine: `~/.codex/auth.json` (or `$CODEX_HOME`) and, on WSL, `%USERPROFILE%\.codex\auth.json`. The start says which one it used.

With both agents, each keeps its own login. The container needs no Cursor account.

## Kiro's own AI

With `ide: kiro`, Kiro's AI runs in the container once you trust the remote host ([Kiro](agents-and-editors.md#kiro)). Its login is shared too:

- It is picked up at the next start from `~/.aws/sso/cache/kiro-auth-token.json` (on WSL, also `%USERPROFILE%\.aws\sso\cache`), or you sign in to Kiro once in a session window.
- With an IAM Identity Center sign-in (Kiro Enterprise), Cactus also takes the client registration the token names (`<hash>.json`), which Kiro needs to refresh it. Nothing else there is read: not your AWS CLI's SSO tokens.
- Cactus keeps it in `~/.cactus/kiro-auth/`. A refreshed token goes there, never to your machine's file.

> **Note** Like the agents' logins, it is readable in the container: the agent could use your Kiro account. An Identity Center token is scoped to Kiro (Amazon Q and CodeWhisperer) and gives no access to your AWS accounts. The journal records Kiro's prompts and tool calls, not its replies ([The editor's own AI](agents-and-editors.md#the-editors-own-ai)).

With `egress: allowlist` ([Network access](egress.md)), an Identity Center token refreshes on `oidc.<region>.amazonaws.com`.

## Using Amazon Bedrock

```yaml
auth:
  mode: bedrock
  agent_profile: agent-bedrock            # host profile for the agent, copied into the container
  region: us-east-1                       # optional: default is the agent profile's region
  model: us.anthropic.claude-sonnet-4-6   # optional: pins the model
```

The old name `claude_profile` still works. Cactus enables nothing in Bedrock, so before the first session:

1. **Prepare the agent profile** in `~/.aws/config`: an SSO profile, a role profile (`role_arn`) or a `credential_process` whose credentials expire. Long-term keys are refused. Allow it to invoke the models and nothing more: it reaches the container with all of its permissions.
2. **Make sure the models answer in that account**: model access and, for Anthropic's models, the Marketplace subscription and use-case form. Test:

   ```bash
   aws bedrock-runtime converse --profile agent-bedrock --region us-east-1 \
     --model-id us.anthropic.claude-sonnet-4-6 --messages '[{"role":"user","content":[{"text":"hi"}]}]'
   ```

3. Set `auth` as above.

Claude Code uses it with no login prompt. Codex uses its `amazon-bedrock` provider: OpenAI's models on `bedrock-mantle.<region>.api.aws`, with `auth.model` or its default.

It is not one of the session's AWS profiles: it keeps working after you revoke the session's access, and a `-p none` session gets only it.

**The analyses** sign in the same way: the agent's CLI in the analysis sandbox runs on Bedrock with this profile's temporary credentials. To run them on Amazon Nova instead, set `analysis.profile`, a host profile of their own that must differ from `agent_profile` ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)).

Not supported yet: Google Vertex AI, Microsoft Foundry, an Anthropic API key in the container, LLM gateways.

## The analysis login

The analyses on the agent run in a sandbox signed in as your sessions are: on their shared login with `auth: login` (picked up from your machine as at a session's start, so `cactus scan` works before any session), on the agent's profile with `auth: bedrock` ([Which model runs the analyses](reports.md#which-model-runs-the-analyses)).

If the API refuses that Claude login (revoked, or not allowed by its organization), the analysis tries up to three other valid logins on your machine (`~/.claude`, the workspaces' copies), and the first that works becomes the shared login.

For Claude on another account, put the output of `claude setup-token`, or an Anthropic API key, in `~/.cactus/analyzer-token` (mode `0600`). The file wins when it exists. Codex uses only its shared login. To spend no Claude or OpenAI tokens, use `analysis.engine: bedrock`.

## How it works

[Signing in once](design/container.md#signing-in-once), in [Architecture and design](design/overview.md).
