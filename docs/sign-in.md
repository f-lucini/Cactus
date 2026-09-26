# Agent sign-in

The agent in the container, Claude Code or Codex (see [Agents and editors](agents-and-editors.md)), needs a model. Choose one mode per user with `auth:` in the configuration, or in the Web UI's **Settings → Agent, editor and the container**.

| Mode | You do | The container gets |
|---|---|---|
| `login` (default) | Sign in once from any session: a claude.ai plan (Pro, Max, Team, Enterprise) or a Claude Console account for Claude Code; a ChatGPT plan or an OpenAI API key for Codex | The login, kept on your machine and copied into each workspace; every later session is signed in |
| `bedrock` | Prepare an AWS profile for the agent on Amazon Bedrock, and name it | That profile, in its `~/.aws/config` with short-lived credentials renewed with the session and deleted at stop. No sign-in of the agent's own is used |

**Topics**

- [Signing in with claude.ai](#signing-in-with-claudeai)
- [Signing in to Codex](#signing-in-to-codex)
- [Using Amazon Bedrock](#using-amazon-bedrock)
- [The analysis login](#the-analysis-login)
- [Design notes](#design-notes)

## Signing in with claude.ai

```yaml
auth: login
```

In the first session, click the Claude icon in the editor's sidebar and sign in. Cactus keeps the login in `~/.cactus/claude-auth/` and copies it into every workspace before its container starts; a token Claude Code refreshes in one container reaches the others within a second.

> **Note** Every session shares this login. Sign in with an account you are willing to use in every project you run with Cactus.

## Signing in to Codex

```yaml
agent: codex
auth: login
```

In the first Codex session, open the Codex panel and choose **Sign in with ChatGPT** (the editor forwards the sign-in page's local callback into the container), or, with `agent_cli: true`, run `codex login --device-auth` in the container's terminal; `codex login --with-api-key` stores an OpenAI API key instead. Cactus keeps the login in `~/.cactus/codex-auth/auth.json` and shares it between workspaces the same way as Claude's; a login already made on your machine (`~/.codex/auth.json`) is picked up too.

With `egress: allowlist`, Codex reaches `chatgpt.com`, `auth.openai.com` and `api.openai.com`.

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

`agent_profile` was called `claude_profile`; files that still say so keep working. Cactus expects Bedrock to be ready: it deploys, enables or subscribes nothing there. Before the first session:

1. **Prepare the agent profile** in your `~/.aws/config`, dedicated to the agent: an SSO profile, a role profile (`role_arn`) or a `credential_process` whose credentials expire. Profiles with long-term access keys are refused. Its identity should be allowed to invoke the models and nothing more: it reaches the container with all of its permissions.
2. **Make sure the models answer in that account**: model access (and for Anthropic's models the AWS Marketplace subscription and Anthropic's use-case form) is done outside Cactus. A quick check from your machine for Claude:

   ```bash
   aws bedrock-runtime converse --profile agent-bedrock --region us-east-1 \
     --model-id us.anthropic.claude-sonnet-4-6 --messages '[{"role":"user","content":[{"text":"hi"}]}]'
   ```

3. Set `auth` as above and start a session.

In the container the profile appears in `~/.aws/config` under its own name, with its region:

- **Claude Code** uses it through `AWS_PROFILE` in its managed settings, and the extension's login prompt is turned off.
- **Codex** uses its built-in `amazon-bedrock` provider (OpenAI's models on Bedrock, through the Bedrock Mantle endpoint `bedrock-mantle.<region>.api.aws`), selected with that profile and region in `/etc/codex/requirements.toml`, which a user or project `config.toml` cannot override. `auth.model` sets its model; without it Codex picks its default for Bedrock.

The profile is independent of the session's AWS profiles: it must not be one of them, it keeps working after you revoke the session's AWS access, and a session with `-p none` still gets it (and only it).

**The analyses on Nova.** With Bedrock, `analysis.engine` defaults to `bedrock`: reports run on **Amazon Nova Lite**, and the review of permission requests and live monitoring on **Amazon Nova Micro**, as single calls from your machine with `analysis.profile`, the same prompts and checks. That profile never reaches the container, and must differ from `agent_profile`. It needs only `bedrock:InvokeModel` on those models through their `us.`, `eu.` or `apac.` inference profiles: Nova is available by default, and Cactus asks for no Marketplace subscription or model access for it. If Nova cannot be called (an SCP, a missing permission), the analysis reports the error. The same engine works with `auth: login` too, to keep the analyses off your Claude plan: see [Analyses on Bedrock instead of Claude](reports.md#analyses-on-bedrock-instead-of-claude).

Not supported yet: Google Vertex AI, Microsoft Foundry, an Anthropic API key in the container, LLM gateways.

## The analysis login

The analyses run Claude in a sandbox (or Nova, above), whatever the agent. With `auth: login` and Claude Code, reports, reviews and monitoring use the same shared login. To use another account or an API key for them, or to run them in Codex sessions, put a token in `~/.cactus/analyzer-token` (mode `0600`): the output of `claude setup-token`, or an Anthropic API key. The file wins when it exists. To spend no Claude tokens on them at all, run them on Amazon Nova with `analysis.engine: bedrock` and `analysis.profile`.

## Design notes

- **Only temporary credentials reach the container.** With Bedrock, Cactus resolves the agent profile on your machine and writes its temporary credentials, renewed before they expire, next to a profile of the same name in the session's read-only `~/.aws`. The profile's own configuration, your SSO cache and any keys stay on your machine, and so does `analysis.profile`. Cactus does not narrow the agent profile: its permissions are what you gave it.
- **The login is copied, not mounted.** Each workspace gets its own copy, kept equal to the shared one by the host while the session runs; the one that expires last wins (Claude's `expiresAt`, the expiry of Codex's access token), and a logged-out file never replaces a login.
