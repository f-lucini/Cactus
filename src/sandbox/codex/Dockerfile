# Analysis sandbox for `analysis.engine: codex`: the Codex CLI and nothing
# else. Built locally by `cactus scan`; see src/analyzer.py for how it is run
# (read-only root, tmpfs home, no capabilities, only the prompt, the system
# prompt and the schema mounted, every Codex tool turned off).
# Pinned to the Codex version the list of disabled tools was checked against
# (analyzer.CODEX_DISABLED_FEATURES); override with
# --build-arg CODEX_VERSION=... only after checking `codex features list`.
# checkov:skip=CKV_DOCKER_2: one CLI run per analysis, removed when it exits: no service to probe
FROM node:22-bookworm-slim

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# Codex's native binary verifies TLS against the system's CA store, which the
# slim image lacks (Node brings its own).
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Extra certificate authorities (~/.cactus/ca-certificates.pem, a company proxy's
# that inspects TLS), in the system's store before the download below; Node and
# the CLI then trust that store as well as their own list.
ARG EXTRA_CA_CERTS=""
RUN if [ -n "${EXTRA_CA_CERTS}" ]; then \
      printf '%s' "${EXTRA_CA_CERTS}" | base64 -d > /usr/local/share/ca-certificates/cactus-extra.crt \
      && update-ca-certificates; \
    fi
ENV NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt

ARG CODEX_VERSION=0.158.0
RUN npm install -g "@openai/codex@${CODEX_VERSION}" \
    && npm cache clean --force

# Non-root user with no home content: the home is a tmpfs at run time. USER by
# its uid, so that the image says it runs as non-root without a name lookup.
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin analyzer
USER 10001
WORKDIR /home/analyzer

ENV HOME=/home/analyzer \
    CODEX_HOME=/home/analyzer/.codex

ENTRYPOINT ["codex"]
