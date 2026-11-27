# Agent sign-in

The agent needs a model. Choose how it reaches one with `auth:` (in the Web UI, *Local*'s bar: **Sign-in**, *Native* or *Bedrock*; its profile and model in *Local › Configure*).

| Mode | You do | The container gets |
|---|---|---|
| `login` (default) | Sign in once in a session. Claude Code: a claude.ai plan (Pro, Max, Team, Enterprise) or a Claude Console account. Codex: a ChatGPT plan or an OpenAI API key | The login, kept on your machine and shared by every session |
| `bedrock` | Prepare an AWS profile for Amazon Bedrock and name it | That profile's credentials, scoped down to calling models, renewed with the session and deleted at stop |

Not supported yet: Google Vertex AI, Microsoft Foundry, an Anthropic API key in the container, LLM gateways.

## Signing in with a login

| | Claude Code | Codex (`agent: codex`) | Kiro's own AI (`ide: kiro`) |
|---|---|---|---|
| Sign in | The Claude icon in the session's sidebar | **Sign in with ChatGPT** in the Codex panel; with `agent_cli: true`, also `codex login --device-auth` or `--with-api-key` | In a session window, once you [trust the remote host](agents-and-editors.md#over-ssh) |
| Picked up at start from (only with `auth.host_login: share`) | `~/.claude` (or `$CLAUDE_CONFIG_DIR`); on WSL, also `%USERPROFILE%\.claude` | `~/.codex/auth.json` (or `$CODEX_HOME`); on WSL, also `%USERPROFILE%\.codex\auth.json` | `~/.aws/sso/cache/kiro-auth-token.json`; on WSL, also `%USERPROFILE%\.aws\sso\cache` |
| Kept in | `~/.cactus/claude-auth/` | `~/.cactus/codex-auth/auth.json` | `~/.cactus/kiro-auth/` |

- **Separate by default** (`auth.host_login: separate`): your computer's logins are never read nor written. Sign in once in a session (Claude Code, Codex, Kiro's own AI); every session then shares that login.
- **Sharing your computer's login** (`auth.host_login: share`, *Settings › Agents › This computer's sign-in*) saves that first sign-in and keeps your own Claude Code and Codex signed in: a login token can be refreshed only once, so Cactus writes a newer login made in a session back into your `.credentials.json` (only its `claudeAiOauth`; your MCP servers' logins there stay as they are) or Codex's `auth.json`, and only after Anthropic or OpenAI confirms the access token belongs to the account you are signed in to. It never creates that file, nor signs you back in after you signed out. A Claude Code already running on your computer may still ask once ([why](design/container.md#signing-in-once)). Codex on an API key is left alone; Kiro signed in with IAM Identity Center needs no writing back (its refresh token is not single-use).
- **The risk of `share`**: the refresh token written beside the confirmed access token cannot be checked without spending it. A session can pair a good access token with a refresh token of an account its author controls; your Claude Code or Codex then switches to that account at its next refresh, and that account's owner may see what you do with it. Cactus checks the login again after each refresh on your computer and raises a high alert if the account changed, but only after the fact. Use `share` only for workspaces whose code and agent you trust; with `separate` none of this can happen.
- **`cactus scan` before any session**: with `separate` there is no login yet for the analyses on an agent; sign in in a session once, or use `~/.cactus/analyzer-token` (below).
- **macOS**: a Claude login in the Keychain is not read; sign in once in a session.
- **Codex**: the start says which login it used. With both agents, each keeps its own. The container needs no Cursor account.
- **Kiro with IAM Identity Center** (Kiro Enterprise): Cactus also takes the client registration the token names (`<hash>.json`), needed to refresh it, and nothing else from that cache. Refreshed tokens go to `~/.cactus/kiro-auth/`, never to your file. With the [allowlist](egress.md), it refreshes on `oidc.<region>.amazonaws.com`.

## Using Amazon Bedrock

```yaml
auth:
  mode: bedrock
  agent_profile: agent-bedrock            # host profile for the agent, scoped down to calling models in the container
  region: us-east-1                       # optional: default is the profile's region
  model: us.anthropic.claude-sonnet-4-6   # optional: pins the model
```

Cactus enables nothing in Bedrock. Before the first session:

1. **Prepare the profile** in `~/.aws/config`: SSO, a role (`role_arn`) or a `credential_process` whose credentials expire; long-term keys are refused. Allow it to invoke models and `sts:GetScopedCredentials`, which Cactus uses to narrow what reaches the container to calling models.
2. **Make the models answer** in that account: model access and, for Anthropic's models, the Marketplace subscription and use-case form. Test:

   ```bash
   aws bedrock-runtime converse --profile agent-bedrock --region us-east-1 \
     --model-id us.anthropic.claude-sonnet-4-6 --messages '[{"role":"user","content":[{"text":"hi"}]}]'
   ```

Claude Code then needs no login. Codex uses its `amazon-bedrock` provider: OpenAI's models on `bedrock-mantle.<region>.api.aws`, with `auth.model` or its default. A `-p none` session gets only this profile.

## The analysis login

The [analyses](reports.md#which-model-runs-the-analyses) on an agent sign in as your sessions do: the shared login (picked up as at a start, so with `auth.host_login: share` `cactus scan` works before any session), or the agent's profile with `auth: bedrock`. For Nova, `analysis.profile` must differ from `agent_profile`.

- **A refused Claude login** (revoked, or barred by its organization): up to three other valid logins are tried; the first that works becomes the shared one.
- **Claude on another account**: put `claude setup-token`'s output, or an Anthropic API key, in `~/.cactus/analyzer-token` (mode `0600`). It wins when present. Codex uses only its shared login.

## Security

- **A shared login is readable in every container**: the agent could use that account (Claude, Codex or Kiro). Use one you accept everywhere.
- **Model logins, not AWS access**: a Kiro Identity Center token is scoped to Kiro (Amazon Q and CodeWhisperer). Nothing else from your `~/.aws` reaches the container, and no AWS CLI SSO token. Kiro's replies are not journaled ([why](agents-and-editors.md#the-editors-own-ai)).
- **The Bedrock profile reaches the container scoped down to calling models**: Bedrock's and Mantle's inference, the inference profiles and model list, and a model's Marketplace subscription made through Bedrock; nothing else, whatever the profile itself may do. Half an hour at a time, renewed with the session; it is not the session's AWS access, so it keeps working after you revoke the session, until you stop it. The analysis sandbox gets it the same way.
- **If the profile may not call `sts:GetScopedCredentials`** (its permissions or an SCP), it reaches the container with all its permissions, as the start warns: allow it, or keep the profile to invoking models.

*How it works and why:* [Signing in once](design/container.md#signing-in-once).
