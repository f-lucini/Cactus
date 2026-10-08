# Network access

By default the container reaches the internet like any Docker container. With an **allowlist**, it reaches only AWS, the model, the editor's downloads, package registries if you want them, and your hosts; everything else is refused and logged.

**Topics**

- [Turning on the allowlist](#turning-on-the-allowlist)
- [What is reachable](#what-is-reachable)
- [Adding and removing hosts](#adding-and-removing-hosts)
- [Behind a company proxy](#behind-a-company-proxy)
- [Refused connections](#refused-connections)
- [The analysis sandbox](#the-analysis-sandbox)
- [Limits](#limits)
- [How it works](#how-it-works)

## Turning on the allowlist

```yaml
egress:
  mode: allowlist
```

For one session: `--egress allowlist` or `--egress open`, or **Launch options → Network** in the Web UI's start form. The agent is told which hosts it can reach, and to report a refused host rather than work around it.

## What is reachable

HTTPS only (port 443), for the session's own agents and editor: a Kiro session with no agent reaches Kiro and AWS, not Anthropic or OpenAI.

| Group | Hosts |
|---|---|
| AWS | `*.amazonaws.com`, `*.api.aws`, minus a few names anyone can own ([below](#aws-names-refused-by-default)) |
| The model | With `auth: login`: `api.anthropic.com` and the Claude sign-in hosts (Claude Code); `api.openai.com`, `auth.openai.com`, `chatgpt.com` (Codex). On Bedrock, the AWS group (Codex's Mantle endpoint is under `*.api.aws`) |
| The editor | VS Code, Cursor: their server and marketplace. Kiro: its remote server, Open VSX, `runtime.*.kiro.dev` and `prod.us-east-1.auth.desktop.kiro.dev` for its own AI |
| Packages (`egress.packages`, on by default) | PyPI, npm, Yarn, the Terraform registry and HashiCorp releases |
| Git | The hosts in `git.credentials` ([Git security](git.md)) |
| Yours | `egress.allow` |

Plain HTTP, other ports and IP addresses are refused. A built-in name must resolve to a public address, not your network or the instance metadata service. The AWS CLI and SDKs, git, curl, Terraform, pip and Python pick up the proxy on their own. Claude Code's telemetry and Terraform's version check are off.

Names do not resolve in the container, except its own network's (the proxy's): the proxy resolves a name, and only once the allowlist allows it. So a DNS lookup cannot carry data out either. This also holds on Docker Engine releases older than 26.0.0, 25.0.4 and 23.0.11, which let a container on an internal network resolve any name ([CVE-2024-29018](https://nvd.nist.gov/vuln/detail/CVE-2024-29018)); update Docker anyway.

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

For one session, `--egress` takes them as items, added to the file's lists ([Command line](cli.md#options)): `--egress allowlist,allow=registry.example.com`, `--egress deny=marketplace.visualstudio.com` or `--egress packages=false`.

In the Web UI (**Settings → Network and git**, or the start form), hover a built-in host and click ✕ to deny it, or a built-in deny entry to lift it. It is then struck through; ↺ gives it back.

During a session, the agent can ask for a host it is refused with `cactus-perm`; you approve it for the session or for the workspace ([Requests for a host](permission-requests.md#requests-for-a-host)).

### AWS names refused by default

In allowlist mode these names are refused. They belong to whoever creates the resource, so anyone could make one and send session data to it, disguised as AWS traffic.

| Refused | What it is |
|---|---|
| `*.compute.amazonaws.com`, `*.compute-1.amazonaws.com`, `*.compute.internal` | EC2 instance names |
| `*.elb.amazonaws.com` | Load balancers |
| `*.execute-api.*.amazonaws.com` | API Gateway invoke URLs |
| `*.appsync-api.*.amazonaws.com` | AppSync endpoints |

The APIs themselves have other names (`ec2.<region>.amazonaws.com`, `elasticloadbalancing.<region>.amazonaws.com`, `apigateway.<region>.amazonaws.com`) and keep working; only the resources are refused, yours included. `allow` does not reopen them. To reach your own endpoint, list the entry, exactly as above, in `egress.undeny` (default `[]`; other values are an error):

```yaml
egress: {mode: allowlist, undeny: ["*.execute-api.*.amazonaws.com"]}
```

For one session: `cactus start --egress 'undeny=*.execute-api.*.amazonaws.com' ~/proj`. **Anyone can own such an endpoint, so data can leave through it**: lift only what you need, preferably for one session.

## Behind a company proxy

If your network reaches the internet only through a proxy of its own, name it:

```yaml
egress:
  mode: allowlist
  upstream: http://proxy.corp.example:8080
```

The session's proxy still checks the allowlist first, then opens the connection through yours, by host name. Your proxy resolves the name (on such networks it is often the only one that can), so the check that a built-in name leads to a public address becomes its job; its own rules apply on top. The analysis sandbox's proxy goes through it too.

For one session: `--egress upstream=http://proxy.corp.example:8080`. In the Web UI: **Settings → Network and git**, under the allowlist hosts.

- **Only `http://HOST:PORT`**, without a user name or password: the setting is written into the session's directory, which is kept after the session for its report. If your proxy asks you to sign in (a password, NTLM, Kerberos), run a local helper that signs in for you, such as [Px](https://github.com/genotrance/px) or [Cntlm](https://cntlm.sourceforge.net/), and point `upstream` at it. For a helper on your own machine use `http://host.docker.internal:PORT`, with the helper listening on Docker's bridge address rather than `127.0.0.1` only.
- **Open sessions** (`egress: open`) do not use it: the container gets the proxy settings of your Docker client, if you set them (`proxies` in `~/.docker/config.json`).
- **Docker itself** pulls and builds images with the proxy configured for the Docker engine, not this one: see Docker's documentation.

## Refused connections

A refused connection gets HTTP `403` and the reason (`example.org is not reachable from this session: not on this session's allowlist`). Every decision is logged in `~/.cactus/sessions/<id>/egress/log/egress.jsonl`. Refusals are a finding in the [activity report](reports.md#what-a-report-contains). Refusals to many hosts (an agent probing for a way out) raise a notification. With [live monitoring](reports.md#live-monitoring), one refusal gets the next window reviewed.

## The analysis sandbox

```yaml
egress:
  analysis: true
```

puts the analysis sandbox behind its own proxy, which reaches only the model: Anthropic's API for `analysis.engine: claude`, OpenAI's API and sign-in hosts for `codex`. `bedrock` (Nova) has no sandbox: it is one Bedrock call from your machine.

With `auth: bedrock` the sandbox always runs behind it, whatever `egress.analysis` says, and reaches only the Bedrock endpoints of the agent's region: it then holds the agent profile's credentials.

## Limits

- **Allowed services are still a way out.** The proxy sees host names, not content (no TLS inspection). Anyone can own an S3 bucket, and a request can name another site on the same CDN. Against copies made with the session's own credentials (`aws s3 cp` to someone else's bucket, which never passes through the proxy as data), add a data perimeter to the session policy: [Keeping data in your accounts](session-policies.md#keeping-data-in-your-accounts). Nothing here stops a request signed with keys the agent was handed, or a presigned URL: to the proxy they look like any other AWS call.
- **HTTPS through the proxy only.** A tool that ignores `HTTPS_PROXY` gets no connection.
- **A company proxy that asks for a sign-in** needs a local helper ([above](#behind-a-company-proxy)).

## How it works

Design: [The network allowlist](design/container.md#the-network-allowlist), in [Architecture and design](design/overview.md).
