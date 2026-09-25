"""
The coding agent that runs in the container, and how it signs in to its model.

One agent today: Claude Code (the VS Code extension, optionally the CLI). What
the rest of the tool needs to know about it - where it keeps its state, where
it reads managed instructions and settings, which extension to install - is
the `Agent` record below, so a second agent (Codex, for example) is a second
record plus its own sign-in, not a hunt through devcontainer.py and session.py.

How the agent reaches its model (`auth:` in the config, one mode per user):

- `login` (default): the claude.ai sign-in - Pro, Max, Team and Enterprise
  plans, and Claude Console accounts - done once with /login inside a
  container. The OAuth token is shared between workspaces by the host
  (login.py); the analysis sandbox reuses it.
- `bedrock`: Amazon Bedrock, with everything on the AWS side prepared by the
  user beforehand: a host profile dedicated to Claude Code
  (`auth.claude_profile`) whose identity can invoke the Claude models, with
  model access, Marketplace subscription and Anthropic's use-case form already
  done. The tool enables, subscribes and deploys nothing for it. The profile is
  copied into the container's AWS config under its own name, as the session's
  profiles are: the host resolves it to its temporary credentials (SSO, role
  or credential_process), writes them to a file of the session's read-only
  ~/.aws and renews them; the profile's own configuration, SSO cache and keys
  stay on the host. Claude Code selects it with AWS_PROFILE in its managed
  settings. It is a different profile from `analysis.profile`, the host
  profile the analyses (report, review of permission requests, monitoring) run
  on with Amazon Nova (bedrock.py), which never reaches the container.

Not supported yet (documented, not implemented): Google Vertex AI / Agent
Platform, Microsoft Foundry, an Anthropic API key through `apiKeyHelper`, an LLM
gateway (`ANTHROPIC_BASE_URL`), Bedrock's Mantle endpoint.
"""

import json
from dataclasses import dataclass
from typing import Optional

AUTH_LOGIN = "login"
AUTH_BEDROCK = "bedrock"
AUTH_MODES = (AUTH_LOGIN, AUTH_BEDROCK)


@dataclass(frozen=True)
class Agent:
    """What the tool needs to know about a coding agent to run it in the container."""

    name: str
    # VS Code extension installed in the container.
    vscode_extension: str
    # The agent's state directory in the container, and the variable that points it there.
    home: str
    home_env: str
    # Where the agent reads managed (organization-level) instructions and
    # settings, which user and project settings cannot override.
    managed_dir: str
    instructions_file: str
    managed_settings_file: str
    # The sign-in file inside `home` (auth `login`), shared between workspaces.
    login_file: str
    auth_modes: tuple[str, ...]


CLAUDE_CODE = Agent(
    name="claude-code",
    vscode_extension="anthropic.claude-code",
    home="/home/vscode/.claude",
    home_env="CLAUDE_CONFIG_DIR",
    managed_dir="/etc/claude-code",
    instructions_file="CLAUDE.md",
    managed_settings_file="managed-settings.json",
    login_file=".credentials.json",
    auth_modes=AUTH_MODES,
)

# --- Bedrock ------------------------------------------------------------------


def bedrock_env(profile: str, region: str, model: Optional[str] = None) -> dict[str, str]:
    """The environment that points Claude Code at Bedrock through the container profile `profile`."""
    env = {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_PROFILE": profile, "AWS_REGION": region}
    if model:
        env["ANTHROPIC_MODEL"] = model
    return env


def managed_settings(profile: str, region: str, model: Optional[str] = None) -> str:
    """
    Claude Code's managed settings for a Bedrock session: the Bedrock switch,
    the Claude profile of the container's AWS config and the region, in `env`.
    Managed settings win over the user and project settings the agent could
    write, so the agent cannot point Claude Code at another profile.
    """
    return json.dumps({"env": bedrock_env(profile, region, model)}, indent=2) + "\n"
