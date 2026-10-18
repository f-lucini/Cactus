# Network access

By default the container reaches the internet like any Docker container. With an **allowlist**, it reaches only AWS, the model, the editor's downloads, package registries if you want them, and your hosts. Everything else is refused and logged.

**In short:** set `egress.mode: allowlist`, add your project's hosts to `egress.allow`, and let the agent [ask](permission-requests.md#requests-for-a-host) for the rest.

## Turning on the allowlist

```yaml
egress:
  mode: allowlist
```

For one session: `--egress allowlist` or `--egress open`, or *Launch options › Network* in the Web UI. The agent is told which hosts it can reach, and to report a refused host rather than work around it.

## What is reachable

HTTPS on port 443 only, for the session's own agents and editor (a Kiro session with no agent reaches Kiro and AWS, not Anthropic or OpenAI):

| Group | Hosts |
|---|---|
| AWS | `*.amazonaws.com`, `*.api.aws`, minus a few names anyone can own ([below](#aws-names-refused-by-default)) |
| The model | With `auth: login`: `api.anthropic.com` and the Claude sign-in hosts (Claude Code); `api.openai.com`, `auth.openai.com`, `chatgpt.com` (Codex). On Bedrock, the AWS group (Codex's Mantle endpoint is under `*.api.aws`) |
| The editor | VS Code, Cursor: their server and marketplace. Kiro: its remote server, Open VSX, `runtime.*.kiro.dev` and `prod.us-east-1.auth.desktop.kiro.dev` for its own AI |
| Packages (`egress.packages`, on by default) | PyPI, npm, Yarn, the Terraform registry and HashiCorp releases |
| Git | The hosts in `git.credentials` ([Git security](git.md)) |
| Yours | `egress.allow` |

Plain HTTP, other ports and IP addresses are refused, and a built-in name must resolve to a public address (not your network or the instance metadata service). The AWS CLI and SDKs, git, curl, Terraform, pip and Python use the proxy on their own. Claude Code's telemetry and Terraform's version check are off.

## Adding and removing hosts

```yaml
egress:
  mode: allowlist
  allow:
    - github.com
    - "*.githubusercontent.com"
    - registry.corp.example        # may resolve to a private address
  deny:
    - marketplace.visualstudio.com # a built-in entry, taken back
  packages: false                  # drops PyPI, npm, Yarn and the Terraform registry
```

An entry is a host name, or `*.domain` for every name below it. **Deny wins over allow**, built-in hosts included. For one session, `--egress` adds to these lists ([syntax](cli.md#options)). In the Web UI (*Settings › Network and git*, or the start form), ✕ denies a built-in host or lifts a built-in deny (struck through); ↺ undoes it. During a session the agent can [ask for a host](permission-requests.md#requests-for-a-host).

### AWS names refused by default

Anyone can create these resources, so session data could leave through them disguised as AWS traffic:

| Refused | What it is |
|---|---|
| `*.compute.amazonaws.com`, `*.compute-1.amazonaws.com`, `*.compute.internal` | EC2 instance names |
| `*.elb.amazonaws.com`, `*.elb.*.amazonaws.com` | Load balancers (application and classic; network and gateway) |
| `*.execute-api.*.amazonaws.com` | API Gateway invoke URLs |
| `*.appsync-api.*.amazonaws.com` | AppSync endpoints |
| `*.es.amazonaws.com` | OpenSearch domains |

The APIs (`ec2.<region>.amazonaws.com`, `elasticloadbalancing.…`, `apigateway.…`) keep working; only the resources are refused, yours included. `allow` does not reopen them. To reach your own endpoint, list the entry exactly as above in `egress.undeny` (default `[]`; other values are an error), preferably for one session:

```bash
cactus start --egress 'undeny=*.execute-api.*.amazonaws.com' ~/proj
```

## Behind a company proxy

If your network reaches the internet only through its own proxy, name it with `egress.upstream: http://proxy.corp.example:8080` (or `--egress upstream=…`, or *Settings › Network and git* under the allowlist hosts). The session's proxy checks the allowlist, then connects through yours by host name. The analysis sandbox uses it too.

- **Only `http://HOST:PORT`**, without credentials: the setting is kept in the session's directory for its report.
- **A proxy that asks you to sign in** (password, NTLM, Kerberos) needs a local helper such as [Px](https://github.com/genotrance/px) or [Cntlm](https://cntlm.sourceforge.net/). On your machine, use `http://host.docker.internal:PORT`, with the helper listening on Docker's bridge address, not only `127.0.0.1`.
- **Open sessions** ignore `upstream` and get your Docker client's proxy settings (`proxies` in `~/.docker/config.json`).
- **Image pulls and builds** use the Docker engine's own proxy setting.

## Refused connections

A refused connection gets HTTP `403` and the reason (`example.org is not reachable from this session: not on this session's allowlist`). Every decision is logged in `~/.cactus/sessions/<id>/egress/log/egress.jsonl`. Refusals are a finding in the [activity report](reports.md#what-a-report-contains); refusals to many hosts (probing for a way out) raise a notification; with [live monitoring](reports.md#live-monitoring), one refusal gets the next window reviewed.

## The analysis sandbox

`egress.analysis: true` puts the analysis sandbox behind its own proxy, which reaches only the model: Anthropic's API for `analysis.engine: claude`, OpenAI's API and sign-in hosts for `codex`. `bedrock` (Nova) needs no sandbox: it is one Bedrock call from your machine. With `auth: bedrock`, the sandbox always runs behind it, holds the agent profile's credentials, and reaches only the Bedrock endpoints of the agent's region.

## Security

- **`open` is the riskier mode**: the agent, or a prompt injection, can send anything anywhere.
- **Every entry you add is a way out**, `undeny` entries and `*.domain` patterns most of all.
- **With `upstream`, your proxy checks where names lead**, not Cactus.
- **No DNS out**: a lookup cannot carry data, even on Docker Engine older than 26.0.0, 25.0.4 or 23.0.11 ([CVE-2024-29018](https://nvd.nist.gov/vuln/detail/CVE-2024-29018)); update Docker anyway.

### Limits

- **Allowed services are still a way out.** The proxy sees host names, not content (no TLS inspection): anyone can own an S3 bucket, and a request can name another site on the same CDN.
- **Copies inside AWS bypass the proxy**: add a [data perimeter](session-policies.md#keeping-data-in-your-accounts). Requests signed with keys the agent was handed, or presigned URLs, look like any AWS call.
- **A tool that ignores `HTTPS_PROXY`** gets no connection.

## How it works

The container's only route out is the session's proxy container. Design: [The network allowlist](design/container.md#the-network-allowlist).
