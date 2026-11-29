# Tools image for the work devcontainer: the AWS CLI v2, Terraform and git (and,
# with AGENT_CLI_PACKAGE, the agent's CLI; with EXTRA_APT_PACKAGES, the
# config's `tools`) baked in at build time so the container starts with nothing
# to download. Built once by `cactus` (see src/devcontainer.py,
# ensure_devcontainer_image) and reused by every session; the session's
# credentials are added at run time as a read-only mount, never baked in.
#
# FROM the same devcontainers base VS Code uses, so the `vscode` non-root user,
# its home and the default PATH are already there. Everything below installs as
# root into system locations; the container itself runs as `vscode` with
# no-new-privileges (see the devcontainer runArgs), so nothing installs at run time.
# checkov:skip=CKV_DOCKER_3: the base image's `vscode` user; devcontainer.json runs the container as it
# checkov:skip=CKV_DOCKER_2: an interactive work container the session watches itself, not a service to probe
# checkov:skip=CKV2_DOCKER_1: the only sudo here is the step that removes vscode's sudoers entry
FROM mcr.microsoft.com/devcontainers/base:ubuntu

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# --- Extra certificate authorities (~/.cactus/ca-certificates.pem) -----------
# A company proxy that inspects TLS (Zscaler and the like) signs every HTTPS
# connection with a CA of its own: added to the system's store first, before
# anything below downloads, as base64 PEM (devcontainer.ca_build_args).
# Certificates are public: nothing secret in the image's history.
ARG EXTRA_CA_CERTS=""
RUN set -eux; \
    if [ -n "${EXTRA_CA_CERTS}" ]; then \
      printf '%s' "${EXTRA_CA_CERTS}" | base64 -d > /usr/local/share/ca-certificates/cactus-extra.crt; \
      update-ca-certificates; \
    fi

# Every tool trusts the system's store, so the CAs above too: Node brings its
# own list, and Python's requests, the AWS CLI and pip bring certifi's. With no
# extra CA the store holds the same public ones.
ENV NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt \
    AWS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt

# --- AWS CLI v2 (GPG-verified) ----------------------------------------------
# The installer zip and its detached signature are verified against the AWS CLI
# team's published public key (fingerprint below, from the AWS CLI User Guide)
# before install, so a tampered download is rejected. The key is fetched from a
# keyserver by that exact fingerprint.
# A public key's fingerprint, not a secret (secret scanners read it as a hex string or an access key):
# checkov:skip=CKV_SECRET_2: the AWS CLI team's public GPG key fingerprint
# pragma: allowlist nextline secret
ARG AWSCLI_SIGNER_FINGERPRINT="FB5DB77FD5C118B80511ADA8A6310ACC4672475C"
# The built-in tools the config leaves out (`tools: [-aws-cli, -terraform]`),
# separated by spaces: their step installs nothing.
ARG WITHOUT_TOOLS=""
# git is part of the toolset (the base image ships it; installed explicitly so the
# guarantee does not depend on the base image's contents).
RUN set -eux; \
    arch="$(uname -m)"; \
    apt-get update; apt-get install -y --no-install-recommends unzip curl gnupg ca-certificates git; \
    git --version; \
    case " ${WITHOUT_TOOLS} " in *" aws-cli "*) exit 0;; esac; \
    curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-${arch}.zip" -o /tmp/awscliv2.zip; \
    curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-${arch}.zip.sig" -o /tmp/awscliv2.sig; \
    GNUPGHOME="$(mktemp -d)"; export GNUPGHOME; \
    ( gpg --batch --keyserver hkps://keyserver.ubuntu.com --recv-keys "${AWSCLI_SIGNER_FINGERPRINT}" \
      || gpg --batch --keyserver hkps://keys.openpgp.org --recv-keys "${AWSCLI_SIGNER_FINGERPRINT}" ); \
    gpg --batch --verify /tmp/awscliv2.sig /tmp/awscliv2.zip; \
    unzip -q /tmp/awscliv2.zip -d /tmp; \
    /tmp/aws/install --bin-dir /usr/local/bin --install-dir /usr/local/aws-cli; \
    rm -rf /tmp/aws /tmp/awscliv2.zip /tmp/awscliv2.sig "${GNUPGHOME}"; \
    aws --version

# --- Terraform (HashiCorp APT repo, GPG-verified) ---------------------------
# The repository key is kept only if it is the one with this fingerprint, as for
# NodeSource below: a key swapped on the download server fails the build instead
# of being trusted. HashiCorp's Linux package key since 2026-09-10, as listed on
# hashicorp.com/trust/security; when HashiCorp rotates it, update it here.
# A public fingerprint, not a secret:
# pragma: allowlist nextline secret
ARG HASHICORP_SIGNER_FINGERPRINT="D55C0D1AC78A8D8126CB631CFC9CA96ACA026560"
RUN set -eux; \
    case " ${WITHOUT_TOOLS} " in *" terraform "*) exit 0;; esac; \
    install -m 0755 -d /etc/apt/keyrings; \
    curl -fsSL https://apt.releases.hashicorp.com/gpg -o /tmp/hashicorp.key; \
    GNUPGHOME="$(mktemp -d)"; export GNUPGHOME; \
    gpg --batch --import /tmp/hashicorp.key; \
    gpg --batch --export "${HASHICORP_SIGNER_FINGERPRINT}" > /etc/apt/keyrings/hashicorp.gpg; \
    test -s /etc/apt/keyrings/hashicorp.gpg; \
    chmod a+r /etc/apt/keyrings/hashicorp.gpg; \
    rm -rf /tmp/hashicorp.key "${GNUPGHOME}"; unset GNUPGHOME; \
    echo "deb [signed-by=/etc/apt/keyrings/hashicorp.gpg] https://apt.releases.hashicorp.com $(. /etc/os-release && echo "$VERSION_CODENAME") main" \
      > /etc/apt/sources.list.d/hashicorp.list; \
    apt-get update; apt-get install -y --no-install-recommends terraform; rm -rf /var/lib/apt/lists/*; \
    ln -sf /usr/bin/terraform /usr/local/bin/terraform; \
    terraform version

# --- The agent's CLI (optional) ---------------------------------------------
# Off by default: the VS Code extensions need no CLI. With agent_cli, Node.js and
# the agents' npm packages (@anthropic-ai/claude-code, @openai/codex, or both,
# separated by a space) are installed here (one-time build cost, not a per-start one).
# NPM_CONFIG_IGNORE_SCRIPTS is deliberately NOT set at build time: both packages'
# postinstall fetches their native binary and must run. The runtime container
# still gets NPM_CONFIG_IGNORE_SCRIPTS=true from devcontainer.json, so a user's
# `npm install` inside the container cannot run lifecycle scripts.
ARG AGENT_CLI_PACKAGE=""
# Node.js comes from NodeSource's APT repository, the way Terraform comes from
# HashiCorp's: APT checks every package against the repository key, and no
# downloaded script runs as root. The key is kept only if it is the one with
# this fingerprint (NodeSource's signing key since 2016), so a key swapped on
# the download server fails the build instead of being trusted. A public fingerprint, not a secret:
# pragma: allowlist nextline secret
ARG NODESOURCE_SIGNER_FINGERPRINT="6F71F525282841EEDAF851B42F59B5F99B1BE0B4"
# The CLI's current release on purpose, as the extension installs it: not pinned.
# hadolint ignore=DL3016
RUN set -eux; \
    if [ -n "${AGENT_CLI_PACKAGE}" ]; then \
      install -m 0755 -d /etc/apt/keyrings; \
      curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key -o /tmp/nodesource.key; \
      GNUPGHOME="$(mktemp -d)"; export GNUPGHOME; \
      gpg --batch --import /tmp/nodesource.key; \
      gpg --batch --export "${NODESOURCE_SIGNER_FINGERPRINT}" > /etc/apt/keyrings/nodesource.gpg; \
      test -s /etc/apt/keyrings/nodesource.gpg; \
      chmod a+r /etc/apt/keyrings/nodesource.gpg; \
      rm -rf /tmp/nodesource.key "${GNUPGHOME}"; unset GNUPGHOME; \
      echo "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_22.x nodistro main" \
        > /etc/apt/sources.list.d/nodesource.list; \
      apt-get update; \
      apt-get install -y --no-install-recommends nodejs; \
      rm -rf /var/lib/apt/lists/*; \
      npm install -g ${AGENT_CLI_PACKAGE}; \
      npm cache clean --force; \
      npm ls -g --depth=0; \
    fi

# --- Extra tools (the config's `tools`) --------------------------------------
# Ubuntu packages from the distro repositories (APT-verified), so adding a tool
# needs no hand-written download step. The tool validates the names as package
# names before they reach this build arg; one image is built per distinct set.
ARG EXTRA_APT_PACKAGES=""
RUN set -eux; \
    if [ -n "${EXTRA_APT_PACKAGES}" ]; then \
      apt-get update; \
      apt-get install -y --no-install-recommends ${EXTRA_APT_PACKAGES}; \
      rm -rf /var/lib/apt/lists/*; \
    fi

# --- Python, pip, and IAM Policy Autopilot (awslabs, Apache-2.0) -------------
# Python is part of the toolset: a container with the AWS CLI and Terraform and
# no python3 is a surprise, and the agent writes scripts. pip comes with it, so
# a session can add a library without waiting for a new image.
#
# The EXTERNALLY-MANAGED marker is removed on purpose (PEP 668). Without it pip
# refuses every install in this image, `pip install --user` included, and the
# advice is to pass --break-system-packages, which is worse. Removed, pip does
# what it does in any container: the system location is not writable by the
# `vscode` user, so pip falls back to a user install under ~/.local, which is on
# PATH below. The system packages stay as apt put them, and the container is
# thrown away at the end of the session anyway.
#
# Autopilot is the tool the managed CLAUDE.md tells Claude to use for a
# least-privilege baseline before asking for a permission (see src/context.py),
# so it has to be on PATH. Its wheel ships one self-contained binary and the
# virtualenv is only the vehicle that installs it, out of the way of whatever
# the session installs later. The version is pinned: the image is rebuilt when
# this file changes, so an unpinned install would move under the user without
# a rebuild.
ARG IAM_POLICY_AUTOPILOT_VERSION=0.3.0
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends python3 python3-pip python3-venv; \
    rm -f /usr/lib/python3.*/EXTERNALLY-MANAGED; \
    python3 -m venv /opt/iam-policy-autopilot; \
    /opt/iam-policy-autopilot/bin/pip install --no-cache-dir --no-input \
      "iam-policy-autopilot==${IAM_POLICY_AUTOPILOT_VERSION}"; \
    ln -s /opt/iam-policy-autopilot/bin/iam-policy-autopilot /usr/local/bin/iam-policy-autopilot; \
    apt-get clean; rm -rf /var/lib/apt/lists/*; \
    python3 --version; pip --version; iam-policy-autopilot version

# --- MCP Proxy for AWS (aws, Apache-2.0; with mcp_only) -----------------------
# The bridge to the AWS MCP Server that `mcp_only` gives the agents (agents.py,
# aws_mcp_server): it signs each MCP request with the session's credentials.
# Its current release on purpose, as the agent's CLI: the server's tools change
# with it. The `-cli` distribution pins its own dependency tree, so a release
# brings the dependencies it was tested with. In a virtualenv of its own, like
# Autopilot.
ARG AWS_MCP_PROXY=""
# hadolint ignore=DL3013
RUN set -eux; \
    if [ -n "${AWS_MCP_PROXY}" ]; then \
      python3 -m venv /opt/mcp-proxy-for-aws; \
      /opt/mcp-proxy-for-aws/bin/pip install --no-cache-dir --no-input mcp-proxy-for-aws-cli; \
      ln -s /opt/mcp-proxy-for-aws/bin/mcp-proxy-for-aws-cli /usr/local/bin/mcp-proxy-for-aws-cli; \
      mcp-proxy-for-aws-cli --help > /dev/null; \
    fi

# Commands installed by `pip install --user` are runnable without a full path.
ENV PATH=/home/vscode/.local/bin:${PATH}

# The tool sends anonymous usage telemetry from 0.2.0 unless it is opted out.
# A cactus session is meant to make no unnecessary outbound calls, so it is off
# here as well as in devcontainer.json's containerEnv.
ENV DISABLE_IAM_POLICY_AUTOPILOT_TELEMETRY=true

# --- sshd, for editors that attach over SSH (Kiro) ---------------------------
# The binary and a root-owned configuration only (ssh/sshd_config): no service
# is started and nothing listens. An editor's ProxyCommand runs `sshd -i` through
# `docker exec`, one connection on its stdin and stdout, as the container user,
# through ssh/sshd, which hands the container's environment to the session.
# The host key is made here, per build, root-owned and readable: sshd runs as
# the container user, and verification means little when the transport is
# `docker exec` into a container the host names. The package's own host keys
# are removed.
COPY ssh/sshd_config ssh/sshd /etc/cactus/
RUN set -eux; \
    apt-get update; apt-get install -y --no-install-recommends openssh-server; \
    rm -f /etc/ssh/ssh_host_*; \
    ssh-keygen -q -t ed25519 -N '' -C cactus-container -f /etc/cactus/ssh_host_ed25519_key; \
    chmod 0644 /etc/cactus/ssh_host_ed25519_key /etc/cactus/sshd_config; \
    chmod 0755 /etc/cactus/sshd; \
    # Checked as the container user, the way it runs: sshd refuses a key that
    # is readable by others only when it belongs to the user running sshd.
    runuser -u vscode -- /usr/sbin/sshd -t -f /etc/cactus/sshd_config; \
    apt-get clean; rm -rf /var/lib/apt/lists/*

# --- The session window's own extension --------------------------------------
# Closes the editor's window when the session stops (session-window/extension.js).
# Placed where each editor's server keeps its extensions (VS Code, Cursor,
# Kiro): with no extensions.json there yet, the server adopts the folders it
# finds on its first start.
# The parent directories are created first, owned by vscode: COPY --chown
# leaves the ones it creates to root, and the editor then cannot install its
# server there (Kiro's is installed by cactus as vscode, too). On Linux hosts
# Dev Containers' user-id update chowns the home and hides that; on macOS and
# Windows it does not run.
RUN install -d -o vscode -g vscode \
      /home/vscode/.vscode-server /home/vscode/.vscode-server/extensions \
      /home/vscode/.cursor-server /home/vscode/.cursor-server/extensions \
      /home/vscode/.kiro-server /home/vscode/.kiro-server/extensions
COPY --chown=vscode:vscode session-window /home/vscode/.vscode-server/extensions/cactus.session-window-1.0.0
COPY --chown=vscode:vscode session-window /home/vscode/.cursor-server/extensions/cactus.session-window-1.0.0
COPY --chown=vscode:vscode session-window /home/vscode/.kiro-server/extensions/cactus.session-window-1.0.0

# --- The editor's own AI --------------------------------------------------------
# Kiro's AI reads its global steering, hooks and MCP servers under ~/.kiro in
# the container, where the session mounts its own files read-only (agents.py,
# editor_ai_files; the MCP one with lock_installs). Made here, owned by vscode:
# Docker would make the missing directories root's, and Kiro could then write
# none of its own there.
RUN install -d -o vscode -g vscode /home/vscode/.kiro /home/vscode/.kiro/steering /home/vscode/.kiro/hooks \
      /home/vscode/.kiro/settings

# --- No sudo -------------------------------------------------------------------
# The base image gives `vscode` passwordless sudo. no-new-privileges already
# keeps setuid from working in the container; the entry goes too, so root stays
# out of reach should a session ever run without that flag.
RUN set -eux; \
    rm -f /etc/sudoers.d/vscode; \
    if grep -rqs NOPASSWD /etc/sudoers /etc/sudoers.d; then echo "passwordless sudo left" >&2; exit 1; fi

# --- The container's prompt ------------------------------------------------------
# A shell in the container (`docker exec ... bash -l`, which cactus prints after
# a start without an editor, or the editor's terminal) says so in green before
# the base image's prompt: next to the session's own terminal on the host, the
# two are never mistaken for each other. $PS1 is written as is, for the shell
# that reads .bashrc to expand.
# hadolint ignore=SC2016
RUN printf '\n%s\n' 'case "$PS1" in *"cactus container"*) ;; *) PS1="\[\e[1;32m\][cactus container]\[\e[0m\] $PS1" ;; esac' \
      >> /home/vscode/.bashrc

# Keep the image small; leave the base image's ENTRYPOINT/CMD untouched so the
# Dev Containers CLI drives it exactly as it would the plain base image.
RUN apt-get clean; rm -rf /var/lib/apt/lists/*
