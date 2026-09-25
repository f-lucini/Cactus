# Claude sign-in

Claude Code in the container needs a model. Choose one mode per user with `auth:` in the configuration, or in the Web UI's **Settings → Claude sign-in**.

| Mode | You do | The container gets |
|---|---|---|
| `login` (default) | Sign in once with a claude.ai plan (Pro, Max, Team, Enterprise) or a Claude Console account, from any session | The login, kept on your machine and copied into each workspace; every later session is signed in |
| `bedrock` | Prepare an AWS profile for Claude Code on Amazon Bedrock, and name it | That profile, in its `~/.aws/config` with short-lived credentials renewed with the session and deleted at stop. No claude.ai login is used |

**Topics**

- [Signing in with claude.ai](#signing-in-with-claudeai)
- [Using Amazon Bedrock](#using-amazon-bedrock)
- [The analysis login](#the-analysis-login)
- [Design notes](#design-notes)

## Signing in with claude.ai

```yaml
auth: login
```

In the first session, click the Claude icon in VS Code's sidebar and sign in. Cactus keeps the login in `~/.cactus/claude-auth/` and copies it into every workspace before its container starts; a token Claude Code refreshes in one container reaches the others within a second.

> **Note** Every session shares this login. Sign in with an account you are willing to use in every project you run with Cactus.

## Using Amazon Bedrock

```yaml
auth:
  mode: bedrock
  claude_profile: claude-bedrock          # host profile prepared for Claude Code, copied into the container
  region: us-east-1                       # optional: default is the Claude profile's region
  model: us.anthropic.claude-sonnet-4-6   # optional: pins the model
analysis:
  profile: ai-platform                    # host profile for the analyses on Nova, stays on your machine
```

Cactus expects Bedrock to be ready: it deploys, enables or subscribes nothing there. Before the first session:

1. **Prepare the Claude profile** in your `~/.aws/config`, dedicated to Claude Code: an SSO profile, a role profile (`role_arn`) or a `credential_process` whose credentials expire. Profiles with long-term access keys are refused. Its identity should be allowed to invoke the Claude models and nothing more: it reaches the container with all of its permissions.
2. **Make sure the Claude models answer in that account**: model access, the AWS Marketplace subscription and Anthropic's use-case form are done outside Cactus. A quick check from your machine:

   ```bash
   aws bedrock-runtime converse --profile claude-bedrock --region us-east-1 \
     --model-id us.anthropic.claude-sonnet-4-6 --messages '[{"role":"user","content":[{"text":"hi"}]}]'
   ```

3. Set `auth` as above and start a session. The extension's login prompt is turned off.

In the container the profile appears in `~/.aws/config` under its own name, with its region, and Claude Code uses it through `AWS_PROFILE` in its managed settings. It is independent of the session's AWS profiles: it must not be one of them, it keeps working after you revoke the session's AWS access, and a session with `-p none` still gets it (and only it).

**The analyses on Nova.** With Bedrock, `analysis.engine` defaults to `bedrock`: reports run on **Amazon Nova Lite**, and the review of permission requests and live monitoring on **Amazon Nova Micro**, as single calls from your machine with `analysis.profile`, the same prompts and checks. That profile never reaches the container, and must differ from `claude_profile`. It needs only `bedrock:InvokeModel` on those models through their `us.`, `eu.` or `apac.` inference profiles: Nova is available by default, and Cactus asks for no Marketplace subscription or model access for it. If Nova cannot be called (an SCP, a missing permission), the analysis reports the error. The same engine works with `auth: login` too, to keep the analyses off your Claude plan: see [Analyses on Bedrock instead of Claude](reports.md#analyses-on-bedrock-instead-of-claude).

Not supported yet: Google Vertex AI, Microsoft Foundry, an Anthropic API key in the container, LLM gateways.

## The analysis login

With `auth: login`, reports, reviews and monitoring use the same shared login. To use another account or an API key for them, put a token in `~/.cactus/analyzer-token` (mode `0600`): the output of `claude setup-token`, or an Anthropic API key. The file wins when it exists. To spend no Claude tokens on them at all, run them on Amazon Nova with `analysis.engine: bedrock` and `analysis.profile`.

## Design notes

- **Only temporary credentials reach the container.** With Bedrock, Cactus resolves the Claude profile on your machine and writes its temporary credentials, renewed before they expire, next to a profile of the same name in the session's read-only `~/.aws`. The profile's own configuration, your SSO cache and any keys stay on your machine, and so does `analysis.profile`. Cactus does not narrow the Claude profile: its permissions are what you gave it.
- **The login is copied, not mounted.** Each workspace gets its own copy, kept equal to the shared one by the host while the session runs.
