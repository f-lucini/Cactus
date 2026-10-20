# Container tools and extensions

Every session runs in a container made from a **tools image**, built once on your machine and reused. You can add extensions, packages and tools.

**In short:** list extensions under `extensions:` and Ubuntu packages under `tools:`. For one session: `-w ext=…,tool=…` ([syntax](cli.md#options)).

## What is in the container

| Tool | Source |
|---|---|
| Base image | Microsoft's devcontainers image |
| AWS CLI v2 | The official installer, GPG-checked |
| Terraform | HashiCorp's signed APT repository |
| git, curl, Python 3, pip, `sshd` | Ubuntu (`sshd` only for the editor's [SSH attach](agents-and-editors.md#over-ssh), not as a service) |
| IAM Policy Autopilot | A pinned release ([below](#generating-iam-policies)) |
| The agent's CLI (`claude`, `codex`) | Only with `agent_cli: true` |
| Extensions | The agent's, Live Preview (VS Code only), *Cactus session window* (closes the window at stop), yours |
| `cactus-record` | The [journal](reports.md#the-chat-journal)'s hook, mounted read-only |

The container runs as `vscode`, without `sudo`. `pip install` works under `~/.local` until the container is recreated; put what every session needs in the image.

## Extensions and Ubuntu packages

```yaml
extensions: [hashicorp.terraform, ms-python.python]
tools: [jq, ripgrep, postgresql-client]
```

Extension ids are as `code --list-extensions` lists them; Cursor installs from its own marketplace, Kiro from Open VSX. Each package set gets its own image, built once (a few minutes). Web UI: *Settings › Agent, editor and the container*, or *Launch options › Container*. Per project: `--config ~/work/infra/cactus.yaml`.

## Leaving out a built-in one

An entry starting with `-` leaves out Live Preview (`-ms-vscode.live-server`), the AWS CLI or Terraform (`-terraform`); in the Web UI, ✕ on the built-in chip, ↺ to restore. The agents' extensions go with the [agents](agents-and-editors.md). git and Python always stay: the session's git access and IAM Policy Autopilot need them.

## Other tools

Add them to [src/devcontainer-image/Dockerfile](../src/devcontainer-image/Dockerfile) as root, into `/usr/local/bin`, with pinned versions from a source you can verify. The next session rebuilds the image.

## Generating IAM policies

`iam-policy-autopilot` (AWS open source) drafts a policy from code for a [permission request](permission-requests.md). It needs no credentials and changes nothing, but downloads AWS service data.

```bash
iam-policy-autopilot generate-policies lambda/handler.py --pretty     # boto3 files, not a directory
terraform plan -out=plan.tfplan && terraform show -json plan.tfplan > plan.json
iam-policy-autopilot generate-policies plan.json --tf-dir ./infrastructure --pretty
```

Trim the output and replace placeholder ARNs. Avoid `--upload-policies` and `fix-access-denied`: they call AWS and can create IAM policies.

## Rebuilding the image

It rebuilds when its Dockerfile changes. To update a tool or the agent's CLI anyway:

1. List the images with `docker images 'cactus-devcontainer*'` and remove them with `docker rmi`.
2. Start a session: the image is built again (with Dev Containers, also run **Dev Containers: Rebuild Container**).

## Security

- **What you add runs with the session's access**: workspace and credentials.
- **Extensions you add can ask your editor for your accounts** ([Git security](git.md#security)).

## How it works

The host writes the container's configuration, read-only inside. Design: [The container](design/container.md#the-container).
