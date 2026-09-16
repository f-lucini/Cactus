# Analysis sandbox: the Claude CLI and nothing else. Built locally by
# `claude-session report`; see claude_session/analyzer.py for how it is run
# (read-only root, tmpfs home, no capabilities, only the prompt file mounted).
# Pinned to the Claude Code version this tool was verified against; override
# with --build-arg CLAUDE_CODE_VERSION=... if needed.
FROM node:22-bookworm-slim

ARG CLAUDE_CODE_VERSION=2.1.71
RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
    && npm cache clean --force

# Non-root user with no home content: the home is a tmpfs at run time.
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin analyzer
USER analyzer
WORKDIR /home/analyzer

ENV HOME=/home/analyzer \
    CLAUDE_CONFIG_DIR=/home/analyzer/.claude \
    DISABLE_AUTOUPDATER=1 \
    DISABLE_TELEMETRY=1 \
    DISABLE_ERROR_REPORTING=1 \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1

ENTRYPOINT ["claude"]
