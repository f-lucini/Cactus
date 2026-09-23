# Adding extensions and tools

The container is built from a **prebuilt tools image** and a generated
`devcontainer.json`. There are two things you may want to add:

- **VS Code extensions** — editor features (syntax highlighting, linters that run
  in the editor). These live in `devcontainer.json` and install per container.
- **CLI tools** — binaries you run in the terminal (e.g. `jq`, `ripgrep`,
  `tflint`, an MCP server, `iam-policy-autopilot`). For these to be **persistent
  and fast** they belong in the tools image, which is built once and reused by
  every session: `tools` in the config for Ubuntu packages, the Dockerfile for
  anything else.

Everything here keeps the security model: nothing is downloaded when the
container *starts*, the container runs as the non-root `vscode` user, and the
image is built on the host, not fetched at run time.

Both lists can be edited in the Web UI (*Settings → Container*, with the
built-in entries shown locked) and extended for a single session under
*Advanced* in the session form (`--extension`, `--tool`).

## VS Code extensions

Add extension ids (`publisher.name`) to `extensions` in the config. `claude-code`
is always installed; yours are added after it.

```yaml
# ~/.cactus/cactus.yaml
extensions:
  - hashicorp.terraform      # Terraform language support + syntax check
  - ms-python.python
```

Find an extension's id on its Marketplace page (the "Unique Identifier" field) or
with `code --list-extensions`. The change takes effect on the next
`cactus start` (the container is recreated, so extensions reinstall). For one
session only: `cactus ~/proj -e ms-python.python` (added to the config's list).

## Tools from Ubuntu packages (`tools`)

The quickest persistent tool is an Ubuntu package: list its name under `tools`
and it is installed into the image from the distro repositories (APT verifies
the signatures, so no hand-written download step is needed).

```yaml
# ~/.cactus/cactus.yaml
tools: [jq, ripgrep, python3-pip]
```

or, for one session, `cactus ~/proj -t jq -t ripgrep`. Each distinct set of
packages gets its own image (`cactus-devcontainer-<hash>`, or
`cactus-devcontainer-cli-<hash>` with `claude_cli`), built once on the first
start that uses it — a few minutes — and reused afterwards. Names must be
valid package names (lowercase letters, digits, `+`, `.`, `-`); the AWS CLI and
Terraform are always there, whatever the list says. Old images can be removed
with `docker images 'cactus-devcontainer*'` / `docker rmi`.

### Per workspace

The config is global by default. For a project that needs its own set, keep a
config file next to the project and start with `--config`:

```bash
cactus ~/work/infra --config ~/work/infra/cactus.yaml
```

That file can differ only where you want (for example a longer `extensions`
list); everything else falls back to the built-in defaults.

## Other tools (the Dockerfile)

For a tool that is not an Ubuntu package (a GitHub release binary, a pip or npm
package), edit the image itself. The tools image is built once from
[src/cactus/devcontainer-image/Dockerfile](../src/cactus/devcontainer-image/Dockerfile)
and reused. It already carries the AWS CLI v2 and Terraform (both installed with
their signatures/repos verified), and — with `claude_cli: true` — the Claude Code
CLI. To add your own tool **persistently**, add it to that Dockerfile and rebuild
the image:

```dockerfile
# ... after the Terraform block ...
RUN set -eux; \
    curl -fsSL https://github.com/terraform-linters/tflint/releases/latest/download/tflint_linux_amd64.zip -o /tmp/tflint.zip; \
    unzip -q /tmp/tflint.zip -d /usr/local/bin; rm /tmp/tflint.zip; \
    tflint --version
```

Then force a rebuild (the tool builds the image only when it is missing):

```bash
docker rmi cactus-devcontainer cactus-devcontainer-cli 2>/dev/null || true
cactus ~/my-project        # rebuilds the image once, then starts
```

Guidelines for the Dockerfile:

- Install as root into a system location (`/usr/local/bin`); the container itself
  runs as `vscode` with `no-new-privileges`, so nothing installs at run time.
- Prefer a verified source: a distro/APT repo with a GPG key (as Terraform does),
  or a download checked against a published checksum or signature.
- Pin versions where you can, so a rebuild is reproducible.

### Quick, non-persistent install

For a one-off, install into your home from the container terminal — it persists
only for that workspace's `~/.claude` is per workspace, but tools installed under
`~/.local` live in the workspace mount or home and are **not** kept across
container rebuilds. Use this only to try something; move it into the image to keep
it:

```bash
pip install --user <tool>         # ~/.local/bin (no root; on PATH for vscode)
npm install -g <tool>             # only if claude_cli added Node; user prefix otherwise
```

`sudo` does not work (that is intentional: `no-new-privileges`), so system-wide
installs at run time are not possible — that is what the image is for.

## Generating IAM policies (IAM Policy Autopilot)

`iam-policy-autopilot` (AWS open source, Apache-2.0) is **already in the tools
image** and on `PATH` in every session — you do not need to install it. When a
task needs an AWS permission the session denies, it derives a least-privilege
baseline to put in a `cactus-perm` request.

It needs no AWS credentials and changes nothing in your account, but it is not
offline: it fetches AWS service reference data over HTTPS from
`servicereference.us-east-1.amazonaws.com` and caches it under the temp
directory for 6 hours. Its usage telemetry is switched off in the image and in
`devcontainer.json` (`DISABLE_IAM_POLICY_AUTOPILOT_TELEMETRY=true`).

`generate-policies` takes **files**, not a directory — `generate-policies .`
fails with `Path is not a file`. It reads either Python source that uses
boto3/botocore, or a Terraform plan **in JSON form**; `.tf` files on their own
are not accepted (`Unable to detect language for file: main.tf`).

```bash
# Python (boto3/botocore) source files
iam-policy-autopilot generate-policies lambda/handler.py --pretty
iam-policy-autopilot generate-policies src/*.py --service-hints s3 dynamodb --pretty

# Terraform: turn the plan into JSON first. `plan` changes nothing in AWS.
terraform plan -out=plan.tfplan
terraform show -json plan.tfplan > plan.json
iam-policy-autopilot generate-policies plan.json --pretty

# Real resource names in the ARNs instead of wildcards, from the .tf sources
iam-policy-autopilot generate-policies plan.json --tf-dir ./infrastructure --pretty
```

Treat the output as a **starting point**: it is deliberately generous (a plan for
a single EC2 instance yields around 45 `ec2:*` actions plus `iam:PassRole`). Drop
what the task does not need, replace the `arn:*:...:*` placeholders with real
ARNs — the `Warnings` array points at exactly the statements it could not scope —
and only then put them in a `cactus-perm` request.

Two things not to run inside a session: `--upload-policies` and the
`fix-access-denied` subcommand. Both call AWS and can create IAM policies, which
is not what a session's narrow credentials are for.

### If the command is not found

The tool lives in the tools image, so a container built from an older image does
not have it. `cactus` stamps each image with the digest of the Dockerfile it was
built from and rebuilds when that changes, so upgrading cactus and starting a
session is enough. To force it:

```bash
docker rmi cactus-devcontainer          # or cactus-devcontainer-cli
cactus start ~/project                  # rebuilds the image once
```

Then rebuild the dev container in VS Code (*Dev Containers: Rebuild Container*)
so the session picks up the new image.

## Another agent, editor or platform

Only Claude Code, VS Code and Linux/WSL are implemented. The code is arranged so each is one place to extend, not a rewrite:

| To add | Where | What it takes |
|---|---|---|
| A coding agent (e.g. Codex) | an `Agent` record in [src/cactus/agents.py](../src/cactus/agents.py) | its VS Code extension, state directory and variable, where it reads managed instructions and settings, its sign-in; `devcontainer.py` builds the mounts and environment from the record. The session's AWS side (profiles, policies, rotation, `cactus-perm`) is agent-independent; the managed instructions file and the transcript parser (`report.collect_chat`) are Claude-specific |
| A sign-in mode (e.g. Vertex AI) | `AUTH_MODES` and the Bedrock pattern in `agents.py`, `_start_agent_auth` in `session.py` | host-side short-lived credentials with a minimal policy, delivered read-only and renewed; never a copy of the host's credential files |
| An editor (e.g. Cursor) | an `Editor` record in [src/cactus/launcher.py](../src/cactus/launcher.py) | its CLI command, remote URI scheme and Windows process names (to close its window on WSL) |
| A platform (e.g. macOS) | [src/cactus/host.py](../src/cactus/host.py) | platform detection, and anything that differs: paths the editor sees, the host time zone, window handling |
