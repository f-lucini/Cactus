# Network access

By default the container reaches the internet as any Docker container does. With an **allowlist**, it reaches only AWS, the model's API, the editor's downloads, package registries if you want them, and the hosts you list; everything else is refused and logged.

**Topics**

- [Turning on the allowlist](#turning-on-the-allowlist)
- [What is reachable](#what-is-reachable)
- [Adding and removing hosts](#adding-and-removing-hosts)
- [Refused connections](#refused-connections)
- [The analysis sandbox](#the-analysis-sandbox)
- [Limits](#limits)
- [How it works](#how-it-works)

## Turning on the allowlist

```yaml
egress:
  mode: allowlist
```

For one session: `--egress allowlist` or `--egress open`, or **Network** under *Advanced* in the Web UI's start form. The agent is told which hosts it can reach, and to tell you about a refused host rather than work around it.

## What is reachable

HTTPS only (port 443), to these groups, for the session's own agents and editor (a Kiro session with no agent reaches Kiro and AWS, not Anthropic or OpenAI). The Web UI shows them as fixed entries next to `egress.allow`, in **Settings** and the start form.

| Group | Hosts |
|---|---|
| AWS | `*.amazonaws.com`, `*.api.aws`, minus the names anyone can own under them ([below](#aws-names-that-are-always-refused)) |
| The model | With `auth: login`: `api.anthropic.com` and the Claude sign-in hosts for Claude Code; `api.openai.com`, `auth.openai.com` and `chatgpt.com` for Codex; none with no agent. On Bedrock the AWS group covers it (Codex's Mantle endpoint is under `*.api.aws`) |
| The editor | What the session's editor downloads in the container: for VS Code its server and Microsoft's marketplace; for Cursor its server and marketplace; for Kiro its remote server and Open VSX, and for Kiro's own AI its service (`runtime.*.kiro.dev`) and sign-in (`prod.us-east-1.auth.desktop.kiro.dev`; AWS covers an IAM Identity Center one) |
| Packages (`egress.packages`, on by default) | PyPI, npm, Yarn, the Terraform registry and HashiCorp releases |
| Git | The hosts in `git.credentials` ([Git security](git.md)) |
| Yours | `egress.allow` |

Plain HTTP, other ports and IP addresses are refused, and a built-in name must resolve to a public address (not your network or the instance metadata service). The AWS CLI and SDKs, git, curl, Terraform, pip and Python's HTTP clients pick the proxy up from the environment, as does anything you install later; Claude Code's telemetry and Terraform's version check are off.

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

An entry is a host name, or `*.domain` for every name below it; only your own `allow` entries may resolve to private addresses. **Deny wins over allow**: `deny` takes back any host, built-in or yours, and a session that installs no extensions and downloads no packages can drop the editor's and packages' groups. In the Web UI (**Settings → Network**, or the start form), the ✕ on a built-in host's icon moves it to `deny`, shown struck through; remove it from `deny` to allow it again.

### AWS names that are always refused

In allowlist mode only (an open session refuses nothing), Cactus refuses a few names under `*.amazonaws.com` on its own, since they belong to whoever creates the resource: anyone could make one in minutes and send session data to it, looking like AWS traffic.

| Refused | What it is |
|---|---|
| `*.compute.amazonaws.com`, `*.compute-1.amazonaws.com`, `*.compute.internal` | An EC2 instance's public (or in-VPC) DNS name |
| `*.elb.amazonaws.com` | A load balancer's DNS name |
| `*.execute-api.*.amazonaws.com` | An API Gateway invoke URL |
| `*.appsync-api.*.amazonaws.com` | An AppSync endpoint |

AWS API calls keep working: the EC2, ELB, API Gateway and AppSync APIs have other names (`ec2.<region>.amazonaws.com`, `elasticloadbalancing.<region>.amazonaws.com`, `apigateway.<region>.amazonaws.com`). Only connections to the resources themselves are refused, yours included, and `allow` does not reopen them: test those from an open session, or through a custom domain in `allow`. The Web UI shows these names as fixed, struck entries in the deny list, in Settings and the start form.

## Refused connections

A refused connection gets an HTTP `403` from the proxy with the reason (`example.org is not reachable from this session: not on this session's allowlist`). Every decision is logged in `~/.cactus/sessions/<id>/egress/log/egress.jsonl`. Refusals are a finding in the [activity report](reports.md#what-a-report-contains), many to different hosts (an agent probing for a way out) raise a notification, and with [live monitoring](reports.md#live-monitoring) one is enough for the next window to be reviewed.

## The analysis sandbox

```yaml
egress:
  analysis: true
```

puts the analysis sandbox behind its own proxy that reaches only the model: Anthropic's API for `analysis.engine: claude`, OpenAI's API and sign-in hosts for `codex`. `bedrock` has no sandbox: it is one Bedrock call from your machine.

## Limits

- **Allowed services are still a way out.** The proxy sees host names, not content (no TLS inspection): anyone can own an S3 bucket, and a request can name another site on the same CDN. In AWS, add a data perimeter to the session policy, for example a deny on writes whose `aws:ResourceAccount` is not yours.
- **HTTPS through the proxy only.** A tool that ignores `HTTPS_PROXY` has no connection at all.
- **No corporate upstream proxy** yet: if your network requires one, the allowlist cannot reach the internet.
- **DNS.** Depending on the Docker version, the container may still resolve names it cannot connect to.

## How it works

Design: [The network allowlist](design/container.md#the-network-allowlist), in [Architecture and design](design/overview.md).
