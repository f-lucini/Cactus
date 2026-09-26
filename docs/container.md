# Container tools and extensions

Every session runs in a container built from a **tools image** that Cactus builds once and reuses, so a session starts without downloading anything. You can add editor extensions, Ubuntu packages, or your own tools.

**Topics**

- [What is in the container](#what-is-in-the-container)
- [Extensions](#extensions)
- [Ubuntu packages](#ubuntu-packages)
- [Other tools](#other-tools)
- [Generating IAM policies](#generating-iam-policies)
- [Rebuilding the image](#rebuilding-the-image)

## What is in the container

| Tool | Source |
|---|---|
| AWS CLI v2 | The official installer, signature-verified |
| Terraform | HashiCorp's APT repository, signature-verified |
| git, curl, Python 3 with pip | Ubuntu |
| IAM Policy Autopilot | A pinned release; see [below](#generating-iam-policies) |
| The agent's CLI (`claude` or `codex` in the terminal) | Only with `agent_cli: true`; the extensions do not need it |
| Extensions | The agent's (Claude Code or Codex) and Live Preview, plus yours; *Cactus session window*, which closes the window when the session stops, for VS Code, Cursor and Kiro |
| `sshd` (OpenSSH, from Ubuntu) | Never started as a service and never listening: an editor that attaches over SSH (Kiro) runs it through `docker exec`. See [Kiro](agents-and-editors.md#kiro) |
| `cactus-record` | Mounted read-only: the agent's hook that records each prompt and tool call on your machine before it runs. See [Chat journal](chat-journal.md) |

Everything in the image comes from the vendor that publishes it, over a verified channel: Microsoft's devcontainers base image, the AWS CLI installer checked against the AWS CLI team's published GPG key, Terraform from HashiCorp's signed repository, the rest from Ubuntu's own repositories through APT. The same goes for the hosts an allowlist session may reach ([Network access](egress.md#adding-and-removing-hosts)), and both lists can be cut down: `tools` adds, `egress.deny` and `egress.packages: false` take away.

The container runs as the non-root user `vscode`. `sudo` does not work, by design, so nothing is installed system-wide while a session runs: that is what the image is for. For a library a task needs once, `pip install <package>` works as it is: the system location is not writable, so pip installs under `~/.local` (which is on `PATH`) and it is gone when the container is recreated. Put what you need in every session in `tools` instead.

## Extensions

```yaml
extensions:
  - hashicorp.terraform
  - ms-python.python
```

For one session: `cactus ~/proj -e ms-python.python`. Find an extension's id on its Marketplace page (*Unique Identifier*) or with `code --list-extensions`. Cursor installs them from its own marketplace and Kiro from Open VSX, where most extensions are too.

## Ubuntu packages

```yaml
tools: [jq, ripgrep, postgresql-client]
```

For one session: `cactus ~/proj -t jq -t ripgrep`. Each distinct set of packages gets its own image, built once, a few minutes, on the first session that uses it. Packages come from Ubuntu's repositories, verified by APT.

Both lists can be edited in the Web UI (**Settings → Container**, with the built-in entries shown locked) and extended for one session under *Advanced*.

For a project that needs its own set, keep a configuration file next to it and start with `--config ~/work/infra/cactus.yaml`.

## Other tools

For a tool that is not an Ubuntu package, add it to [src/devcontainer-image/Dockerfile](../src/devcontainer-image/Dockerfile) and start a session: Cactus notices the change and rebuilds the image.

```dockerfile
RUN set -eux; \
    curl -fsSL https://github.com/terraform-linters/tflint/releases/download/v0.53.0/tflint_linux_amd64.zip -o /tmp/tflint.zip; \
    unzip -q /tmp/tflint.zip -d /usr/local/bin; rm /tmp/tflint.zip; \
    tflint --version
```

Install as root into `/usr/local/bin`, prefer a source you can verify (a signed repository, a published checksum), and pin versions so a rebuild gives the same result.

## Generating IAM policies

`iam-policy-autopilot` (AWS open source) is in the image. It derives a least-privilege baseline from code, which the agent then trims and sends as a [permission request](permission-requests.md). It needs no AWS credentials and changes nothing in your account, but downloads AWS service reference data over HTTPS.

```bash
# Python source using boto3 (files, not a directory)
iam-policy-autopilot generate-policies lambda/handler.py --pretty

# Terraform: from a plan in JSON form (`plan` changes nothing in AWS)
terraform plan -out=plan.tfplan
terraform show -json plan.tfplan > plan.json
iam-policy-autopilot generate-policies plan.json --tf-dir ./infrastructure --pretty
```

Its output is a generous starting point: drop what the task does not need and replace the placeholder ARNs before asking. `--upload-policies` and `fix-access-denied` call AWS and can create IAM policies; they are not for use in a session.

## Rebuilding the image

The image is rebuilt when its Dockerfile changes. The agent's CLI gets an image of its own (`cactus-devcontainer-cli`, `cactus-devcontainer-cli-codex`). To rebuild one anyway (to update a tool or the CLI):

```bash
docker images 'cactus-devcontainer*'
docker rmi cactus-devcontainer cactus-devcontainer-cli cactus-devcontainer-cli-codex
cactus ~/my-project                  # builds the image again
```

Then rebuild the dev container in the editor (**Dev Containers: Rebuild Container**) if one is open.
