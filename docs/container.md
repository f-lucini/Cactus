# Container tools and extensions

Every session runs in a container from a **tools image** that Cactus builds once and reuses, so a session starts without downloading anything. You can add editor extensions, Ubuntu packages or your own tools.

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
| Base image | Microsoft's devcontainers image |
| AWS CLI v2 | The official installer, checked against the AWS CLI team's GPG key |
| Terraform | HashiCorp's signed APT repository |
| git, curl, Python 3 with pip, `sshd` | Ubuntu's repositories. `sshd` never runs as a service: an editor that attaches over SSH (Kiro) starts it through `docker exec` ([Kiro](agents-and-editors.md#kiro)) |
| IAM Policy Autopilot | A pinned release ([below](#generating-iam-policies)) |
| The agent's CLI (`claude`, `codex`) | Only with `agent_cli: true`; the extensions do not need it |
| Extensions | The agent's (Claude Code or Codex), Live Preview and *Cactus session window* (closes the window when the session stops), plus yours |
| `cactus-record` | Mounted read-only: the hook that records each prompt and tool call ([Chat journal](chat-journal.md)) |

The container runs as the non-root user `vscode`, without `sudo`: what every session needs goes in the image. `pip install <package>` still works, under `~/.local` (on `PATH`), until the container is recreated.

## Extensions

```yaml
extensions:
  - hashicorp.terraform
  - ms-python.python
```

For one session: `cactus ~/proj -e ms-python.python`. The id is the Marketplace page's *Unique Identifier*, or from `code --list-extensions`; Cursor installs from its own marketplace, Kiro from Open VSX.

## Ubuntu packages

```yaml
tools: [jq, ripgrep, postgresql-client]
```

For one session: `cactus ~/proj -t jq -t ripgrep`. Each set of packages gets its own image, built once (a few minutes). Both lists are in the Web UI (**Settings → Container**, and *Advanced* for one session). For a project with its own set, start with `--config ~/work/infra/cactus.yaml`.

## Other tools

For a tool that is not an Ubuntu package, add it to [src/devcontainer-image/Dockerfile](../src/devcontainer-image/Dockerfile) and start a session: Cactus notices the change and rebuilds the image.

```dockerfile
RUN set -eux; \
    curl -fsSL https://github.com/terraform-linters/tflint/releases/download/v0.53.0/tflint_linux_amd64.zip -o /tmp/tflint.zip; \
    unzip -q /tmp/tflint.zip -d /usr/local/bin; rm /tmp/tflint.zip; \
    tflint --version
```

Install as root into `/usr/local/bin`, from a source you can verify (a signed repository, a published checksum), with pinned versions.

## Generating IAM policies

`iam-policy-autopilot` (AWS open source) derives a baseline policy from code for the agent to trim into a [permission request](permission-requests.md). It needs no AWS credentials and changes nothing in your account, but downloads AWS service reference data over HTTPS.

```bash
# Python source using boto3 (files, not a directory)
iam-policy-autopilot generate-policies lambda/handler.py --pretty

# Terraform: from a plan in JSON form (`plan` changes nothing in AWS)
terraform plan -out=plan.tfplan
terraform show -json plan.tfplan > plan.json
iam-policy-autopilot generate-policies plan.json --tf-dir ./infrastructure --pretty
```

Its output is generous: drop what the task does not need and replace the placeholder ARNs. `--upload-policies` and `fix-access-denied` call AWS and can create IAM policies: not for use in a session.

## Rebuilding the image

The image is rebuilt when its Dockerfile changes; with the agent's CLI there are images of their own (`cactus-devcontainer-cli`, `cactus-devcontainer-cli-codex`). To rebuild anyway (to update a tool or the CLI):

```bash
docker images 'cactus-devcontainer*'
docker rmi cactus-devcontainer cactus-devcontainer-cli cactus-devcontainer-cli-codex
cactus ~/my-project                  # builds the image again
```

Then run **Dev Containers: Rebuild Container** in the editor if one is open.
