"""
The coding agent that runs in the container, and how it signs in to its model.

Two agents, chosen per user or per session (`agent:`, `--agent`): Claude Code
(the default) and OpenAI Codex, each as its VS Code extension and optionally
its CLI baked into the tools image (`agent_cli`). A session can run both
(`agent: [claude-code, codex]`): each keeps its own home, login, managed
files and transcripts, so nothing below is shared between them; the first
one named is the session's primary agent, which only orders what is shown. What the rest of the tool
needs to know about an agent - where it keeps its state and its login, where
it reads managed (organization-level) instructions and settings, which files
are its transcripts - is the `Agent` record below. The AWS side does not
depend on the agent at all.

Managed configuration, the layer the agent's user and project settings cannot
override, follows each agent's own convention and is mounted read-only:

- Claude Code: `/etc/claude-code/CLAUDE.md` (instructions) and
  `/etc/claude-code/managed-settings.json` (hooks, and the Bedrock switch).
- Codex: `/etc/codex/requirements.toml`, the administrator's requirements:
  `additional_developer_instructions` (the same instructions), the hooks,
  and for Bedrock the provider and its profile. `/etc/codex/config.toml`
  (the system layer) sets the defaults: full access, because Codex's own
  sandbox needs user namespaces (bubblewrap) or Landlock, which the
  confined container does not offer - the container is the sandbox, as it
  is for Claude Code. `requirements.toml` refuses the sandbox modes that
  would only fail there.

Both agents get the same two hooks (journal.py): every prompt the user sends
and every tool call, before it runs, is recorded on the host by
`cactus-record`, which waits until the host has copied the transcript.
Claude Code gets them twice: in its managed settings, and in a file it is
started with (`--settings`, by `cactus-claude`), because a claude.ai
organization's own settings replace the managed settings file whole
(CLAUDE_SESSION_SETTINGS).

`lock_installs` (off by default) takes from the agent what it could add to
itself: MCP servers, hooks and plugins. Claude Code gets `managed-mcp.json`,
which leaves it the config's `mcp_servers` alone, and in its managed settings
managed hooks only, no plugin marketplace and no plugins synced from the
claude.ai account; Codex gets the same in requirements.toml (an MCP allowlist
of the config's servers, managed hooks only, plugins off). The editor's own
AI gets what its editor allows (editor_ai_files). The servers themselves,
`mcp_servers`, go where each agent reads its own: `managed-mcp.json`, Codex's
system config.toml, Kiro's user mcp.json. They are in the container, readable
by the agent: no secrets in them. `mcp_only` adds the AWS MCP Server to them
(aws_mcp_server), the one way to AWS that the session policy then leaves.

How the agent reaches its model (`auth:` in the config, one mode per user):

- `login` (default): the agent's own sign-in, done once inside a container -
  claude.ai (Pro, Max, Team, Enterprise) or a Claude Console account for
  Claude Code; ChatGPT or an OpenAI API key (`codex login`) for Codex. The
  login file is shared between workspaces by the host (login.py); the
  analysis sandbox reuses Claude's.
- `bedrock`: Amazon Bedrock, with everything on the AWS side prepared by the
  user beforehand: a host profile dedicated to the agent (`auth.agent_profile`)
  whose identity can invoke the models, with model
  access (and for Anthropic's models the Marketplace subscription and the
  use-case form) already done. The tool enables, subscribes and deploys
  nothing for it. The profile is copied into the container's AWS config under
  its own name, as the session's profiles are: the host resolves it to its
  temporary credentials, scopes them down to calling models
  (credentials.MODEL_ACCESS_POLICY), writes them to a file of the session's
  read-only ~/.aws and renews them; the profile's own configuration, SSO cache and keys
  stay on the host. Claude Code selects it with AWS_PROFILE in its managed
  settings; Codex uses its built-in `amazon-bedrock` provider (the Bedrock
  Mantle endpoint, SigV4 with that profile), pinned in requirements.toml. The
  analysis sandbox's CLI signs in the same way (analyzer.SandboxBedrock). It
  is a different profile from `analysis.profile`, the host profile the
  analyses run on with Amazon Nova (bedrock.py), which never reaches a
  container.

Not supported yet (documented, not implemented): Google Vertex AI / Agent
Platform, Microsoft Foundry, an Anthropic API key through `apiKeyHelper`, an LLM
gateway (`ANTHROPIC_BASE_URL`).

A session can also run no agent of cactus's (`agent: none`, the default with
Cursor and Kiro, whose own AI is there already). Their AI then gets, where the
editor has a way that its user and project files do not override, what the
agents get from their managed files (editor_ai_files): Kiro reads global
steering (`~/.kiro/steering/`) and global hooks (`~/.kiro/hooks/*.json`, the
same contract as Claude Code's: JSON on stdin, exit 2 refuses) in the
container, where its AI runs; Cursor reads an administrator's hooks file,
`/etc/cursor/hooks.json`, from the container too. Both files are mounted
read-only, and the hooks run `cactus-record` naming the editor, so the
journal keeps their prompts and tool calls apart from an agent's.
"""

import fnmatch
import json
import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence, Union

# The effort levels each agent's CLI takes; a level it does not take is never passed to it (a config file may
# name any known level, models: is one setting for every agent). Claude Code: `--effort`,
# CLAUDE_CODE_EFFORT_LEVEL, its effortLevel setting all but max. Codex: model_reasoning_effort. Kiro's CLI:
# --effort. Cursor's CLI takes none: the effort comes with the model's variant.
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
CODEX_EFFORTS = ("minimal", "low", "medium", "high", "xhigh")
KIRO_EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")

AUTH_LOGIN = "login"
AUTH_BEDROCK = "bedrock"
AUTH_MODES = (AUTH_LOGIN, AUTH_BEDROCK)
# auth.host_login: the agent's login made on the host shared with the containers (and Claude Code's kept
# alive on the host), or kept apart from them.
HOST_LOGIN_SHARE = "share"
HOST_LOGIN_SEPARATE = "separate"
HOST_LOGIN_MODES = (HOST_LOGIN_SHARE, HOST_LOGIN_SEPARATE)

# The hook command both agents run (container-bin/cactus-record, mounted read-only).
RECORD_COMMAND = "/usr/local/bin/cactus-record"
# Claude Code's journal hooks a second time, in a file of the managed directory that Claude Code reads only as
# `--settings`: with a claude.ai login the organization's settings from claude.ai replace the managed settings
# file whole, while --settings is merged with them. container-bin/cactus-claude passes it, mounted read-only as
# the extension's process wrapper (CLAUDE_WRAPPER, claudeCode.claudeProcessWrapper) and ahead of the CLI on
# PATH (CLAUDE_SHIM). Claude Code runs a hook named in both files once.
CLAUDE_SESSION_SETTINGS = "cactus-settings.json"
CLAUDE_WRAPPER = "/usr/local/bin/cactus-claude"
CLAUDE_SHIM = "/usr/local/bin/claude"
# What Claude Code and Codex give a hook before it is killed. cactus-record
# gives up sooner (journal.py, RECORD_WAIT_SECONDS; ASK_SECONDS when the host
# holds a call for the user's answer on the mobile device) and then refuses
# the call itself: a hook that times out lets the call through.
RECORD_HOOK_TIMEOUT = 960


@dataclass(frozen=True)
class Agent:
    """What the tool needs to know about a coding agent to run it in the container."""

    name: str
    title: str
    # VS Code extension installed in the container (on Open VSX too, for
    # the editors that use it).
    vscode_extension: str
    # The agent's state directory in the container, and the variable that points it there.
    home: str
    home_env: str
    # On the host: workspaces/<hash>/<data_dir> is mounted as `home`, and
    # <auth_dir>/<login_file> is the login shared between workspaces.
    data_dir: str
    auth_dir: str
    login_file: str
    # The host's own copy of the agent (a login made there is picked up):
    # $<host_home_env>, else ~/<host_home>.
    host_home: str
    host_home_env: str
    # Where the agent reads managed (organization-level) configuration, which
    # user and project settings cannot override; mounted read-only.
    managed_dir: str
    # The session's instructions, as a file in the managed directory. Claude
    # Code loads it from there; Codex gets the same text in requirements.toml
    # and the file is only the readable copy.
    instructions_file: str
    managed_settings_file: str
    # The agent's transcripts under `home` (globs), copied to the host while
    # the session runs (journal.py), and its prompt history.
    transcript_globs: tuple[str, ...]
    history_file: str
    # npm package of the CLI (agent_cli: true bakes it into the tools image).
    cli_package: str
    cli_command: str
    # Hosts the agent needs with auth `login` (egress: allowlist).
    login_hosts: tuple[str, ...]
    auth_modes: tuple[str, ...]
    # Not every feature and platform is checked with it (docs/agents-and-editors.md).
    experimental: bool = False
    # What in `home` runs commands, or instructs the agent, in every later
    # session on the workspace, whatever its profiles: the keys of JSON
    # settings files (`a.*.b`: key b of every entry of a), and files or
    # directories hashed whole, minus `persistent_skip`. The container writes
    # them; the host reports changes, it does not block them (gitguard.py).
    persistent_settings: tuple[tuple[str, tuple[str, ...]], ...] = ()
    persistent_paths: tuple[str, ...] = ()
    persistent_skip: tuple[str, ...] = ()


CLAUDE_CODE = Agent(
    name="claude-code",
    title="Claude Code",
    vscode_extension="anthropic.claude-code",
    home="/home/vscode/.claude",
    home_env="CLAUDE_CONFIG_DIR",
    data_dir="claude-data",
    auth_dir="claude-auth",
    login_file=".credentials.json",
    host_home=".claude",
    host_home_env="CLAUDE_CONFIG_DIR",
    managed_dir="/etc/claude-code",
    instructions_file="CLAUDE.md",
    managed_settings_file="managed-settings.json",
    # Sessions, and the subagents' transcripts next to them.
    transcript_globs=("projects/*/*.jsonl", "projects/*/*/subagents/*.jsonl"),
    history_file="history.jsonl",
    cli_package="@anthropic-ai/claude-code",
    cli_command="claude",
    login_hosts=("api.anthropic.com", "console.anthropic.com", "platform.claude.com", "claude.ai"),
    auth_modes=AUTH_MODES,
    # Commands it runs (hooks, helpers, MCP servers, plugins), what it may do
    # without asking, its environment; the user-level MCP servers are in
    # .claude.json, next to the rest of its state.
    persistent_settings=(
        ("settings.json", ("hooks", "disableAllHooks", "statusLine", "apiKeyHelper", "awsAuthRefresh",
                           "awsCredentialExport", "otelHeadersHelper", "env", "permissions", "enabledPlugins",
                           "extraKnownMarketplaces")),
        (".claude.json", ("mcpServers", "projects.*.mcpServers")),
    ),
    persistent_paths=("CLAUDE.md", "agents", "commands", "skills", "plugins/installed_plugins.json",
                      "plugins/known_marketplaces.json"),
    # The skills the account syncs, which Claude Code downloads itself, and those removed.
    persistent_skip=("skills/synced", "skills/.trash"),
)

CODEX = Agent(
    name="codex",
    title="Codex",
    vscode_extension="openai.chatgpt",
    home="/home/vscode/.codex",
    home_env="CODEX_HOME",
    data_dir="codex-data",
    auth_dir="codex-auth",
    login_file="auth.json",
    host_home=".codex",
    host_home_env="CODEX_HOME",
    managed_dir="/etc/codex",
    instructions_file="AGENTS.md",
    managed_settings_file="requirements.toml",
    # sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl
    transcript_globs=("sessions/*/*/*/*.jsonl",),
    history_file="history.jsonl",
    cli_package="@openai/codex",
    cli_command="codex",
    # The ChatGPT sign-in and the API (with an API key too).
    login_hosts=("api.openai.com", "auth.openai.com", "chatgpt.com"),
    auth_modes=AUTH_MODES,
    experimental=True,
    # config.toml is TOML (no parser before Python 3.11): hashed whole.
    persistent_paths=("config.toml", "AGENTS.md", "AGENTS.override.md", "prompts", "skills", "rules"),
    # The skills Codex installs itself, and rewrites when it updates.
    persistent_skip=("skills/.system",),
)

AGENTS = {agent.name: agent for agent in (CLAUDE_CODE, CODEX)}
DEFAULT_AGENT = CLAUDE_CODE.name
# `agent: none`: no agent of cactus's, the editor's own AI only.
NO_AGENT = "none"


def agent_named(name: Optional[str]) -> Agent:
    """The record for a configured agent name (None: the default)."""
    try:
        return AGENTS[name or DEFAULT_AGENT]
    except KeyError:
        raise ValueError(f"agent must be one of {', '.join(AGENTS)}") from None


def parse_agent_names(value: Union[None, str, Iterable[str]]) -> list[str]:
    """
    The agents a config value, a flag or a request names: one name, names
    separated by commas, or a list of them; None or an empty string is the
    default. `none`, or an empty list, is no agent at all (the editor's own
    AI). In the order given, without repeats.
    """
    if value is None:
        return [DEFAULT_AGENT]
    items = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)):
        raise ValueError(f"agent must be one of {', '.join(AGENTS)}, or a list of them")
    if list(items) == [] or [str(i).strip() for i in items] == [NO_AGENT]:
        return []
    names: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError(f"agent must be one of {', '.join(AGENTS)}, or a list of them")
        name = item.strip()
        if not name:
            continue
        if name not in AGENTS:
            raise ValueError(f"agent must be one of {', '.join(AGENTS)}, or a list of them (got {name!r})")
        if name not in names:
            names.append(name)
    return names or [DEFAULT_AGENT]


def as_agents(value: Union[Agent, Iterable[Agent]]) -> tuple[Agent, ...]:
    """One agent or several, as a tuple: callers pass either."""
    return (value,) if isinstance(value, Agent) else tuple(value)


def agents_title(agents: Union[Agent, Iterable[Agent]]) -> str:
    """How the text names the session's agents: "Claude Code", "Claude Code and Codex"."""
    titles = [agent.title for agent in as_agents(agents)]
    if not titles:
        return "no coding agent"
    return titles[0] if len(titles) == 1 else ", ".join(titles[:-1]) + " and " + titles[-1]


@dataclass(frozen=True)
class BedrockAccess:
    """auth `bedrock`: the container profile the agent reaches Bedrock with."""

    profile: str
    region: str
    model: Optional[str] = None


@dataclass(frozen=True)
class McpServer:
    """One of the config's `mcp_servers`: a command (stdio) or a URL (streamable HTTP)."""

    name: str
    command: Optional[str] = None
    args: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    url: Optional[str] = None

    def entry(self) -> dict[str, Any]:
        """The server in the `mcpServers` shape Claude Code's and Kiro's files share."""
        if self.url:
            return {"type": "http", "url": self.url}
        entry: dict[str, Any] = {"type": "stdio", "command": self.command, "args": list(self.args)}
        if self.env:
            entry["env"] = dict(self.env)
        return entry


# Claude Code's managed MCP file, next to its managed settings: with it, the
# servers it lists are the only ones Claude Code runs (`claude mcp add` fails).
CLAUDE_MANAGED_MCP = "managed-mcp.json"


def mcp_servers_json(servers: Iterable[McpServer]) -> str:
    """`{"mcpServers": {...}}`: Claude Code's managed-mcp.json, Kiro's mcp.json."""
    return json.dumps({"mcpServers": {s.name: s.entry() for s in servers}}, indent=2) + "\n"


# `mcp_only`: the AWS MCP Server, reached through AWS's own proxy, baked into
# the tools image for it (devcontainer-image/Dockerfile), which signs each
# request with the session's credentials from the container's ~/.aws.
AWS_MCP_SERVER = "aws-mcp"
# Its tools, allowed whatever `allowed_tools` lists: without them mcp_only leaves no way to AWS.
AWS_MCP_TOOLS = f"mcp__{AWS_MCP_SERVER}__*"
AWS_MCP_PROXY = "mcp-proxy-for-aws-cli"
# The Regions the server has an endpoint in (docs.aws.amazon.com/general/latest/gr/aws-mcp.html).
AWS_MCP_REGIONS = ("us-east-1", "us-west-2", "ap-southeast-1", "ap-southeast-2", "ap-northeast-1",
                   "eu-central-1", "eu-west-1", "eu-west-2")


def aws_mcp_server(profiles: Sequence[str], region: str) -> McpServer:
    """
    The AWS MCP Server on the session's profiles, the first being the one a
    call uses unless it names another (the proxy's `aws_profile`). Its
    endpoint is the profile's Region when the server has one there, else one
    on the same continent, else us-east-1; calls default to the profile's
    Region either way.
    """
    endpoint = region if region in AWS_MCP_REGIONS else \
        {"eu": "eu-central-1", "ap": "ap-southeast-1"}.get(region.split("-")[0], "us-east-1")
    return McpServer(AWS_MCP_SERVER, command=AWS_MCP_PROXY, args=(
        f"https://aws-mcp.{endpoint}.api.aws/mcp", "--region", endpoint, "--metadata", f"AWS_REGION={region}",
        "--disable-telemetry", "--profile", *profiles))


def managed_files(agent: Agent, instructions: Optional[str] = None,
                  bedrock: Optional[BedrockAccess] = None, record: bool = True,
                  allowed_tools: Optional[list[str]] = None, choice: Any = None,
                  lock_installs: bool = False, mcp_servers: Iterable[McpServer] = ()) -> dict[str, str]:
    """
    The files of the agent's managed directory for one session, by name.

    Args:
        instructions: the session's instructions (context.py), or None
            without `ask_access`.
        bedrock: the model access for auth `bedrock`.
        record: the journal hooks (journal.py); off only in tests.
        allowed_tools: config `allowed_tools`. The host refuses other tool
            calls (journal.py); for Claude Code the MCP servers they name
            are also the only ones it starts (mcp_servers_allowed).
        choice: the agent's `models:` entry (config.ModelChoice): the model
            and effort it starts with, as defaults the user can still change.
        lock_installs: config `lock_installs`: no MCP server but
            `mcp_servers`, no hook but the managed ones, no plugin.
        mcp_servers: config `mcp_servers`. Claude Code's only way to be
            given a command server is managed-mcp.json, which is exclusive:
            listing servers makes them its only ones, lock or not.
    """
    servers = list(mcp_servers)
    if agent is CODEX:
        return _codex_files(instructions, bedrock, record, choice, lock_installs, servers)
    files = {}
    if instructions is not None:
        files[agent.instructions_file] = instructions
    # claude.ai's connectors (its AWS MCP, mail, chat, drives) run in Anthropic's cloud with the access the user
    # gave them on claude.ai, not the session's: none of the session's limits, CloudTrail attribution or
    # reports would cover them, so the account's login never brings them into a container. MCP servers the
    # session runs (config mcp_servers, the AWS MCP Server with mcp_only) are unaffected.
    settings: dict = {"disableClaudeAiConnectors": True}
    if bedrock:
        settings["env"] = bedrock_env(bedrock.profile, bedrock.region, bedrock.model)
    if record:
        settings["hooks"] = {
            "UserPromptSubmit": [{"hooks": [_claude_hook()]}],
            "PreToolUse": [{"matcher": "*", "hooks": [_claude_hook()]}],
        }
        # The same hooks for --settings (CLAUDE_SESSION_SETTINGS), which outranks the user and project
        # settings the agent can write: their disableAllHooks cannot turn these off. The connectors' switch
        # too: a claude.ai organization's settings replace the managed file whole, and it holds "in any
        # settings source".
        files[CLAUDE_SESSION_SETTINGS] = json.dumps({"disableAllHooks": False, "disableClaudeAiConnectors": True,
                                                     "hooks": settings["hooks"]}, indent=2) + "\n"
    if choice is not None and choice.model and not bedrock:  # on Bedrock, auth.model names the model
        settings["model"] = choice.model
    if choice is not None and choice.effort == "max":
        # Claude Code keeps `max` for one session unless its environment variable sets it: effortLevel refuses it.
        settings.setdefault("env", {})["CLAUDE_CODE_EFFORT_LEVEL"] = "max"
    elif choice is not None and choice.effort in CLAUDE_EFFORTS:
        settings["effortLevel"] = choice.effort  # a level it does not take (Codex's minimal) is left out
    allowed = mcp_servers_allowed(allowed_tools)
    if allowed is not None:
        settings["allowManagedMcpServersOnly"] = True
        settings["allowedMcpServers"] = [{"serverName": name} for name in allowed]
    if lock_installs:
        # Hooks only from this file (the journal's keep running), no plugin
        # marketplace at all (an empty list: the official one too), and none
        # of the plugins the claude.ai account would download.
        settings["allowManagedHooksOnly"] = True
        settings["strictKnownMarketplaces"] = []
        settings["syncClaudeAiPlugins"] = False
    if lock_installs or servers:
        files[CLAUDE_MANAGED_MCP] = mcp_servers_json(servers)
    if settings:
        files[agent.managed_settings_file] = json.dumps(settings, indent=2) + "\n"
    return files


# --- Claude Code ----------------------------------------------------------------

MCP_SERVER_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def mcp_servers_allowed(allowed_tools: Optional[list[str]]) -> Optional[list[str]]:
    """
    The MCP servers Claude Code may start under `allowed_tools`: those named
    exactly by a `mcp__<server>__...` entry. None (no limit) without a list,
    or when an entry could match any server's tools (`*`, `mcp__*`). A
    server name is only a label, so this keeps unlisted servers from starting;
    the host's check of each tool call is what enforces the list.
    """
    if allowed_tools is None:
        return None
    servers = []
    for pattern in allowed_tools:
        if fnmatch.fnmatchcase("mcp__cactus-probe__tool", pattern):
            return None
        if pattern.startswith("mcp__"):
            name = pattern[len("mcp__"):].split("__", 1)[0]
            if not MCP_SERVER_NAME.match(name):
                return None  # a glob in the server part: leave it to the host's check
            servers.append(name)
    return list(dict.fromkeys(servers))


def bedrock_env(profile: str, region: str, model: Optional[str] = None) -> dict[str, str]:
    """The environment that points Claude Code at Bedrock through the container profile `profile`."""
    env = {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_PROFILE": profile, "AWS_REGION": region}
    if model:
        env["ANTHROPIC_MODEL"] = model
    return env


def managed_settings(profile: str, region: str, model: Optional[str] = None) -> str:
    """
    Claude Code's managed settings for a Bedrock session without the journal
    hooks: the Bedrock switch, the Claude profile of the container's AWS
    config and the region, in `env`. Managed settings win over the user and
    project settings the agent could write, so the agent cannot point Claude
    Code at another profile.
    """
    return managed_files(CLAUDE_CODE, bedrock=BedrockAccess(profile, region, model),
                         record=False)[CLAUDE_CODE.managed_settings_file]


def _claude_hook() -> dict:
    return {"type": "command", "command": RECORD_COMMAND, "timeout": RECORD_HOOK_TIMEOUT}


# --- Codex ----------------------------------------------------------------------

CODEX_SYSTEM_CONFIG = "config.toml"


def _codex_files(instructions: Optional[str], bedrock: Optional[BedrockAccess], record: bool,
                 choice: Any = None, lock_installs: bool = False,
                 mcp_servers: Iterable[McpServer] = ()) -> dict[str, str]:
    """requirements.toml (enforced), config.toml (defaults) and the readable copy of the instructions."""
    servers = list(mcp_servers)
    requirements = [
        "# Written by cactus for this session; the administrator's layer, which the",
        "# user's and the project's config.toml cannot override.",
        # The container is the sandbox: Codex's own needs what the container lacks.
        'allowed_sandbox_modes = ["read-only", "danger-full-access"]',
        # auth.json in CODEX_HOME, where the host shares it (there is no keyring).
        'cli_auth_credentials_store = "file"',
        "check_for_update_on_startup = false",
    ]
    if instructions is not None:
        requirements.append(f"additional_developer_instructions = {toml_string(instructions)}")
    if bedrock:
        requirements += ['model_provider = "amazon-bedrock"']
    if lock_installs:
        # Hooks from user, project, session and plugin sources are skipped; these load.
        requirements.append("allow_managed_hooks_only = true")
    features = (["hooks = true"] if record else []) + (["plugins = false"] if lock_installs else [])
    if features:
        requirements += ["", "[features]", *features]
    if lock_installs:
        # An allowlist of the config's servers, by what they run (the command
        # with each argument, exactly: the command alone would let `npx` run
        # any package): Codex disables any other, and every one when the
        # table is empty.
        requirements += ["", "[mcp_servers]"]
        for server in servers:
            if server.url:
                identity = f"url = {toml_string(server.url)}"
            else:
                args = ", ".join(f'{{ match = "exact", value = {toml_string(a)} }}' for a in server.args)
                identity = f"command = {{ executable = {toml_string(server.command or '')}, args = [{args}] }}"
            requirements += [f"[mcp_servers.{server.name}]", f"identity = {{ {identity} }}"]
    if record:
        for event, matcher in (("UserPromptSubmit", None), ("PreToolUse", "*")):
            requirements += ["", f"[[hooks.{event}]]"]
            if matcher:
                requirements.append(f"matcher = {toml_string(matcher)}")
            requirements += [f"[[hooks.{event}.hooks]]", 'type = "command"',
                             f"command = {toml_string(RECORD_COMMAND)}", f"timeout = {RECORD_HOOK_TIMEOUT}"]
    if bedrock:
        requirements += ["", "[model_providers.amazon-bedrock]", "[model_providers.amazon-bedrock.aws]",
                         f"profile = {toml_string(bedrock.profile)}", f"region = {toml_string(bedrock.region)}"]

    config = ['sandbox_mode = "danger-full-access"']
    if bedrock and bedrock.model:
        config.append(f"model = {toml_string(bedrock.model)}")
    elif choice is not None and choice.model:
        config.append(f"model = {toml_string(choice.model)}")
    if choice is not None and choice.effort in CODEX_EFFORTS:
        config.append(f"model_reasoning_effort = {toml_string(choice.effort)}")
    for server in servers:  # the system layer: the user's config.toml adds its own, unless locked
        config += ["", f"[mcp_servers.{server.name}]"]
        if server.url:
            config.append(f"url = {toml_string(server.url)}")
        else:
            config += [f"command = {toml_string(server.command or '')}",
                       f"args = [{', '.join(toml_string(a) for a in server.args)}]"]
            if server.env:
                config.append("env = { " + ", ".join(f"{toml_string(k)} = {toml_string(v)}" for k, v in server.env) + " }")

    files = {CODEX.managed_settings_file: "\n".join(requirements) + "\n",
             CODEX_SYSTEM_CONFIG: "\n".join(config) + "\n"}
    if instructions is not None:
        files[CODEX.instructions_file] = instructions
    return files


_TOML_ESCAPES = {'"': '\\"', "\\": "\\\\", "\n": "\\n", "\t": "\\t", "\r": "\\r", "\b": "\\b", "\f": "\\f"}


def toml_string(value: str) -> str:
    """
    A TOML basic string, on one line. Not JSON's quoting: JSON writes a
    character beyond the BMP as a surrogate pair, which TOML refuses.
    """
    out = []
    for ch in value:
        code = ord(ch)
        if ch in _TOML_ESCAPES:
            out.append(_TOML_ESCAPES[ch])
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\u{code:04x}")
        elif 0xD800 <= code <= 0xDFFF:  # a lone surrogate is not text
            out.append("\\ufffd")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


# --- The editor's own AI (Kiro, Cursor) -------------------------------------------

KIRO_STEERING = "/home/vscode/.kiro/steering/cactus.md"
KIRO_HOOKS = "/home/vscode/.kiro/hooks/cactus.json"
CURSOR_HOOKS = "/etc/cursor/hooks.json"
CURSOR_SESSION_CONTEXT = "/etc/cursor/cactus-session-start.json"
# lock_installs: Kiro's user MCP file (a workspace's .kiro/settings/mcp.json still
# adds its servers), and the answer Cursor's beforeMCPExecution hook gives.
KIRO_MCP = "/home/vscode/.kiro/settings/mcp.json"
CURSOR_MCP_REFUSAL = "/etc/cursor/cactus-mcp-refusal.json"
LOCKED_MCP_MESSAGE = "MCP servers are locked in this session (lock_installs): only cactus adds them."


def editor_ai_files(editor: str, instructions: Optional[str] = None, record: bool = True,
                    lock_installs: bool = False,
                    mcp_servers: Iterable[McpServer] = ()) -> dict[str, tuple[str, str]]:
    """
    What the editor's own AI reads of the session, as {path in the container:
    (name in the session's context directory, content)}; mounted read-only.
    Nothing for an editor with no AI of its own (VS Code).

    Kiro: the instructions as global steering, always included, and its v2
    hooks, which hand the hook the prompt or the tool call as Claude Code
    does. Cursor: the administrator's hooks file; the instructions go in as
    the additional context of its sessionStart hook, since Cursor reads
    user rules from the host's home, not the container's.

    With lock_installs, Kiro's user MCP file is the config's `mcp_servers`,
    read-only; Cursor's beforeMCPExecution hook refuses every MCP call
    (failing closed), since its MCP files are not the container's to set.
    """
    record_command = f"{RECORD_COMMAND} {editor}"
    if editor == "kiro":
        files = {}
        if instructions is not None:
            files[KIRO_STEERING] = ("kiro-steering.md", "---\ninclusion: always\n---\n\n" + instructions)
        if record:
            hooks = [{"name": f"cactus: record the {what} on the host", "trigger": trigger,
                      "action": {"type": "command", "command": record_command}, "timeout": RECORD_HOOK_TIMEOUT}
                     for what, trigger in (("prompt", "UserPromptSubmit"), ("tool call", "PreToolUse"))]
            files[KIRO_HOOKS] = ("kiro-hooks.json", json.dumps({"version": "v1", "hooks": hooks}, indent=2) + "\n")
        if lock_installs:
            files[KIRO_MCP] = ("kiro-mcp.json", mcp_servers_json(mcp_servers))
        return files
    if editor == "cursor":
        files, hooks = {}, {}
        if record:
            hooks = {step: [{"type": "command", "command": record_command, "timeout": RECORD_HOOK_TIMEOUT}]
                     for step in ("beforeSubmitPrompt", "preToolUse")}
        if instructions is not None:
            files[CURSOR_SESSION_CONTEXT] = ("cursor-session-start.json",
                                             json.dumps({"additional_context": instructions}) + "\n")
            hooks["sessionStart"] = [{"type": "command", "command": f"cat {CURSOR_SESSION_CONTEXT}"}]
        if lock_installs:
            files[CURSOR_MCP_REFUSAL] = ("cursor-mcp-refusal.json", json.dumps(
                {"permission": "deny", "user_message": LOCKED_MCP_MESSAGE, "agent_message": LOCKED_MCP_MESSAGE}) + "\n")
            hooks["beforeMCPExecution"] = [{"type": "command", "command": f"cat {CURSOR_MCP_REFUSAL}", "failClosed": True}]
        if hooks:
            files[CURSOR_HOOKS] = ("cursor-hooks.json", json.dumps({"version": 1, "hooks": hooks}, indent=2) + "\n")
        return files
    return {}
