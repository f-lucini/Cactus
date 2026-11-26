# Agent sign-in

The agent needs a model. Choose how it reaches one with `auth:` (in the Web UI, *Local*'s bar: **Sign-in**, *Native* or *Bedrock*; its profile and model in *Local › Configure*).

| Mode | You do | The container gets |
|---|---|---|
| `login` (default) | Sign in once in a session. Claude Code: a claude.ai plan (Pro, Max, Team, Enterprise) or a Claude Console account. Codex: a ChatGPT plan or an OpenAI API key | The login, kept on your machine and shared by every session |
| `bedrock` | Prepare an AWS profile for Amazon Bedrock and name it | That profile, as short-lived credentials renewed with the session and deleted at stop |

Not supported yet: Google Vertex AI, Microsoft Foundry, an Anthropic API key in the container, LLM gateways.

## Signing in with a login

| | Claude Code | Codex (`agent: codex`) | Kiro's own AI (`ide: kiro`) |
|---|---|---|---|
| Sign in | The Claude icon in the session's sidebar | **Sign in with ChatGPT** in the Codex panel; with `agent_cli: true`, also `codex login --device-auth` or `--with-api-key` | In a session window, once you [trust the remote host](agents-and-editors.md#over-ssh) |
| Picked up at start from (`auth.host_login: share`) | `~/.claude` (or `$CLAUDE_CONFIG_DIR`); on WSL, also `%USERPROFILE%\.claude` | `~/.codex/auth.json` (or `$CODEX_HOME`); on WSL, also `%USERPROFILE%\.codex\auth.json` | `~/.aws/sso/cache/kiro-auth-token.json`; on WSL, also `%USERPROFILE%\.aws\sso\cache` |
| Kept in | `~/.cactus/claude-auth/` | `~/.cactus/codex-auth/auth.json` | `~/.cactus/kiro-auth/` |

- **Your own Claude Code stays signed in** (`auth.host_login: share`, the default): a login token can be refreshed only once, so when a session refreshes the login it started with, the copy on your computer would stop working and Claude Code there would ask you to sign in again. Cactus writes the newer login back into your `.credentials.json` (only its `claudeAiOauth`; your MCP servers' logins in that file stay as they are, and never reach a container), and only after Anthropic confirms it belongs to the account your Claude Code is signed in to (`oauthAccount` in `~/.claude.json`) with no fewer scopes. It never creates that file, nor signs you back in after you signed out. A Claude Code already running on your computer may still ask once if it refreshes from the tokens it holds in memory.
- **Codex signed in with ChatGPT** is kept signed in the same way: a newer login goes back into your `auth.json` (its `tokens` and `last_refresh`; an API key there stays as it is), only after OpenAI's userinfo endpoint confirms the token is one it issued to the same user, for the same ChatGPT account as your own login. Codex on an API key has nothing to refresh, and is left alone.
- **Kiro signed in with IAM Identity Center** needs none of this: its refresh token is not single-use (the same one goes on refreshing, seen across the shared copies), so a session's refresh leaves your computer's login working.
- **Keeping them apart** (`auth.host_login: separate`, *Settings › Agents › This computer's sign-in*): your computer's login is never read nor written; sign in once in a session, and every session shares that login.
- **macOS**: a Claude login in the Keychain is not read; sign in once in a session.
- **Codex**: the start says which login it used. With both agents, each keeps its own. The container needs no Cursor account.
- **Kiro with IAM Identity Center** (Kiro Enterprise): Cactus also takes the client registration the token names (`<hash>.json`), needed to refresh it, and nothing else from that cache. Refreshed tokens go to `~/.cactus/kiro-auth/`, never to your file. With the [allowlist](egress.md), it refreshes on `oidc.<region>.amazonaws.com`.

## Using Amazon Bedrock

```yaml
auth:
  mode: bedrock
  agent_profile: agent-bedrock            # host profile for the agent, copied into the container
  region: us-east-1                       # optional: default is the profile's region
  model: us.anthropic.claude-sonnet-4-6   # optional: pins the model
```

Cactus enables nothing in Bedrock. Before the first session:

1. **Prepare the profile** in `~/.aws/config`: SSO, a role (`role_arn`) or a `credential_process` whose credentials expire; long-term keys are refused. Allow it to invoke models, nothing more.
2. **Make the models answer** in that account: model access and, for Anthropic's models, the Marketplace subscription and use-case form. Test:

   ```bash
   aws bedrock-runtime converse --profile agent-bedrock --region us-east-1 \
     --model-id us.anthropic.claude-sonnet-4-6 --messages '[{"role":"user","content":[{"text":"hi"}]}]'
   ```

Claude Code then needs no login. Codex uses its `amazon-bedrock` provider: OpenAI's models on `bedrock-mantle.<region>.api.aws`, with `auth.model` or its default. A `-p none` session gets only this profile.

## The analysis login

The [analyses](reports.md#which-model-runs-the-analyses) on an agent sign in as your sessions do: the shared login (picked up as at a start, so `cactus scan` works before any session), or the agent's profile with `auth: bedrock`. For Nova, `analysis.profile` must differ from `agent_profile`.

- **A refused Claude login** (revoked, or barred by its organization): up to three other valid logins are tried (`~/.claude`, the workspaces' copies); the first that works becomes the shared one.
- **Claude on another account**: put `claude setup-token`'s output, or an Anthropic API key, in `~/.cactus/analyzer-token` (mode `0600`). It wins when present. Codex uses only its shared login.

## Security

- **A shared login is readable in every container**: the agent could use that account (Claude, Codex or Kiro). Use one you accept everywhere.
- **Model logins, not AWS access**: a Kiro Identity Center token is scoped to Kiro (Amazon Q and CodeWhisperer). Nothing else from your `~/.aws` reaches the container, and no AWS CLI SSO token. Kiro's replies are not journaled ([why](agents-and-editors.md#the-editors-own-ai)).
- **The Bedrock profile reaches the container with all its permissions**, not narrowed by a session policy, and keeps working after you revoke the session.

*How it works and why:* [Signing in once](design/container.md#signing-in-once).
