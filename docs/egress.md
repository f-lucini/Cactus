# Network access

The container reaches the whole internet by default, or only an allowlist: everything else is refused and logged.

<!-- cards -->
- 🌐 [Allowlist](#turning-on-the-allowlist): only AWS, the model, the editor, package registries and your hosts.
- 🚫 [Shared AWS names](#aws-names-refused-by-default): refused, so data cannot leave through them disguised as AWS traffic.
- 🔐 [No sign-in from the container](#aws-sign-in-blocked-by-default): `aws login`, `aws sso login` and OAuth to AWS cannot hand the agent credentials of its own, open network included.
- 🙋 [The agent asks](#letting-the-agent-reach-a-host): a host it needs comes to you as a request.
- 🔍 [Refusals logged](#refused-connections): and reported, with probing flagged.

**In short:** set `egress.mode: allowlist`, add your project's hosts to `egress.allow`, and let the agent [ask](permission-requests.md#requests-for-a-host) for the rest.

![The container's only way out is its session's proxy: allowed hosts pass, AWS endpoints anyone can own and everything else are refused](images/cactus-governance.png)

## Turning on the allowlist

```yaml
egress:
  mode: allowlist
```

One session: `--egress allowlist|open`, or *Options › Network*. The agent is told what it can reach, and to report a refusal rather than work around it.

The allowlist also turns on the [exfiltration guard](#exfiltration-guard) at `account`, since copies inside AWS (`aws s3 cp` to someone else's bucket) never pass the proxy. Choose another level with `egress.exfiltration_guard: off|org|account` (`org`: writes allowed in your AWS Organization), or `--egress exfiltration=LEVEL` for one session.

## What is reachable

HTTPS on port 443 only, for the session's own agents and editor (a Kiro session with no agent reaches Kiro and AWS, not Anthropic or OpenAI):

| Group | Hosts |
|---|---|
| AWS | `*.amazonaws.com`, `*.api.aws`, minus the names [anyone can own](#aws-names-refused-by-default) |
| The model | `api.anthropic.com` and the Claude sign-in hosts; `api.openai.com`, `auth.openai.com`, `chatgpt.com`. On Bedrock, the AWS group (Codex's Mantle endpoint is under `*.api.aws`) |
| The editor | Its server and marketplace. Kiro: its remote server, Open VSX, `runtime.*.kiro.dev`, `prod.us-east-1.auth.desktop.kiro.dev` and `oidc.*.amazonaws.com` for its own AI and sign-in |
| Packages (`egress.packages`, on) | PyPI, npm, Yarn, the Terraform registry, HashiCorp releases |
| Git | The hosts in `git.credentials` ([Git security](git.md)) |
| Yours | `egress.allow` |

Plain HTTP, other ports and IP addresses are refused; a built-in name must resolve to a public address (not your network or the instance metadata service). The AWS CLI and SDKs, git, curl, Terraform, pip, npm and Python use the proxy on their own, and so do the tools of [your own Dockerfile](container.md#your-own-dockerfile) that read the usual proxy variables. Claude Code's telemetry and Terraform's version check are off.

- **Terraform**: HashiCorp's providers (`hashicorp/aws`, `hashicorp/random`…) come from the registry and HashiCorp releases. A provider of another publisher, or a module whose source is GitHub, downloads from GitHub, which is not in the list: `terraform init` then fails, and the refused hosts (`github.com` and the one its downloads redirect to) are in the proxy's log and the session's alerts. Allow them ([below](#letting-the-agent-reach-a-host)) if you accept that the agent then reaches GitHub too.

## Letting the agent reach a host

Add the host to `egress.allow`, or let the agent [ask for it](permission-requests.md#requests-for-a-host) during the session.

```yaml
egress:
  mode: allowlist
  allow:
    - github.com
    - "*.githubusercontent.com"
    - registry.corp.example        # may resolve to a private address
  deny:
    - marketplace.visualstudio.com # a built-in entry, taken back
  packages: false                  # drops PyPI, npm, Yarn, Terraform
```

- **Entries**: a host name, or `*.domain` for every name below it. **Deny wins over allow**, built-in hosts included.
- **One session**: `--egress allow=…,deny=…` ([syntax](cli.md#options)).
- **Web UI**: *Guardrails › Network*, or the start form; ✕ denies a built-in host or lifts a built-in deny, ↺ undoes it.

### AWS names refused by default

Anyone can create these resources, so data could leave through them disguised as AWS traffic:

| Refused | What it is |
|---|---|
| `*.compute.amazonaws.com`, `*.compute-1.amazonaws.com`, `*.compute.internal` | EC2 instance names |
| `*.elb.amazonaws.com`, `*.elb.*.amazonaws.com` | Load balancers |
| `*.execute-api.*.amazonaws.com` | API Gateway invoke URLs |
| `*.appsync-api.*.amazonaws.com` | AppSync endpoints |
| `*.es.amazonaws.com` | OpenSearch domains |

The APIs (`ec2.<region>.amazonaws.com`…) keep working; only the resources are refused, yours included, and `allow` does not reopen them. To reach your own endpoint, list the entry exactly as above in `egress.undeny`, preferably for one session:

```bash
cactus start --egress 'undeny=*.execute-api.*.amazonaws.com' ~/proj
```

### AWS sign-in blocked by default

The agent's AWS access is the credentials Cactus issues, scoped and renewed on your computer. A sign-in from the container would give it credentials of its own, beyond the session's policy, its renewals and its revocation: `aws login` or `aws signup` (AWS's own instructions for agents suggest them when credentials are missing), `aws sso login`, an OAuth sign-in to the AWS MCP Server, an identity provider's token exchanged with AWS Sign-In (enterprise-managed authorization). Each needs you to approve in a browser, which is exactly what a prompt injection would ask of you. So the endpoints where a sign-in becomes credentials are refused, in both modes:

| Refused | What it is |
|---|---|
| `*.signin.aws.amazon.com`, `signin.*.amazonaws.com`, `signin.*.api.aws` (and `signin-fips.*`) | AWS Sign-In's API: `aws login`, `aws signup` and their refresh |
| `*.signin.aws` | Its OAuth server (AWS MCP Server, enterprise-managed authorization) |
| `portal.sso.*.amazonaws.com`, `portal.sso.*.api.aws` | IAM Identity Center's role credentials (`aws sso login`) |
| `oidc.*.amazonaws.com`, `oidc.*.api.aws` | IAM Identity Center's tokens, except with Kiro, whose own sign-in renews there |
| `signin.aws.amazon.com`, `*.awsapps.com`, `portal.aws.amazon.com` | The console's sign-in and sign-up pages |

Those outside `*.amazonaws.com` and `*.api.aws` are not on the allowlist anyway; listed here, an agent's request for them is returned without asking you.

- **With the allowlist** the proxy refuses them like the names above.
- **With `open`** the container resolves the regional API names (Sign-In's, its OAuth server's and `portal.sso`'s, for every commercial region) to nowhere, so `aws login` and its kind fail at once. A brake, not a wall: with an open network, a client that finds the address another way still gets through. Use the allowlist when it matters.
- **To lift one**, list it in `egress.undeny`, as above (in both modes). Cactus never needs them: its own sign-ins run on your computer.

The agent is also told never to sign in to AWS on its own, and the session's credentials are always [denied](session-policies.md#how-permissions-are-decided) the APIs that turn them into tokens of another kind.

## Exfiltration guard

Denies against moving data out through AWS's own APIs, which the allowlist cannot see, added to every profile's inline policy for its account. A network setting:

```yaml
egress:
  mode: allowlist
  exfiltration_guard: org     # off | org | account
```

| Level | Writes allowed to | Use it when |
|---|---|---|
| `off` | Anywhere | Open network, or a data perimeter of your own |
| `org` | Resources in any account of the session's AWS Organization | Copies between your accounts are part of the work |
| `account` | Resources in the profile's own account only | The default with the allowlist |

Unset, it is `account` when `egress.mode` is `allowlist` and `off` otherwise. For one session: `--egress exfiltration=LEVEL`, or *Options › Network* in the Web UI.

| Statement | Denies, at `org` and `account` |
|---|---|
| `DenyExfilWrite` | Writing outside the level's accounts: S3 objects (copies, uploads, exports other services write as the session), SQS messages, SNS publishes, Kinesis records, Lambda invocations, ECR image pushes |
| `DenyExfilShare` | Sharing your own data: S3 bucket and access point policies, ACLs, replication (S3 and ECR); AMI, EBS snapshot and RDS or Aurora snapshot permissions; ECR repository policies; AWS RAM shares |
| `DenyExfilFn` | Lambda permissions (functions and layers) for anything but an AWS service: no public function URL, no other account |

- **Only writes differ between the levels.** Sharing and Lambda permissions stay denied at both: IAM cannot say whom a policy or a snapshot permission grants, so a share inside your organization looks like a public one.
- **`org` never fails open.** A session or a resource whose account is in no organization gets `account`; a request with no resource account at all (an SNS text message) is denied at both levels.
- **About 600 characters** of the guards' layers ([size limits](session-policies.md#size-limits)).
- **It blocks infrastructure code** that writes bucket, access point or repository policies, ACLs or RAM shares; with `account`, copies to your other accounts too: a deny always wins.
- **A mitigation, not a perimeter.** Not covered: SQS and SNS policies (set as attributes), KMS grants and key policies, other services' resource policies, backup copies, log subscriptions, a public endpoint the agent deploys, and uploads signed with someone else's keys (presigned URLs), which only the allowlist can stop. For an organization, SCPs and resource control policies go further; for a list of your own, a [data perimeter](session-policies.md#keeping-data-in-your-accounts).

## Behind a company proxy

`egress.upstream: http://proxy.corp.example:8080` (`--egress upstream=…`, *Guardrails › Network*): the session's proxy checks the allowlist, then connects through yours. The analysis sandbox uses it too.

- **Only `http://HOST:PORT`**, without credentials in it (the setting is kept in the session's directory for its report).
- **A user name and password** (Basic sign-in) go in a file of yours, one line `USER:PASSWORD`, readable only by you (`chmod 600`), named by `egress.upstream_credentials: ~/.cactus/proxy-credentials`. It is read at each start and reaches only the session's proxy, which signs in to yours: never the session's directory or the work container.

  ```yaml
  egress:
    mode: allowlist
    upstream: http://proxy.corp.example:8080
    upstream_credentials: ~/.cactus/proxy-credentials
  ```
- **NTLM or Kerberos** need a local helper ([Px](https://github.com/genotrance/px), [Cntlm](https://cntlm.sourceforge.net/)) listening on Docker's bridge address, not only `127.0.0.1`: `http://host.docker.internal:PORT`.
- **Open sessions** use your Docker client's `proxies` (`~/.docker/config.json`); image pulls and builds, the engine's own proxy.

## Refused connections

A refused connection gets HTTP `403` with the reason (`example.org is not reachable from this session: not on this session's allowlist`). Every decision is logged in `~/.cactus/sessions/<id>/egress/log/egress.jsonl` and refusals are a [report](reports.md#what-a-report-contains) finding. Refusals to many hosts (probing) raise a notification; with [live monitoring](reports.md#live-monitoring), one refusal gets the next window reviewed.

## The analysis sandbox

`egress.analysis: true` puts the analysis sandbox behind a proxy that reaches only the model (Anthropic's or OpenAI's API). Nova needs no sandbox. With `auth: bedrock` the sandbox always runs behind it and reaches only Bedrock in the agent's region.

## Security

- **`open` is the riskier mode**: the agent, or a prompt injection, can send anything anywhere, and only its ordinary way to AWS sign-in is blocked.
- **Every entry you add is a way out**, `undeny` and `*.domain` most of all. With `upstream`, your proxy checks where names lead.
- **No DNS out**: a lookup cannot carry data, even on Docker Engine older than 26.0.0, 25.0.4 or 23.0.11 ([CVE-2024-29018](https://nvd.nist.gov/vuln/detail/CVE-2024-29018)); update Docker anyway.
- **Allowed services are still a way out**: the proxy sees host names, not content. Anyone can own an S3 bucket; a request can name another site on the same CDN.
- **Copies inside AWS bypass the proxy**: keep the [exfiltration guard](#exfiltration-guard) on (with `open`, set it yourself), or add a [data perimeter](session-policies.md#keeping-data-in-your-accounts). Presigned URLs, or keys the agent was handed, look like any AWS call.
- **A tool that ignores `HTTPS_PROXY`** gets no connection.

*How it works and why:* the container's only route out is the session's proxy container: [The network allowlist](design/container.md#the-network-allowlist).
