# Network access

By default the container reaches the internet as any Docker container does. With an **allowlist**, it reaches only AWS, the model's API, the editor's downloads, package registries if you want them, and the hosts you list; everything else is refused and logged.

**Topics**

- [Turning on the allowlist](#turning-on-the-allowlist)
- [What is reachable](#what-is-reachable)
- [Adding and removing hosts](#adding-and-removing-hosts)
- [Refused connections](#refused-connections)
- [The analysis sandbox](#the-analysis-sandbox)
- [Limits](#limits)
- [Design notes](#design-notes)

## Turning on the allowlist

For every session, in the configuration:

```yaml
egress:
  mode: allowlist
```

For one session: `cactus start --egress allowlist ~/proj`, or **Network** under *Advanced* in the Web UI's session form. `--egress open` does the opposite for one session.

The session tells the agent which hosts it can reach, that its tools are already set up for the proxy, and that a refused host is something to tell you about rather than work around.

## What is reachable

HTTPS only (port 443), to:

| Group | Hosts |
|---|---|
| AWS | `*.amazonaws.com`, `*.api.aws`, minus the host names anyone can own under them: EC2 instances, load balancers, API Gateway and AppSync endpoints |
| The model | With `auth: login`, the agent's sign-in and API: `api.anthropic.com` and the Claude sign-in hosts for Claude Code; `api.openai.com`, `auth.openai.com` and `chatgpt.com` for Codex. On Bedrock the AWS group covers it (Codex's Mantle endpoint is under `*.api.aws`) |
| The editor | What its server downloads in the container: for VS Code its server and Microsoft's marketplace; for Cursor its server and its marketplace; for Kiro its remote server and Open VSX |
| Packages (`egress.packages`, on by default) | PyPI, npm, Yarn, the Terraform registry and HashiCorp releases |
| Git | The hosts in `git.credentials` ([Git security](git.md)) |
| Yours | `egress.allow` |

Plain HTTP, other ports, and IP addresses are refused. Built-in names must resolve to public addresses: a name that points to your local network or the instance metadata service is refused.

**Nothing to configure.** The AWS CLI and the SDKs, git, curl, Terraform, pip and Python's HTTP clients all pick the proxy up from the container's environment, and so does anything you install later. Claude Code's telemetry and Terraform's version check are switched off, so they cost you no allowlist entry.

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

An entry is a host name, or `*.domain` for every name below it. Your own `allow` entries, and only those, may resolve to private addresses, for a registry on your company network.

`deny` is checked before everything else, so it takes back any host, built-in ones included: `packages: false` drops that whole group, and `deny` removes single names from the AWS, model, editor or package groups. In the Web UI: **Settings → Network**.

The built-in groups are the hosts Cactus itself needs, owned by AWS, Anthropic, Microsoft and the registries above. A session that installs no extensions and downloads no packages can do without those two groups.

## Refused connections

A refused connection gets an HTTP `403` from the session's proxy with the reason, for example `example.org is not reachable from this session: not on this session's allowlist`. Every decision is logged on your machine in `~/.cactus/sessions/<id>/egress/log/egress.jsonl`.

Refusals appear in the [activity report](reports.md#what-a-report-contains) as a deterministic finding, and many refusals to different hosts raise a notification: an agent probing for a way out looks like that. With [live monitoring](reports.md#live-monitoring), a refused connection is enough for the next window to be reviewed.

## The analysis sandbox

```yaml
egress:
  analysis: true
```

puts the analysis sandbox (reports, request reviews, live monitoring) behind a proxy of its own that reaches only the model's API. With `analysis.engine: bedrock` there is no sandbox to confine: the analysis is one Bedrock API call from your machine to AWS, and the model runs there.

## Limits

- **Allowed services are still a way out.** The proxy sees host names, not content: there is no TLS inspection. Anyone can own an S3 bucket, and a request inside the tunnel can name another site on the same CDN, so data can leave through an allowed endpoint. To restrict where data can go in AWS, add a data perimeter to the session policy, for example a deny on writes whose `aws:ResourceAccount` is not one of yours.
- **HTTPS through the proxy only.** A tool that ignores `HTTPS_PROXY` has no connection at all, since the container's network has no other way out.
- **No corporate upstream proxy.** If your network requires one, the allowlist cannot reach the internet yet.
- **DNS.** Depending on the Docker version, the container may still resolve names even though it cannot connect to them.

## Design notes

- **No route but the proxy.** With the allowlist, the container is attached to an internal Docker network, which has no route out. The only other container on it is the session's proxy, which is also attached to an outbound network. So the limit does not depend on the agent using the proxy.
- **Why a proxy container.** Firewall rules inside the container would need privileges the container deliberately lacks, and firewall rules on the host differ between Linux, WSL and Docker Desktop on macOS. A small proxy container is plain Docker on every platform and adds no listener on your machine.
- **The proxy is minimal.** A short, standard-library program on the official Python image, run read-only, as your user, without capabilities. It decides on the host name the client asks for, resolves it itself, and connects to the address it checked, so nothing inside the container can point it elsewhere.
- **Fail-closed.** If the internal network or the proxy cannot be set up, the session does not start.
