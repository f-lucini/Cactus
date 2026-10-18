# Container tools and extensions

Every session runs in a container made from a **tools image**, built once on your machine and reused. You can add editor extensions, Ubuntu packages or your own tools.

**In short:** list editor extensions under `extensions:` and Ubuntu packages under `tools:`; the next start builds the image. For one session: `cactus ~/proj -w ext=ms-python.python,tool=jq`.

## What is in the container

| Tool | Source |
|---|---|
| Base image | Microsoft's devcontainers image |
| AWS CLI v2 | The official installer, GPG-checked |
| Terraform | HashiCorp's signed APT repository |
| git, curl, Python 3 with pip, `sshd` | Ubuntu. `sshd` runs only for [Kiro](agents-and-editors.md#kiro), never as a service |
| IAM Policy Autopilot | A pinned release ([below](#generating-iam-policies)) |
| The agent's CLI (`claude`, `codex`) | Only with `agent_cli: true` |
| Extensions | The agent's, Live Preview, *Cactus session window* (closes the window at stop), and yours |
| `cactus-record` | Mounted read-only: the [journal](reports.md#the-chat-journal)'s hook |

The container runs as the user `vscode`, without `sudo`. `pip install <package>` still works, under `~/.local`, until the container is recreated. Anything every session needs goes in the image.

## Extensions

```yaml
extensions:
  - hashicorp.terraform
  - ms-python.python
```

For one session: `cactus ~/proj -w ext=ms-python.python`.

The id is the Marketplace's *Unique Identifier*, as `code --list-extensions` lists it. Cursor installs from its own marketplace, Kiro from Open VSX.

## Ubuntu packages

```yaml
tools: [jq, ripgrep, postgresql-client]
```

For one session: `cactus ~/proj -w tool=jq,tool=ripgrep`. In the Web UI: *Settings › Agent, editor and the container*, or *Launch options › Container* for one session. For a project with its own set: `--config ~/work/infra/cactus.yaml`. Each set of packages gets its own image, built once (a few minutes).

## Leaving out a built-in one

An entry that starts with `-` leaves a built-in one out: Live Preview among the extensions, the AWS CLI and Terraform among the tools.

```yaml
extensions: [-ms-vscode.live-server]
tools: [-terraform, jq]          # an image without Terraform, with jq
```

For one session: `cactus ~/proj -w ext=-ms-vscode.live-server,tool=-terraform`. In the Web UI, hover the built-in chip and click ✕; ↺ gives it back.

The agents' extensions go with the agents ([Agents and editors](agents-and-editors.md)). git and Python always stay, because the session's git access and IAM Policy Autopilot need them.

## Other tools

Other tools go in [src/devcontainer-image/Dockerfile](../src/devcontainer-image/Dockerfile). The next session rebuilds the image.

```dockerfile
RUN set -eux; \
    curl -fsSL https://github.com/terraform-linters/tflint/releases/download/v0.53.0/tflint_linux_amd64.zip -o /tmp/tflint.zip; \
    unzip -q /tmp/tflint.zip -d /usr/local/bin; rm /tmp/tflint.zip; \
    tflint --version
```

Install as root into `/usr/local/bin`, with pinned versions, from a source you can verify (a signed repository, a published checksum).

## Generating IAM policies

`iam-policy-autopilot` (AWS open source) builds a first policy from code. The agent trims it into a [permission request](permission-requests.md). It needs no AWS credentials and changes nothing, but it downloads AWS service data over HTTPS.

```bash
# Python source using boto3 (files, not a directory)
iam-policy-autopilot generate-policies lambda/handler.py --pretty

# Terraform: from a plan in JSON form (`plan` changes nothing in AWS)
terraform plan -out=plan.tfplan
terraform show -json plan.tfplan > plan.json
iam-policy-autopilot generate-policies plan.json --tf-dir ./infrastructure --pretty
```

Trim its output to what the task needs, and replace the placeholder ARNs. Do not use `--upload-policies` or `fix-access-denied` in a session: they call AWS and can create IAM policies.

## Rebuilding the image

The image is rebuilt when its Dockerfile changes. To update a tool or the agent's CLI anyway:

```bash
docker images 'cactus-devcontainer*'
docker rmi cactus-devcontainer cactus-devcontainer-cli cactus-devcontainer-cli-codex
cactus ~/my-project                  # builds the image again
```

Then run **Dev Containers: Rebuild Container** in an open editor.

## Security

- **Few privileges**: no `sudo`, almost every Linux capability dropped, no new privileges.
- **What you add runs with the session's access**: extensions, packages and tools see the workspace and the credentials. Pin and verify them.
- **Extensions can reach your editor accounts** ([details](git.md#what-vs-code-would-otherwise-bring-in)).
- **Containment, not a virtual machine**: the container shares the kernel, or the Docker engine's virtual machine.

## How it works

Cactus writes the container's configuration at every start, read-only inside. Design: [The container](design/container.md#the-container), in [Architecture and design](design/overview.md).
