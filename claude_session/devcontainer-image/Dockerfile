# Tools image for the work devcontainer: the AWS CLI v2 and Terraform (and, with
# INCLUDE_CLAUDE_CLI=true, the Claude Code CLI) baked in at build time so the
# container starts with nothing to download. Built once by `claude-session` (see
# claude_session/devcontainer.py, ensure_devcontainer_image) and reused by every
# session; the session's credentials are added at run time as a read-only mount,
# never baked in.
#
# FROM the same devcontainers base VS Code uses, so the `vscode` non-root user,
# its home and the default PATH are already there. Everything below installs as
# root into system locations; the container itself runs as `vscode` with
# no-new-privileges (see the devcontainer runArgs), so nothing installs at run time.
FROM mcr.microsoft.com/devcontainers/base:ubuntu

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# --- AWS CLI v2 (GPG-verified) ----------------------------------------------
# The installer zip and its detached signature are verified against the AWS CLI
# team's published public key (fingerprint below, from the AWS CLI User Guide)
# before install, so a tampered download is rejected. The key is fetched from a
# keyserver by that exact fingerprint.
ARG AWSCLI_KEY_FINGERPRINT="FB5DB77FD5C118B80511ADA8A6310ACC4672475C"
RUN set -eux; \
    arch="$(uname -m)"; \
    apt-get update; apt-get install -y --no-install-recommends unzip curl gnupg ca-certificates; \
    curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-${arch}.zip" -o /tmp/awscliv2.zip; \
    curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-${arch}.zip.sig" -o /tmp/awscliv2.sig; \
    export GNUPGHOME="$(mktemp -d)"; \
    ( gpg --batch --keyserver hkps://keyserver.ubuntu.com --recv-keys "${AWSCLI_KEY_FINGERPRINT}" \
      || gpg --batch --keyserver hkps://keys.openpgp.org --recv-keys "${AWSCLI_KEY_FINGERPRINT}" ); \
    gpg --batch --verify /tmp/awscliv2.sig /tmp/awscliv2.zip; \
    unzip -q /tmp/awscliv2.zip -d /tmp; \
    /tmp/aws/install --bin-dir /usr/local/bin --install-dir /usr/local/aws-cli; \
    rm -rf /tmp/aws /tmp/awscliv2.zip /tmp/awscliv2.sig "${GNUPGHOME}"; \
    aws --version

# --- Terraform (HashiCorp APT repo, GPG-verified) ---------------------------
RUN set -eux; \
    install -m 0755 -d /etc/apt/keyrings; \
    curl -fsSL https://apt.releases.hashicorp.com/gpg | gpg --dearmor -o /etc/apt/keyrings/hashicorp.gpg; \
    chmod a+r /etc/apt/keyrings/hashicorp.gpg; \
    echo "deb [signed-by=/etc/apt/keyrings/hashicorp.gpg] https://apt.releases.hashicorp.com $(. /etc/os-release && echo "$VERSION_CODENAME") main" \
      > /etc/apt/sources.list.d/hashicorp.list; \
    apt-get update; apt-get install -y --no-install-recommends terraform; \
    ln -sf /usr/bin/terraform /usr/local/bin/terraform; \
    terraform version

# --- Claude Code CLI (optional) ---------------------------------------------
# Off by default: the VS Code extension needs no CLI. When on, Node.js and the
# Claude Code CLI are installed here (one-time build cost, not a per-start one).
# NPM_CONFIG_IGNORE_SCRIPTS is deliberately NOT set at build time: the claude-code
# package's postinstall fetches its native binary and must run. The runtime
# container still gets NPM_CONFIG_IGNORE_SCRIPTS=true from devcontainer.json, so a
# user's `npm install` inside the container cannot run lifecycle scripts.
ARG INCLUDE_CLAUDE_CLI=false
RUN set -eux; \
    if [ "${INCLUDE_CLAUDE_CLI}" = "true" ]; then \
      curl -fsSL https://deb.nodesource.com/setup_22.x | bash -; \
      apt-get install -y --no-install-recommends nodejs; \
      npm install -g @anthropic-ai/claude-code; \
      npm cache clean --force; \
      claude --version; \
    fi

# Keep the image small; leave the base image's ENTRYPOINT/CMD untouched so the
# Dev Containers CLI drives it exactly as it would the plain base image.
RUN apt-get clean; rm -rf /var/lib/apt/lists/*
