# Network access

By default the container reaches the internet as any Docker container does. With an **allowlist**, it reaches only AWS, the model's API, VS Code's downloads, package registries if you want them, and the hosts you list; everything else is refused and logged.

**Topics**

- [Turning on the allowlist](#turning-on-the-allowlist)
- [What is reachable](#what-is-reachable)
- [Adding hosts](#adding-hosts)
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

The session tells the agent which hosts it can reach, and that a refused host is something to tell you about, not to work around.

## What is reachable

HTTPS only (port 443), to:

| Group | Hosts |
|---|---|
| AWS | `*.amazonaws.com`, `*.api.aws` — except host names anyone can own under them: EC2 instances, load balancers, API Gateway and AppSync endpoints |
| The model | `api.anthropic.com` and the Claude sign-in hosts (with `auth: login`); on Bedrock, the AWS group covers it |
| VS Code | The VS Code server download and the extension marketplace |
| Packages (`egress.packages`, on by default) | PyPI, npm, Yarn, the Terraform registry and HashiCorp releases |
| Git | The hosts in `git.credentials` ([Git](git.md)) |
| Yours | `egress.allow` |

Plain HTTP, other ports, and IP addresses are refused. Built-in names must resolve to public addresses: a name that points to your local network or the instance metadata service is refused.

With the allowlist on, Claude Code's telemetry and error reporting, and Terraform's version check, are switched off in the container.

## Adding hosts

```yaml
egress:
  mode: allowlist
  allow:
    - github.com
    - "*.githubusercontent.com"
    - registry.corp.example        # may resolve to a private address
  packages: true
```

An entry is a host name, or `*.domain` for every name below it. Your own entries — and only those — may resolve to private addresses, for a registry on your company network. In the Web UI: **Settings → Network**.

## Refused connections

A refused connection gets an HTTP `403` from the session's proxy with the reason, for example `example.org is not reachable from this session: not on this session's allowlist`. Every decision is logged on your machine in `~/.cactus/sessions/<id>/egress/log/egress.jsonl`.

Refusals appear in the [activity report](reports.md#what-a-report-contains) as a deterministic finding, and many refusals to different hosts raise a notification: an agent probing for a way out looks like that. With [live monitoring](reports.md#live-monitoring), a refused connection is enough for the next window to be reviewed.

## The analysis sandbox

```yaml
egress:
  analysis: true
```

puts the analysis sandbox (reports, request reviews, live monitoring) behind a proxy of its own that reaches only the model's API. With `auth: bedrock` the analysis runs from your machine, not in the sandbox, and this does not apply.

## Limits

- **Allowed services are still a way out.** The proxy sees host names, not content. Anyone can own an S3 bucket, so data can leave through an allowed AWS endpoint. To restrict where data can go in AWS, add a data perimeter to the session policy — for example, deny writes whose `aws:ResourceAccount` is not one of yours.
- **HTTPS through the proxy only.** Tools must honour `HTTPS_PROXY` (the AWS CLI and SDKs, npm, pip, Terraform, git and curl do). A tool that does not simply has no connection.
- **No corporate upstream proxy.** If your network requires one, the allowlist cannot reach the internet yet.
- **DNS.** Depending on the Docker version, the container may still resolve names even though it cannot connect to them.

## Design notes

- **No route but the proxy.** With the allowlist, the container is attached to an internal Docker network, which has no route out. The only other container on it is the session's proxy, which is also attached to an outbound network. So the limit does not depend on the agent using the proxy.
- **Why a proxy container.** Firewall rules inside the container would need privileges the container deliberately lacks, and firewall rules on the host differ between Linux, WSL and Docker Desktop on macOS. A small proxy container is plain Docker on every platform and adds no listener on your machine.
- **The proxy is minimal.** A short, standard-library program on the official Python image, run read-only, as your user, without capabilities. It resolves each name itself and connects to the address it checked.
- **Fail-closed.** If the internal network or the proxy cannot be set up, the session does not start.
