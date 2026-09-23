# Claude sign-in

Claude Code in the container needs a model. Choose one mode per user with `auth:` in the configuration, or in the Web UI's **Settings → Claude sign-in**.

| Mode | You do | The container gets |
|---|---|---|
| `login` (default) | Sign in once with a claude.ai plan (Pro, Max, Team, Enterprise) or a Claude Console account, from any session | The login, kept on your machine and copied into each workspace; every later session is signed in |
| `bedrock` | Point Cactus at an AWS account where Amazon Bedrock serves the Claude models | Short-lived credentials that can only invoke Claude models, renewed with the session and deleted at stop. No claude.ai login is used |

**Topics**

- [Signing in with claude.ai](#signing-in-with-claudeai)
- [Using Amazon Bedrock](#using-amazon-bedrock)
- [Enabling the models on Bedrock](#enabling-the-models-on-bedrock)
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
  profile: ai-platform                    # host profile of the account that serves Bedrock
  region: us-east-1                       # optional: default is the profile's region
  model: us.anthropic.claude-sonnet-4-6   # optional: pins the model
```

1. Deploy the Cactus role in that account (the default `PowerUserAccess` ceiling allows Bedrock).
2. [Enable the models](#enabling-the-models-on-bedrock).
3. Set `auth` as above and start a session. The extension's login prompt is turned off.

The Bedrock profile is independent of the session's AWS profiles: a session with `-p none` still gets Claude on Bedrock.

With Bedrock, reports run on **Amazon Nova Lite**, and the review of permission requests and live monitoring on **Amazon Nova Micro**, as single calls from your machine with the same prompts and checks. The permission set of `auth.profile` needs `bedrock:InvokeModel` on those models (through their `us.`, `eu.` or `apac.` inference profiles).

## Enabling the models on Bedrock

The models are available by default in the commercial regions. What remains:

- **Nova** (reports, reviews, monitoring): nothing, as long as no SCP denies `bedrock:InvokeModel` on it.
- **Claude**: the model's AWS Marketplace subscription is started by Bedrock on the first call from a session; the account needs a valid payment method.
- **Once, by hand: Anthropic's first-time-use form**, per account, or once from the management account for the whole organization. In the Bedrock console: *Model catalog* → an Anthropic model → *Submit use case details*. Or:

  ```bash
  cat > form.json <<'JSON'
  {"companyName": "Example Ltd", "companyWebsite": "https://example.com", "intendedUsers": "0",
   "industryOption": "Technology", "otherIndustryOption": "", "useCases": "Coding assistant for our developers"}
  JSON
  aws bedrock put-use-case-for-model-access --form-data "$(base64 -w0 form.json)" --profile <management>
  ```

  `intendedUsers`: `0` internal, `1` external, `2` both.

To keep an account on approved models only, deny `bedrock:InvokeModel` on the others with an SCP; denying `aws-marketplace:Subscribe` alone does not stop the automatic subscription.

Not supported yet: Google Vertex AI, Microsoft Foundry, an Anthropic API key in the container, LLM gateways.

## The analysis login

With `auth: login`, reports, reviews and monitoring use the same shared login. To use another account or an API key for them, put a token in `~/.cactus/analyzer-token` (mode `0600`): the output of `claude setup-token`, or an Anthropic API key. The file wins when it exists.

## Design notes

- **No host credentials in the container.** With Bedrock, Cactus assumes the Cactus role in the Bedrock account with a session policy that only invokes Claude models (and their first-use subscription, through Bedrock only), and delivers the result read-only. Your SSO login and `~/.aws` stay on your machine.
- **The login is copied, not mounted.** Each workspace gets its own copy, kept equal to the shared one by the host while the session runs.
