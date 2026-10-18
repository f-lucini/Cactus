# Network access

By default the container reaches the internet like any Docker container. With an **allowlist**, it reaches only AWS, the model, the editor's downloads, package registries if you want them, and your own hosts. Everything else is refused and logged.

**In short:** set `egress.mode: allowlist`, or start with `--egress allowlist`. Add your project's hosts to `egress.allow`; the agent [asks you](permission-requests.md#requests-for-a-host) for others.

## Turning on the allowlist

```yaml
egress:
  mode: allowlist
```

For one session, use `--egress allowlist` or `--egress open`, or *Launch options › Network* in the Web UI's start form. The agent is told which hosts it can reach, and to report a refused host rather than work around it.

## What is reachable

Only HTTPS on port 443, and only for the session's own agents and editor. For example, a Kiro session with no agent reaches Kiro and AWS, not Anthropic or OpenAI.

| Group | Hosts |
|---|---|
| AWS | `*.amazonaws.com`, `*.api.aws`, minus a few names anyone can own ([below](#aws-names-refused-by-default)) |
| The model | With `auth: login`: `api.anthropic.com` and the Claude sign-in hosts (Claude Code); `api.openai.com`, `auth.openai.com`, `chatgpt.com` (Codex). On Bedrock, the AWS group (Codex's Mantle endpoint is under `*.api.aws`) |
| The editor | VS Code, Cursor: their server and marketplace. Kiro: its remote server, Open VSX, `runtime.*.kiro.dev` and `prod.us-east-1.auth.desktop.kiro.dev` for its own AI |
| Packages (`egress.packages`, on by default) | PyPI, npm, Yarn, the Terraform registry and HashiCorp releases |
| Git | The hosts in `git.credentials` ([Git security](git.md)) |
| Yours | `egress.allow` |

- **Refused**: plain HTTP, other ports and IP addresses.
- **Public addresses only for built-in names**: a built-in name must not resolve to your network or to the instance metadata service.
- **Tools that just work**: the AWS CLI and SDKs, git, curl, Terraform, pip and Python pick up the proxy on their own.
- **Turned off**: Claude Code's telemetry and Terraform's version check.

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

An entry is a host name, or `*.domain` for every name below it. **Deny wins over allow**, for built-in hosts too.

**For one session**, `--egress` takes the same entries as items, added to the file's lists ([Command line](cli.md#options)): `--egress allowlist,allow=registry.example.com`, `--egress deny=marketplace.visualstudio.com` or `--egress packages=false`.

**In the Web UI** (*Settings › Network and git*, or the start form), hover a built-in host and click ✕ to deny it, or click a built-in deny entry to lift it. It is then struck through; ↺ gives it back.

**During a session**, the agent can ask with `cactus-perm` for a host it is refused. You approve it for the session or for the workspace ([Requests for a host](permission-requests.md#requests-for-a-host)).

### AWS names refused by default

In allowlist mode these names are refused. They belong to whoever creates the resource, so anyone could make one and send session data to it, disguised as AWS traffic.

| Refused | What it is |
|---|---|
| `*.compute.amazonaws.com`, `*.compute-1.amazonaws.com`, `*.compute.internal` | EC2 instance names |
| `*.elb.amazonaws.com` | Load balancers |
| `*.execute-api.*.amazonaws.com` | API Gateway invoke URLs |
| `*.appsync-api.*.amazonaws.com` | AppSync endpoints |

The APIs themselves have other names (`ec2.<region>.amazonaws.com`, `elasticloadbalancing.<region>.amazonaws.com`, `apigateway.<region>.amazonaws.com`) and keep working. Only the resources are refused, yours included.

`allow` does not reopen these names. To reach your own endpoint, list the entry, exactly as above, in `egress.undeny` (default `[]`; any other value is an error):

```yaml
egress: {mode: allowlist, undeny: ["*.execute-api.*.amazonaws.com"]}
```

For one session: `cactus start --egress 'undeny=*.execute-api.*.amazonaws.com' ~/proj`. **Anyone can own such an endpoint, so data can leave through it.** Lift only what you need, preferably for one session.

## Behind a company proxy

If your network reaches the internet only through a proxy of its own, name it:

```yaml
egress:
  mode: allowlist
  upstream: http://proxy.corp.example:8080
```

For one session: `--egress upstream=http://proxy.corp.example:8080`. In the Web UI: *Settings › Network and git*, under the allowlist hosts.

The session's proxy still checks the allowlist first. It then opens the connection through your proxy, by host name. Your proxy resolves the name, so the check that a built-in name leads to a public address becomes its job, and its own rules apply on top. The analysis sandbox's proxy goes through it too.

- **Only `http://HOST:PORT`**, with no user name or password. The setting is written into the session's directory, which is kept after the session for its report.
- **A proxy that asks you to sign in** (a password, NTLM, Kerberos) needs a local helper that signs in for you, such as [Px](https://github.com/genotrance/px) or [Cntlm](https://cntlm.sourceforge.net/). Point `upstream` at it. For a helper on your own machine, use `http://host.docker.internal:PORT`, and have the helper listen on Docker's bridge address, not only on `127.0.0.1`.
- **Open sessions** (`egress: open`) do not use `upstream`. The container gets your Docker client's proxy settings, if you set them (`proxies` in `~/.docker/config.json`).
- **Docker itself** pulls and builds images through the proxy configured for the Docker engine, not this one. See Docker's documentation.

## Refused connections

A refused connection gets HTTP `403` and the reason, such as `example.org is not reachable from this session: not on this session's allowlist`.

Every decision is logged in `~/.cactus/sessions/<id>/egress/log/egress.jsonl`. Refusals are a finding in the [activity report](reports.md#what-a-report-contains). Refusals to many hosts (an agent probing for a way out) raise a notification. With [live monitoring](reports.md#live-monitoring), one refusal gets the next window reviewed.

## The analysis sandbox

The reports and live monitoring run the model in an analysis sandbox. To put it behind its own proxy:

```yaml
egress:
  analysis: true
```

That proxy reaches only the model: Anthropic's API for `analysis.engine: claude`, OpenAI's API and sign-in hosts for `codex`. With `bedrock` (Nova) there is no sandbox: it is one Bedrock call from your machine.

With `auth: bedrock`, the sandbox always runs behind the proxy, whatever `egress.analysis` says. It then holds the agent profile's credentials, and reaches only the Bedrock endpoints of the agent's region.

## Security

- **No way out but the proxy**: the container has no route out, so the limit holds even for a tool that ignores the proxy.
- **No DNS out**: names resolve only on the container's own network. The proxy resolves a name once the allowlist allows it, so a lookup cannot carry data out. This also holds on Docker Engine releases older than 26.0.0, 25.0.4 and 23.0.11, which let a container on an internal network resolve any name ([CVE-2024-29018](https://nvd.nist.gov/vuln/detail/CVE-2024-29018)); update Docker anyway.
- **`open` is the riskier mode**: the agent, or a prompt injection, can send anything anywhere.
- **Every entry you add is a way out**: hosts, `*.domain` patterns and `undeny` entries alike.

### Limits

- **Allowed services are still a way out.** The proxy sees host names, not content: there is no TLS inspection. Anyone can own an S3 bucket, and a request can name another site on the same CDN.
- **Copies inside AWS bypass the proxy.** `aws s3 cp` to someone else's bucket never passes through it as data. Add a data perimeter to the session policy: [Keeping data in your accounts](session-policies.md#keeping-data-in-your-accounts).
- **Other keys look like any AWS call.** Nothing here stops a request signed with keys the agent was handed, or a presigned URL.
- **HTTPS through the proxy only.** A tool that ignores `HTTPS_PROXY` gets no connection.
- **A company proxy that asks for a sign-in** needs a local helper ([above](#behind-a-company-proxy)).

## How it works

The container's only neighbour on its internal network is the session's proxy, which checks, resolves and connects. Design: [The network allowlist](design/container.md#the-network-allowlist), in [Architecture and design](design/overview.md).
