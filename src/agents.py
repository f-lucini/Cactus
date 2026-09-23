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
- `bedrock`: Amazon Bedrock in an AWS account the user reaches with a host
  profile (`auth.profile`). No credential file is copied from the host: the host
  assumes the cactus role in that account with a session policy that allows
  only invoking models, and hands the result to Claude Code the same way the
  session's AWS profiles are handed to the agent - a credential file in a
  per-session directory, mounted read-only, renewed before it expires. Claude
  Code reads it through `awsCredentialExport` in its managed settings, so the
  Bedrock credentials are not an AWS profile of the session and do not leak
  into the agent's shell environment. The analysis sandbox gets its own
  short-lived credentials of the same kind.

Not supported yet (documented, not implemented): Google Vertex AI / Agent
Platform, Microsoft Foundry, an Anthropic API key through `apiKeyHelper`, an LLM
gateway (`ANTHROPIC_BASE_URL`), Bedrock's Mantle endpoint.
"""

import json
import secrets
from dataclasses import dataclass
from typing import Any, Optional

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

# Where the Bedrock credential file is mounted in the container (read-only).
AGENT_AUTH_MOUNT = "/run/cactus/agent-auth"
BEDROCK_CREDENTIALS_FILE = "bedrock.json"

# The session policy of the Bedrock credentials: invoking models and reading
# inference profiles, nothing else (the IAM policy of the Claude Code on
# Amazon Bedrock guide, marketplace subscription left out: enable the models
# in the account once instead).
BEDROCK_POLICY: dict[str, Any] = {
    "Version": "2012-10-17",
    "Statement": [{
        "Sid": "InvokeModels",
        "Effect": "Allow",
        "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream",
                   "bedrock:ListInferenceProfiles", "bedrock:GetInferenceProfile"],
        "Resource": ["arn:aws:bedrock:*:*:inference-profile/*", "arn:aws:bedrock:*:*:application-inference-profile/*",
                     "arn:aws:bedrock:*:*:foundation-model/*"],
    }],
}


def bedrock_env(region: str, model: Optional[str] = None) -> dict[str, str]:
    """The environment that points Claude Code at Bedrock (credentials come separately)."""
    env = {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": region}
    if model:
        env["ANTHROPIC_MODEL"] = model
    return env


def managed_settings(region: str, model: Optional[str] = None) -> str:
    """
    Claude Code's managed settings for a Bedrock session: the Bedrock switch
    and region in `env` (settings env does not reach the agent's shell), and
    `awsCredentialExport` reading the mounted credential file, which has the
    `credential_process` shape Claude Code accepts. Managed settings win over
    the user and project settings the agent could write.
    """
    return json.dumps({
        "env": bedrock_env(region, model),
        "awsCredentialExport": f"cat {AGENT_AUTH_MOUNT}/{BEDROCK_CREDENTIALS_FILE}",
    }, indent=2) + "\n"


def analysis_session_name() -> str:
    """RoleSessionName of the analysis sandbox's Bedrock credentials (the trust policy wants `claude-*`)."""
    return f"claude-analysis-{secrets.token_hex(6)}"


def bedrock_analysis_env(config: Any) -> dict[str, str]:
    """
    The environment for the analysis sandbox in `bedrock` mode: the Bedrock
    switch, the region, and credentials of their own - the cactus role in the
    Bedrock account, assumed from the host profile with the invoke-only policy,
    one hour at most. Passed as `-e NAME`, never on a command line.

    Raises:
        botocore ClientError / BotoCoreError: the role could not be assumed.
    """
    import boto3

    from .credentials import AssumeRoleParams, assume_role, is_source_identity_denied
    from .policies import compose_inline
    from .session import build_role_arn, source_identity_for

    auth = config.auth
    host = boto3.Session(profile_name=auth.profile, region_name=auth.region or config.region)
    sts = host.client("sts")
    identity = sts.get_caller_identity()
    document, _ = compose_inline(BEDROCK_POLICY)
    params = AssumeRoleParams(
        role_arn=build_role_arn(identity["Account"], config.role_for(auth.profile)),
        session_name=analysis_session_name(), inline_policy=document,
        source_identity=source_identity_for(identity["Arn"]),
    )
    try:
        credentials = assume_role(sts, params)
    except Exception as e:  # a trust policy without sts:SetSourceIdentity: go without, as sessions do
        if not (params.source_identity and is_source_identity_denied(e)):
            raise
        params.source_identity = None
        credentials = assume_role(sts, params)
    return {
        **bedrock_env(auth.region or host.region_name or "us-east-1", auth.model),
        "AWS_ACCESS_KEY_ID": credentials.access_key_id,
        "AWS_SECRET_ACCESS_KEY": credentials.secret_access_key,
        "AWS_SESSION_TOKEN": credentials.session_token,
    }
