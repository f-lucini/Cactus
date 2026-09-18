# Adding extensions and tools

The container is built from a **prebuilt tools image** and a generated
`devcontainer.json`. There are two things you may want to add:

- **VS Code extensions** — editor features (syntax highlighting, linters that run
  in the editor). These live in `devcontainer.json` and install per container.
- **CLI tools** — binaries you run in the terminal (e.g. `tflint`, `jq`, an MCP
  server, `iam-policy-autopilot`). For these to be **persistent and fast** they
  belong in the tools image, which is built once and reused by every session.

Everything here keeps the security model: nothing is downloaded when the
container *starts*, the container runs as the non-root `vscode` user, and the
image is built on the host, not fetched at run time.

## VS Code extensions

Add extension ids (`publisher.name`) to `extensions` in the config. `claude-code`
is always installed; yours are added after it.

```yaml
# ~/.claude-session/claude-session.yaml
extensions:
  - hashicorp.terraform      # Terraform language support + syntax check
  - ms-python.python
```

Find an extension's id on its Marketplace page (the "Unique Identifier" field) or
with `code --list-extensions`. The change takes effect on the next
`claude-session start` (the container is recreated, so extensions reinstall).

### Per workspace

The config is global by default. For a project that needs its own set, keep a
config file next to the project and start with `--config`:

```bash
claude-session ~/work/infra --config ~/work/infra/claude-session.yaml
```

That file can differ only where you want (for example a longer `extensions`
list); everything else falls back to the built-in defaults.

## Persistent CLI tools (the tools image)

The tools image is built once from
[claude_session/devcontainer-image/Dockerfile](../claude_session/devcontainer-image/Dockerfile)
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
docker rmi claude-session-devcontainer claude-session-devcontainer-cli 2>/dev/null || true
claude-session ~/my-project        # rebuilds the image once, then starts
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

When a task needs an AWS permission the session denies and you want a tight,
least-privilege policy to request, `iam-policy-autopilot` (AWS open source,
Apache-2.0) can derive a baseline from your code:

```bash
uvx iam-policy-autopilot generate-policies ./src        # offline, no AWS credentials, no account changes
```

`generate-policies` runs offline and changes nothing in AWS. Treat its output as
a **starting point**: review it, drop anything the task does not need, pin
resource ARNs, and only then put it in a `claude-perm` request. (Its
`fix-access-denied` subcommand does call AWS and can upload policies — do not use
that inside a session; the session's credentials are deliberately narrow.)

Install it in the image if you use it often (add a `pipx`/`uv` install line as
above), or run it on the host and paste the reviewed statements.
