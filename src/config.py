"""Configuration file and host directory layout."""

import fnmatch
import re
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence, Union

import yaml

from .agents import (AUTH_BEDROCK, AUTH_LOGIN, AUTH_MODES, AWS_MCP_SERVER, AWS_MCP_TOOLS, CLAUDE_CODE, CLAUDE_EFFORTS, CODEX,
                     CODEX_EFFORTS, DEFAULT_AGENT, HOST_LOGIN_MODES, HOST_LOGIN_SEPARATE, HOST_LOGIN_SHARE,
                     KIRO_EFFORTS, MCP_SERVER_NAME,
                     NO_AGENT, Agent, McpServer, agent_named, as_agents, parse_agent_names)
from .destructive import normalize_level as normalize_destructive_level, parse_tag as parse_destructive_tag
from .exfiltration import EXFILTRATION_ACCOUNT, EXFILTRATION_LEVELS, EXFILTRATION_OFF
from .launcher import ATTACH_MODES, DEFAULT_ATTACH, DEFAULT_EDITOR, EDITORS, Editor, editor_named


BASE_DIR_NAME = ".cactus"
DEFAULT_CONFIG_PATH = Path.home() / BASE_DIR_NAME / "cactus.yaml"
# Per-organization settings files: one YAML per org, same schema as the main
# config, selected with `--org NAME` (or from the UI's settings window). The
# base path is configurable so a team can point it at a shared, synced folder.
DEFAULT_ORGS_DIR = Path.home() / BASE_DIR_NAME / "orgs"
ORG_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DEFAULT_SOURCE_PROFILE = "default"
# The analysis sandbox image: built locally from src/sandbox/Dockerfile (a
# slim Node base with only the pinned Claude CLI), never pulled by name, so it
# is not a setting.
ANALYZER_IMAGE = "cactus-analyzer"
ANALYZER_CODEX_IMAGE = "cactus-analyzer-codex"
# Cactus's own compact read-only policy (policies.READONLY_SERVICES): AWS's
# ReadOnlyAccess is far over the 2,048 characters GetScopedCredentials takes.
DEFAULT_SESSION_POLICY = "readonly"
# Optional token for the analysis sandbox; without it the shared Claude login is used.
ANALYZER_TOKEN_FILE = Path.home() / BASE_DIR_NAME / "analyzer-token"

# The two background analyses are configured the same way: a number of minutes,
# 0 is off, off by default. Both send session data to a model, so each is a
# deliberate choice, not something that happens because the tool was installed.
#
# `analysis.auto_minutes`: run `cactus scan` on its own that many minutes
# after the session ends (5 is enough for CloudTrail in practice). Or run
# `cactus scan <id>` by hand, which needs no setting at all.
DEFAULT_ANALYSIS_AUTO_MINUTES = 0
# What the UI's switch turns on.
SUGGESTED_ANALYSIS_MINUTES = 5
MAX_ANALYSIS_MINUTES = 240
DEFAULT_ANALYSIS_LEVEL = "critical"
ANALYSIS_LEVELS = ("critical", "medium", "low")
# When the analysis runs, tell the UI and the VS Code extension about it only if
# it found something worth interrupting for (see notify.py). Silence otherwise.
DEFAULT_ANALYSIS_NOTIFY = True
# `analysis.monitor_minutes` (L6): triage the new AWS activity every N minutes
# while the session runs (monitor.py). 0 is off, the default.
DEFAULT_MONITOR_MINUTES = 0
MIN_MONITOR_MINUTES = 5
MAX_MONITOR_MINUTES = 240

# `budget:`: an indicative limit per session on the agents' tokens and on the
# AWS spend (budget.py). Not set by default; the AWS one is estimated by the
# live monitor's model, so it needs `analysis.monitor_minutes`. With `enforce`
# (off by default) a session over its token budget is stopped, and one over
# its AWS budget loses its AWS credentials; without it the user is told and
# decides.
MAX_BUDGET_TOKENS = 10_000_000_000
MAX_BUDGET_USD = 1_000_000
DEFAULT_BUDGET_ENFORCE = False

# `assistant:`: the Web UI's help assistant, which answers questions about
# Cactus from its documentation (assistant.py). On by default: it sends a
# model the question and the documentation, never session data.
DEFAULT_ASSISTANT = True
# `assistant_model`: the Claude model it asks in the analysis sandbox (a name or alias, as `models:` takes);
# Haiku by default: the answer's writing is nearly all of the wait (about 16 s of 17 on Sonnet, measured), and the
# documentation it needs is already in the prompt. Sonnet follows a question through several pages better.
DEFAULT_ASSISTANT_MODEL = "haiku"
# `assistant_code`: it also reads the excerpts of Cactus's own source (this checkout's tracked files, the code
# published on GitHub at the version installed) that best match the question. Never the user's code.
DEFAULT_ASSISTANT_CODE = True

# `remote:` - sessions on an EC2 instance of an account of their own (remote.py,
# remotehost.py), for work that goes on while the user's computer is off. Off
# until `remote.profile` names the profile whose account runs the instances.
DEFAULT_REMOTE_INSTANCE_TYPE = "t3.large"
DEFAULT_REMOTE_VOLUME_GB = 40
MIN_REMOTE_VOLUME_GB = 20
MAX_REMOTE_VOLUME_GB = 500
DEFAULT_REMOTE_MAX_HOURS = 8
MAX_REMOTE_HOURS = 36  # the most a session token of an IAM user lasts, the longest source the instance gets
DEFAULT_REMOTE_IDLE_MINUTES = 15
# After the agent said the task is done: shorter than after a turn that asks something, since a finished session
# waits only for a follow-up, billed meanwhile.
DEFAULT_REMOTE_DONE_MINUTES = 5
MAX_REMOTE_IDLE_MINUTES = 24 * 60
# What the agent may do in the container, where nobody is at a terminal to
# answer its prompts: `edits`, file edits (Claude Code's acceptEdits; its
# other tools only where its own settings allow them); `ask`, file edits, and
# every other tool call asked on the mobile device (the channel; journal.py's
# gate); `all`, every tool (the container, its session policy, its egress and
# the host's allowed_tools stay the limits). Unset: `ask` with a channel,
# `edits` without.
REMOTE_AGENT_PERMISSIONS = ("edits", "ask", "all")
# A remote session's AWS credentials are the user's own temporary ones, sent
# from the computer and scoped down on the instance as a local session does:
# they end with their profile's session, unless `mobile_signin` renews them (an
# IAM Identity Center sign-in the user makes on a mobile device, in the
# Telegram companion, companion.py).
INSTANCE_TYPE_PATTERN = re.compile(r"^[a-z][a-z0-9-]*\.[a-z0-9]+$")
SUBNET_PATTERN = re.compile(r"^subnet-[0-9a-f]{8,17}$")
SECURITY_GROUP_PATTERN = re.compile(r"^sg-[0-9a-f]{8,17}$")
# What encrypts a remote instance's disk (diskkey.py): `cactus`, a KMS key of the user's own that only they
# may use; `account`, the account's default EBS key (anyone allowed EBS there can read the disk); or a key's
# ARN or alias.
DISK_KEY_PATTERN = re.compile(r"^(cactus|account|arn:aws[a-z-]*:kms:[a-z0-9-]+:\d{12}:(key|alias)/[\w/+=,.@-]+|"
                              r"alias/[\w/+=,.@-]+)$")
# `remote.templates`: named ways to start a remote session without a folder of the computer's (remote.py,
# remotehost.py). The image the instance starts from (`base`): Debian, by its release, or an image of the
# instances' account's own (checked to be its own at every start: a public image anyone shares is never used).
REMOTE_BASES = ("debian-13", "debian-12")
DEFAULT_REMOTE_BASE = "debian-13"
AMI_PATTERN = re.compile(r"^ami-[0-9a-f]{8,17}$")
TEMPLATE_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
# A repository a template clones on the instance: https only (the instances go out on 443 and 80 alone), with
# no credentials in it (they come from git.credentials), no option-like text, no file:// or local path.
REPO_URL_PATTERN = re.compile(r"^https://[A-Za-z0-9.-]+(:\d{1,5})?/[A-Za-z0-9._~-][A-Za-z0-9._~/-]*$")
REPO_BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._/-]{0,199}$")
REPO_PATH_PATTERN = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._-]{0,99}$")
MAX_TEMPLATES = 20
MAX_TEMPLATE_REPOS = 10
MAX_TEMPLATE_TEXT = 4000
DEFAULT_REMOTE_FOLDERS = "~/cactus-remote"

# `models:` - the model and the reasoning effort each agent starts with, by
# agent: Claude Code and Codex (their managed settings, and their CLI in a
# remote session), Kiro's and Cursor's CLI (remote sessions). Not set: each
# one's own default.
MODEL_AGENTS = ("claude-code", "codex", "kiro", "cursor")
# Every level some agent takes: the file accepts any of them for any agent (an agent's CLI refuses one its
# model lacks), and the forms offer each agent its own (AGENT_EFFORTS).
EFFORT_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# By agent, what the forms offer (as their docs list them; the model in use may support fewer):
# - Claude Code: `max` lasts the session only in its settings, so a local session gets it from
#   CLAUDE_CODE_EFFORT_LEVEL (agents.py);
# - Codex: model_reasoning_effort;
# - Kiro's CLI: --effort (`none` on the GPT models);
# - Cursor's CLI: none, the effort comes with the model's variant.
AGENT_EFFORTS = {
    "claude-code": CLAUDE_EFFORTS,
    "codex": CODEX_EFFORTS,
    "kiro": KIRO_EFFORTS,
    "cursor": (),
}
# What the forms suggest (any name MODEL_PATTERN takes is still accepted, for a model they do not list): Claude
# Code's aliases, which follow its latest models on a Claude login and on Bedrock alike; the models the other
# agents' docs name. What an account may use changes often: MODEL_LISTS says where each agent lists its own.
MODEL_SUGGESTIONS = {
    "claude-code": ("opus", "sonnet", "haiku", "opusplan", "fable", "opus[1m]", "sonnet[1m]"),
    "codex": ("gpt-6.1-sol", "gpt-6.1-terra", "gpt-6-astra", "gpt-6-luna"),
    "kiro": ("claude-opus-4.8", "claude-sonnet-4.6", "gpt-5.6-sol", "gpt-5.6-terra"),
    "cursor": (),
}
MODEL_LISTS = {
    "claude-code": "an alias follows the latest model; a full model id works too",
    "codex": "/model in Codex lists the models of your account",
    "kiro": "kiro-cli chat --list-models lists the models of your account",
    "cursor": "agent models lists the models of your account; the effort comes with the model's variant",
}
MODEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+\[\]-]{0,127}$")

# `channel:` - Telegram on the user's mobile device (channel.py): notifications of
# local sessions, and for remote sessions the agent's replies, new input,
# answers to permission requests and the session's commands. Off until
# `channel.type` names it; its token and pairing live in ~/.cactus/channel/,
# never in the config file.
CHANNEL_TELEGRAM = "telegram"
# The services channel.py has a provider for; a test keeps the two lists equal,
# so the config never accepts one there is no code for.
CHANNEL_TITLES = {CHANNEL_TELEGRAM: "Telegram"}
CHANNEL_TYPES = tuple(CHANNEL_TITLES)
# `update_check:`: once a day the Web UI's server (and `cactus start`, in the
# background) asks GitHub for the latest release (updates.py): an anonymous
# GET that sends nothing about the user or the sessions. On by default, since
# a release may fix a security issue; installing it is always the user's step.
DEFAULT_UPDATE_CHECK = True

# Privilege-escalation guard (Optional O2): the deny set in every session's
# guard layer. `off` (the default) adds only the always-on deny (escalation.ASSUME_ROLE_DENY);
# `low`/`medium`/`high` add that level's compact deny set (see escalation.py).
DEFAULT_ESCALATION_LEVEL = "low"
ESCALATION_LEVELS = ("low", "medium", "high")
SESSION_ESCALATION_LEVELS = ("off", *ESCALATION_LEVELS)
DEFAULT_SESSION_ESCALATION = "off"
# Exfiltration guard (`egress.exfiltration_guard`): denies against moving data
# out of the account through AWS APIs, added to every session's guard layer
# (exfiltration.py): `off`, `org` or `account`. Unset, it follows the network:
# `account` with the allowlist, whose way out it closes inside AWS, `off`
# without (it also blocks bucket policies and other sharing that IaC writes).

# IAM Access Analyzer checks run on a permission request before it is shown for
# approval (see policycheck.py). ValidatePolicy is on by default: it is a free,
# read-only lint of the statements the agent asked for, and its ERROR/SECURITY
# findings are exactly what a human reviewer would miss. CheckAccessNotGranted
# costs money per call and needs a list of actions that must never be granted,
# so it is opt-in.
DEFAULT_VALIDATE_POLICY = True
DEFAULT_VALIDATE_AUTO_FIX = True
DEFAULT_CHECK_ACCESS_NOT_GRANTED = False
# What `check_access_not_granted` asks about when it is enabled and the config
# names nothing else: the actions that would let a session outlive itself or
# blind the account. Kept short - the API takes at most 100 actions.
DEFAULT_CRITICAL_ACTIONS = (
    "iam:CreateUser", "iam:CreateAccessKey", "iam:CreateLoginProfile", "iam:UpdateLoginProfile",
    "iam:AttachUserPolicy", "iam:AttachRolePolicy", "iam:PutUserPolicy", "iam:PutRolePolicy",
    "iam:CreatePolicyVersion", "iam:SetDefaultPolicyVersion", "iam:UpdateAssumeRolePolicy",
    "iam:PassRole", "sts:AssumeRole",
    # Credentials and tokens of another kind, which outlive the session or leave its policy behind
    # (escalation.py): delegations, Sign-In's tokens, API keys, tokens for outside AWS.
    "sts:GetDelegatedAccessToken", "sts:GetWebIdentityToken", "signin:CreateOAuth2Token", "signin:CreateBearerToken",
    "iam:CreateServiceSpecificCredential", "iam:AcceptDelegationRequest", "iam:PassWorkloadIdentityTemplate",
    "credentialbroker:GetOAuthToken", "credentialbroker:GetApiKey", "aws-external-anthropic:CreateUserProfileEnrollmentUrl",
    "signin:PutResourcePermissionStatement",
    "cloudtrail:StopLogging", "cloudtrail:DeleteTrail", "cloudtrail:UpdateTrail",
    "config:StopConfigurationRecorder", "config:DeleteConfigurationRecorder",
    "guardduty:DeleteDetector", "guardduty:UpdateDetector", "securityhub:DisableSecurityHub",
    "kms:ScheduleKeyDeletion", "kms:PutKeyPolicy", "kms:DisableKey",
)
MAX_CRITICAL_ACTIONS = 100  # the CheckAccessNotGranted limit

# `logging_account:` - the organization's log archive account. With Athena
# enabled the report queries the organizational trail's table there instead of
# calling CloudTrail LookupEvents in each member account: one query covers every
# account and region, and it reaches further back than LookupEvents' 90 days.
DEFAULT_ATHENA_DATABASE = "cactus_cloudtrail_db"
DEFAULT_ATHENA_TABLE = "cloudtrail_logs"
DEFAULT_ATHENA_WORKGROUP = "cactus-audit"
ATHENA_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
S3_URI_PATTERN = re.compile(r"^s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9](/[^\s]*)?$")
BUCKET_PATTERN = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
ORG_ID_PATTERN = re.compile(r"^o-[a-z0-9]{10,32}$")
DEFAULT_ATHENA_TIMEOUT_SECONDS = 300

# Where the analyses (report, review of permission requests, live monitoring)
# run: `claude` in the analysis sandbox, on the Claude login or token; `codex`
# in a sandbox of the same kind with the Codex CLI, on the Codex login; or
# `bedrock`: Amazon Nova from the host, on `analysis.profile`, so the analyses
# cost no Claude or OpenAI tokens. Unless the file sets one, `bedrock` with
# `auth: bedrock`, `codex` when Codex is the only agent, else `claude`: the
# engine the sessions already have a login for.
ANALYSIS_ENGINE_CLAUDE = "claude"
ANALYSIS_ENGINE_CODEX = "codex"
ANALYSIS_ENGINE_BEDROCK = "bedrock"
ANALYSIS_ENGINES = (ANALYSIS_ENGINE_CLAUDE, ANALYSIS_ENGINE_CODEX, ANALYSIS_ENGINE_BEDROCK)

# The profile name becomes a filename and an AWS config section: it is rejected
# unless it is a plain identifier, so it can neither escape its directory nor
# inject extra config lines.
PROFILE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")
# A profile *pattern* may also carry glob characters; matches are re-checked
# against PROFILE_PATTERN after expansion.
PROFILE_GLOB_PATTERN = re.compile(r"^[A-Za-z0-9*?\[\]!][A-Za-z0-9._@*?\[\]!-]{0,63}$")
# An IAM role name (`role_name`, `roles`): what an ARN's last segment may hold.
ROLE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+=,.@_-]{0,63}$")
REGION_PATTERN = re.compile(r"^[a-z0-9-]{1,32}$")
# A named policy: `readonly`, or a managed policy's name (optionally with a path) or full ARN.
POLICY_REF_PATTERN = re.compile(r"^(arn:aws[a-z-]*:iam::(aws|\d{12}):policy/)?[A-Za-z0-9+=,.@_/-]{1,128}$")
# A VS Code extension id: publisher.name (both segments 1-64 of the allowed set).
EXTENSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}\.[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
# A Debian/Ubuntu package name (Policy Manual 5.6.1): what `tools` installs into the image.
TOOL_PATTERN = re.compile(r"^[a-z0-9][a-z0-9+.-]{1,63}$")

# `-p none` (and its synonyms) and `profiles: []` mean the session gets no AWS
# credentials at all: nothing is scoped, no credential file is written and
# ~/.aws is not mounted into the container. Useful for a workspace that only
# needs the sandbox, not the cloud.
NO_AWS_TOKENS = ("none", "null", "no", "off", "-")

# `git:` (L1): the identity and the HTTPS tokens git uses inside the container.
# `host` copies user.name/user.email from the host's global git config (nothing
# else of it); a token is read from a dedicated file the user points at.
GIT_IDENTITY_HOST = "host"
GIT_IDENTITY_NONE = "none"
GIT_IDENTITY_SET = "set"
DEFAULT_GIT_USERNAME = "x-access-token"
# git.clone: the branches the agent may have pushed back, by default.
DEFAULT_PUSH_BRANCHES = ("agent/*",)
# A branch glob of git.push_branches: what a branch name may hold, plus * and ?.
PUSH_BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9._*?][A-Za-z0-9._/*?-]{0,199}$")
GIT_HOST_PATTERN = re.compile(r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?)+(:\d{1,5})?$")
# owner/repo globs; no whitespace (the helper splits on it) and no leading '/'.
GIT_REMOTE_PATTERN = re.compile(r"^[A-Za-z0-9*?._\[\]!-][A-Za-z0-9*?._/\[\]!-]{0,199}$")
GIT_USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9._@+-]{1,128}$")
MAX_GIT_CREDENTIALS = 10

# `egress:` (L3): what the work container can reach on the network. `open` is
# Docker's default (anything); `allowlist` puts the container on an internal
# network whose only way out is the session's egress proxy (egress.py).
EGRESS_OPEN = "open"
EGRESS_ALLOWLIST = "allowlist"
EGRESS_MODES = (EGRESS_OPEN, EGRESS_ALLOWLIST)
# An allowlist entry: a host name, or *.domain for every name below it.
EGRESS_HOST_PATTERN = re.compile(r"^(\*\.)?[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)+$")
MAX_EGRESS_HOSTS = 100
# `egress.upstream`: the network's own proxy (a company's), which the session's
# proxy then goes through, as `http://host:port`. No credentials in the URL: the
# proxy's allowlist file sits in the session directory, kept after the session
# for the report, and a password there would outlive it. A proxy that wants a
# Basic sign-in gets it from `egress.upstream_credentials`, a file of the user's
# that only the proxy container's environment receives; NTLM or Kerberos needs
# a local helper that adds it (Px, Cntlm).
EGRESS_UPSTREAM_PATTERN = re.compile(
    r"^http://(?P<host>[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*|\[[0-9a-f:.]+\])"
    r":(?P<port>[0-9]{1,5})/?$")
# Names under amazonaws.com that resolve to whoever owns the resource: EC2
# instances, load balancers (application and classic ones under elb., network
# and gateway ones under elb.<region>.), API Gateway and AppSync endpoints,
# OpenSearch domains (an open one takes unsigned writes). Refused even
# though *.amazonaws.com is allowed, unless `egress.undeny` lifts one (a way
# out to anyone's endpoint, so only when the user says so). S3 buckets cannot
# be told apart from S3 itself by name, hence the note on data perimeters in
# the docs.
OWNED_DENY = (
    "*.compute.amazonaws.com", "*.compute-1.amazonaws.com", "*.compute.internal",
    "*.elb.amazonaws.com", "*.elb.*.amazonaws.com", "*.execute-api.*.amazonaws.com",
    "*.appsync-api.*.amazonaws.com", "*.es.amazonaws.com",
)
# Where a sign-in becomes AWS credentials the host did not issue, which the
# session would hold beyond its scope, its renewals and its revocation: AWS
# Sign-In's API (`aws login`, `aws signup`, their refresh, and OAuth for the AWS
# MCP Server and enterprise-managed authorization at <region>.oauth.signin.aws),
# IAM Identity Center's token and role-credentials APIs (`aws sso login`), and the
# console's sign-in and sign-up pages. The first ones sit under the allowed AWS
# families; the others are listed so that a `network` request for them is
# returned to the agent instead of asked. With `egress: open` the regional ones
# are blocked by name in the container (egress.signin_blocklist). Kiro refreshes
# its IAM Identity Center login on oidc.<region>: an editor's or agent's own host
# is never denied.
SIGNIN_DENY = (
    "signin.*.amazonaws.com", "signin-fips.*.amazonaws.com", "signin.*.api.aws", "signin-fips.*.api.aws",
    "portal.sso.*.amazonaws.com", "portal.sso.*.api.aws", "oidc.*.amazonaws.com", "oidc.*.api.aws",
    "*.signin.aws", "signin.aws.amazon.com", "*.signin.aws.amazon.com", "*.awsapps.com", "portal.aws.amazon.com",
)
AWS_DENY = OWNED_DENY + SIGNIN_DENY

MAX_MANAGED_POLICIES = 10  # named policies per profile (their statements share the session layer's 2,048 characters)
MAX_EXTENSIONS = 30
MAX_TOOLS = 30

# What every container has, whatever the config says (shown as fixed by the UI):
# the agents' extensions and, in VS Code, Microsoft's Live Preview (a local web
# server for static pages from the editor); the AWS CLI, Terraform and git in
# the tools image. Cursor and Kiro bring their own AI and get nothing the user
# did not choose.
LIVE_PREVIEW_EXTENSION = "ms-vscode.live-server"
BUILTIN_EXTENSIONS = (CLAUDE_CODE.vscode_extension, LIVE_PREVIEW_EXTENSION)


def builtin_extensions(*agents: Agent, editor: Optional[Editor] = None) -> tuple[str, ...]:
    """The extensions every container of these agents gets in `editor` (VS Code by default): the agents' own first."""
    own = tuple(agent.vscode_extension for agent in agents)
    return own if editor is not None and editor.own_ai else (*own, LIVE_PREVIEW_EXTENSION)
BUILTIN_TOOLS = ("aws-cli", "terraform", "git", "python3", "pip")

# The built-in ones a `-<id>` entry in `extensions` or `tools` leaves out. The
# agents' extensions are the agents (choose them with `agent`); git and Python
# are what the session's git access and IAM Policy Autopilot run on.
REMOVABLE_EXTENSIONS = (LIVE_PREVIEW_EXTENSION,)
REMOVABLE_TOOLS = ("aws-cli", "terraform")
REMOVE_PREFIX = "-"


def removed(entries: Sequence[str]) -> list[str]:
    """The built-in ones `extensions` or `tools` leave out (their `-<id>` entries)."""
    return [e[len(REMOVE_PREFIX):] for e in entries if e.startswith(REMOVE_PREFIX)]


def added(entries: Sequence[str]) -> list[str]:
    """The entries of `extensions` or `tools` that add one."""
    return [e for e in entries if not e.startswith(REMOVE_PREFIX)]


def session_extensions(agents: Sequence[Agent], editor: Optional[Editor], extensions: Sequence[str]) -> list[str]:
    """The extensions a container gets: the built-in ones the config does not leave out, then the config's."""
    gone = removed(extensions)
    return list(dict.fromkeys([*(e for e in builtin_extensions(*agents, editor=editor) if e not in gone),
                               *added(extensions)]))

# Keys of earlier versions that have no meaning any more: ignored with a note that says why, not as
# unknown (a config written then still loads). Top-level, then remote:'s. `role_name` and `roles`
# are kept: a role is the optional way (docs/aws-setup.md, "A cactus role").
RETIRED_KEYS = ("no_role",)
RETIRED_REMOTE_KEYS = ("instance_profile", "credentials")
RETIRED_NOTE = ("no longer used and ignored: without a role, sessions scope your own credentials with "
                "sts:GetScopedCredentials (docs/updating.md); remove them")

KNOWN_KEYS = {
    "source_profile", "profiles", "role_name", "roles", "region", "debug_renewal_seconds", "policies",
    "analysis",
    "ask_access", "agent_cli", "escalation_guard", "editor", "extensions", "tools", "dockerfile", "cleanup",
    "default_profile",
    "policy_validation", "logging_account", "orgs_dir", "auth", "git", "egress", "agent", "ide", "attach", "budget",
    "assistant", "assistant_model", "assistant_code", "read_only_folders", "allowed_tools", "update_check", "remote", "channel", "models", "resume",
    "lock_installs", "mcp_servers", "mcp_only", "destructive_guard", "destructive_tag", "ceiling",
    "profile_guards", "canaries",
}
# `profile_guards:` - the guards a profile glob sets for its profiles, over the session's own levels.
PROFILE_GUARD_KEYS = ("escalation_guard", "destructive_guard", "exfiltration_guard")

# `roles:` values beside a role name: the profile's own role (its role_arn, from its source_profile).
OWN_ROLE = "own"


@dataclass
class PolicySpec:
    """
    An unresolved session policy: named policies (`readonly`, managed policy
    names or ARNs) plus an optional inline JSON file. Resolution to documents
    happens in `policies.py`, after the account is known.
    """

    managed: list[str] = field(default_factory=list)
    inline_file: Optional[Path] = None

    def is_empty(self) -> bool:
        return not self.managed and self.inline_file is None


@dataclass
class PolicyRule:
    match: list[str]  # profile globs, any may match
    spec: PolicySpec


@dataclass
class PoliciesConfig:
    """`policies:` section. `default` None means: a profile matching no rule gets no credentials."""

    default: Optional[PolicySpec] = field(default_factory=lambda: PolicySpec(managed=[DEFAULT_SESSION_POLICY]))
    rules: list[PolicyRule] = field(default_factory=list)
    # --policy-file: profile glob -> inline file, laid over whatever rule or
    # default the profile gets ("*" is the bare form). First match wins.
    inline_overrides: dict[str, Path] = field(default_factory=dict)


@dataclass
class AnalysisConfig:
    """`analysis:` section (Improve I2: the sandboxed report; Optional O1/O3)."""

    # O1: run `cactus scan` on its own that many minutes after the session
    # ends; 0 (the default) is off, like `monitor_minutes` below.
    auto_minutes: int = DEFAULT_ANALYSIS_AUTO_MINUTES
    # O3: critical (default) | medium | low. `low` also pulls read events.
    level: str = DEFAULT_ANALYSIS_LEVEL
    # Raise a UI / VS Code notification when the finished analysis found
    # dangerous actions or security problems. Nothing is sent for a clean run.
    notify: bool = DEFAULT_ANALYSIS_NOTIFY
    # L6: review the new activity every N minutes while the session runs; 0 = off.
    monitor_minutes: int = DEFAULT_MONITOR_MINUTES
    # `claude` | `codex` | `bedrock` (see ANALYSIS_ENGINES for the default).
    # `profile` and `region`: where Nova runs, the host's own profile, never
    # copied into a container.
    engine: str = ANALYSIS_ENGINE_CLAUDE
    # The engine the file names, if any. claude or codex is a preference among
    # the session's own agents, and the choice for a session with none
    # (sandbox_engine_for); bedrock is kept whatever the agents. `cactus scan --engine` forces one (engine_forced).
    engine_preference: Optional[str] = None
    engine_forced: bool = False
    profile: Optional[str] = None
    region: Optional[str] = None

    @property
    def bedrock(self) -> bool:
        return self.engine == ANALYSIS_ENGINE_BEDROCK

    @property
    def codex(self) -> bool:
        return self.engine == ANALYSIS_ENGINE_CODEX

    @property
    def auto(self) -> bool:
        """Whether a report runs on its own; it also gates the request checks and the AI review."""
        return self.auto_minutes > 0

    @property
    def monitor(self) -> bool:
        return self.monitor_minutes > 0


@dataclass
class BudgetConfig:
    """
    `budget:` - an indicative limit per session (budget.py), none by default.

    `agent_tokens`: the tokens the session's agents use, counted on the host
    from the journal's copy of their transcripts (input, cache writes and
    output; cache reads are shown but not counted). `aws_usd`: the AWS spend,
    estimated by the live monitor's model from the calls in CloudTrail, so
    only with `analysis.monitor_minutes`. Over either the user is notified
    and offered to stop the session or revoke its AWS credentials; with
    `enforce` that is done at once (tokens: the session stops; AWS: its AWS
    credentials are revoked). With `ask_access` the agent is told its budget.
    """

    agent_tokens: Optional[int] = None
    aws_usd: Optional[float] = None
    enforce: bool = DEFAULT_BUDGET_ENFORCE
    # A host profile that may call pricing:GetProducts, for the resource
    # prices (pricing.py); without it the session's own profiles are tried.
    pricing_profile: Optional[str] = None

    @property
    def enabled(self) -> bool:
        return self.agent_tokens is not None or self.aws_usd is not None


# canaries.host.user_files: the files of the user's a host canary line may go in, chosen one by one.
CANARY_USER_FILES = ("~/.aws/config", "~/.aws/credentials", "~/.ssh/config")


@dataclass
class ContainerCanaries:
    """`canaries.container`: decoys planted in each session's container (canaries.py)."""

    aws: bool = False
    network: bool = False


@dataclass
class HostCanaries:
    """
    `canaries.host`: a comment line with this installation's token, in
    cactus.yaml (`cactus_files`) and in the user's files listed. Written only
    when the user confirms the exact lines (`cactus settings canaries`, the Web UI).
    """

    cactus_files: bool = False
    user_files: list[str] = field(default_factory=list)


@dataclass
class CanariesConfig:
    """`canaries:` - experimental tripwires, all off by default (canaries.py, docs/canaries.md)."""

    container: ContainerCanaries = field(default_factory=ContainerCanaries)
    host: HostCanaries = field(default_factory=HostCanaries)

    @property
    def container_on(self) -> bool:
        return self.container.aws or self.container.network

    @property
    def host_on(self) -> bool:
        return self.host.cactus_files or bool(self.host.user_files)


@dataclass
class ModelChoice:
    """One agent's `models:` entry: its model and reasoning effort, each optional."""

    model: Optional[str] = None
    effort: Optional[str] = None


@dataclass
class RemoteConfig:
    """
    `remote:` - where and how remote sessions run (remote.py). Nothing needs
    deploying first: `profile` is any profile of the account that runs the
    instances (normally a sandbox account of the user's own) allowed to start
    them, `subnet` a private subnet with a way out (its NAT), or a public one
    with `public_subnet` (a public address, closed to the internet); the security
    group and the VPC's EC2 Instance Connect Endpoint are made at the first
    start when there are none. The instance gets no role. `disk_key` encrypts
    the instance's disk, by default with a KMS key only the user may use.

    The session ends when the agent has had no new input for `idle_minutes`
    after its last turn (`done_minutes` when it said the task is done), or
    after `max_hours`; with `end_with_credentials`,
    also when the session's source credentials (the user's own, sent from the
    computer) end (otherwise the agent goes on without AWS); `mobile_signin`
    renews them by a sign-in on the mobile device (off unless set).
    """

    profile: Optional[str] = None
    region: Optional[str] = None
    subnet: Optional[str] = None
    security_group: Optional[str] = None
    public_subnet: bool = False
    instance_type: str = DEFAULT_REMOTE_INSTANCE_TYPE
    spot: bool = True
    volume_gb: int = DEFAULT_REMOTE_VOLUME_GB
    max_hours: int = DEFAULT_REMOTE_MAX_HOURS
    idle_minutes: int = DEFAULT_REMOTE_IDLE_MINUTES
    done_minutes: int = DEFAULT_REMOTE_DONE_MINUTES
    agent_permissions: Optional[str] = None
    end_with_credentials: bool = False
    # The folder's current branch goes with its history, and the agent's commits come back onto it (off: the
    # files only). On by default, as a local session leaves the agent's commits in the user's repository; the
    # history holds whatever was ever committed, so the plan names its secret-looking files before the start.
    git_history: bool = True
    mobile_signin: bool = False
    disk_key: str = "cactus"
    # Named templates (RemoteTemplate) and the one a start uses when it names none.
    templates: dict[str, "RemoteTemplate"] = field(default_factory=dict)
    template: Optional[str] = None
    # Where a session started on a new folder (no folder of the computer's) puts its work when it comes back.
    folders: str = DEFAULT_REMOTE_FOLDERS

    @property
    def enabled(self) -> bool:
        return self.profile is not None

    def template_named(self, name: Optional[str]) -> Optional["RemoteTemplate"]:
        """The template `name` (or the default one), None for none; ValueError for a name the config lacks."""
        name = name or self.template
        if not name:
            return None
        if name not in self.templates:
            raise ValueError(f"remote.templates has no {name!r} (it has: {', '.join(self.templates) or 'none'})")
        return self.templates[name]


@dataclass
class RepoSpec:
    """A repository a template clones into the session's folder, on the instance."""

    url: str
    branch: Optional[str] = None
    # Where in the folder: its own subfolder (named after the repository by default), or the folder itself (".").
    path: str = ""


@dataclass
class RemoteTemplate:
    """
    `remote.templates.<name>`: what a remote session starts with when it has
    no folder of the computer's (a new folder, from the computer or the
    phone), or what it adds to one: the repositories cloned into its folder
    on the instance (git's data stays out of the agent's reach, as for any
    folder), the image it starts from, the container's extra tools, a setup
    command run in the container before the first turn, the instance's
    size, the task it gets when none is given and lines added to the
    agent's instructions. Set up can build an image of its own for it.
    """

    name: str
    base: str = DEFAULT_REMOTE_BASE
    repos: list[RepoSpec] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    instance_type: Optional[str] = None
    volume_gb: Optional[int] = None
    spot: Optional[bool] = None
    setup: Optional[str] = None
    task: Optional[str] = None
    instructions: Optional[str] = None
    description: Optional[str] = None


@dataclass
class ResumeConfig:
    """
    `resume:` - what happens when an agent reaches its plan's usage limit
    (limits.py): the user is always told, in every place the session tells
    them anything, and asked whether to resume it when the limit resets. With
    `local` (local sessions, off by default) or `remote` (remote sessions, on
    by default) it is resumed then without asking, and the user can still
    cancel or move it. `message` is the instruction the agent resumes with;
    `permissions` what a local session's agent may do when it resumes with
    nobody at the editor (`edits`: file edits and cactus-perm, other tools
    refused; `all`: every tool; Codex runs as it always does in the container).
    """

    local: bool = False
    remote: bool = True
    message: str = ""
    permissions: str = "edits"


@dataclass
class CleanupConfig:
    """
    `cleanup:` - the sessions' images in Docker (cleanup.py). `images_days`:
    a work image neither built nor used by a session in that many days is
    removed (0 keeps them; images built from an older Dockerfile that a newer
    build untagged go anyway, no session can use them again). `auto`: done when a session ends and no
    other one runs; `cactus sweep` does it on demand either way.
    """

    auto: bool = True
    images_days: int = 30


@dataclass
class ChannelConfig:
    """
    `channel:` - the messaging app the user is reached on (channel.py).

    `notify` (off by default): a local session the Web UI runs gets a chat of
    its own there (localchat.py), with its permission requests to answer and
    its alerts; a remote session always has one. `agent_replies`: a remote session
    sends the agent's last message at the end of each turn, which carries
    what the agent read and wrote to a service outside the company; off, the
    user gets only that the turn ended. `totp`: approving a high-risk request
    from the mobile device also needs a code from an authenticator app,
    so the channel's account alone cannot approve one; unset, it is on as
    soon as an authenticator is set up (`totp_on`). `voice`: a remote
    session takes voice messages, transcribed on its instance and confirmed
    by the user before they reach the agent.
    """

    type: Optional[str] = None
    notify: bool = False
    agent_replies: bool = True
    totp: Optional[bool] = None  # None: on when an authenticator is set up
    # Voice messages to a remote session, transcribed on its instance (transcribe.py)
    # and sent to the agent once the user confirms the text.
    voice: bool = False
    # The languages the user speaks in them (ISO codes: it, en): the transcription chooses among these only, which
    # keeps English spoken with an accent from being written as another language. Empty: any language.
    voice_languages: list[str] = field(default_factory=list)
    # The cactus chat takes commands (phone.py): resume a session waiting for its agent's limit, continue a
    # stopped remote session, start one on a new folder. Read by this computer only, while the Web UI's server
    # (`cactus-ui`) or `cactus schedule run` is running.
    commands: bool = False

    @property
    def enabled(self) -> bool:
        return self.type is not None

    def totp_on(self, authenticator: bool) -> bool:
        """`totp` as set, else whether an authenticator was set up (its seed in the channel's store)."""
        return authenticator if self.totp is None else self.totp


@dataclass
class PolicyCheckConfig:
    """
    `policy_validation:` - the IAM Access Analyzer checks run on a permission
    request before the user is asked to approve it (see policycheck.py).

    The checks run only when the analysis is enabled (`analysis.auto_minutes`, off by
    default); these switches then choose which. They are advice, never a
    decision: the request reaches the user whatever they find.

    `validate` runs ValidatePolicy (free, read-only) and shows its findings
    next to the tool's own warnings; with `auto_fix` the fixable ones (a
    mistyped action, a redundant resource) are offered as a corrected set of
    statements that the user can accept before deciding. `check_access_not_granted`
    additionally asks Access Analyzer whether the statements would grant any of
    `critical_actions`; it is a paid API call, so it is off unless asked for.
    """

    validate: bool = DEFAULT_VALIDATE_POLICY
    auto_fix: bool = DEFAULT_VALIDATE_AUTO_FIX
    check_access_not_granted: bool = DEFAULT_CHECK_ACCESS_NOT_GRANTED
    critical_actions: list[str] = field(default_factory=lambda: list(DEFAULT_CRITICAL_ACTIONS))


@dataclass
class AthenaConfig:
    """
    `logging_account.athena:` - the organizational trail's table in the log
    archive account.

    The trail and its bucket are assumed to exist already (an organization
    trail delivering to the log archive account). The Glue database, table and
    Athena workgroup are deployed by `cactus setup` (templates/cactus-athena-audit.yaml),
    which writes these names into the organization file it creates.
    """

    enabled: bool = False
    database: str = DEFAULT_ATHENA_DATABASE
    table: str = DEFAULT_ATHENA_TABLE
    workgroup: str = DEFAULT_ATHENA_WORKGROUP
    # None uses the workgroup's own result location (what the template sets).
    output_location: Optional[str] = None
    # Informational: the setup file is what builds the table's S3 layout.
    organization_id: Optional[str] = None
    cloudtrail_bucket: Optional[str] = None
    cloudtrail_prefix: str = ""
    timeout_seconds: int = DEFAULT_ATHENA_TIMEOUT_SECONDS


@dataclass
class LoggingAccountConfig:
    """
    `logging_account:` - where the organization keeps its CloudTrail logs.

    Optional throughout: with no `profile` the report behaves exactly as before
    (LookupEvents per member account). With one, and `athena.enabled`, the
    report queries the trail's table on that profile instead.
    """

    profile: Optional[str] = None
    region: Optional[str] = None
    athena: AthenaConfig = field(default_factory=AthenaConfig)

    @property
    def athena_enabled(self) -> bool:
        return bool(self.profile) and self.athena.enabled


@dataclass
class AuthConfig:
    """
    `auth:` - how the agent reaches its model, one mode per user (agents.py).

    `login` (default): the agent's own sign-in, made once in a container
    (claude.ai or a Claude Console account for Claude Code; ChatGPT or an
    OpenAI API key for Codex). `bedrock`: the agent on Amazon Bedrock
    through `agent_profile`, a host
    profile prepared for it beforehand and copied into the container's AWS
    config (temporary credentials scoped down to calling models, renewed by
    the host); the analyses
    then run on Amazon Nova with `analysis.profile`, never copied. `region`
    defaults to the agent profile's, `model` (optional) pins the model.

    `host_login` (with `login`): `separate` (default) never reads nor writes
    the host's login: the containers sign in on their own. `share` starts the
    containers with the agent's login made on the host, and keeps the host's
    Claude Code and Codex logins alive by writing a newer one back (login.py):
    a convenience with a risk the host takes on, since a refresh token cannot
    be checked without spending it (docs/design/container.md).
    """

    mode: str = AUTH_LOGIN
    agent_profile: Optional[str] = None
    region: Optional[str] = None
    model: Optional[str] = None
    host_login: str = HOST_LOGIN_SEPARATE

    @property
    def share_host_login(self) -> bool:
        return not self.bedrock and self.host_login == HOST_LOGIN_SHARE

    @property
    def bedrock(self) -> bool:
        return self.mode == AUTH_BEDROCK


@dataclass
class GitCredential:
    """
    One HTTPS token the container's git may use (`git.credentials[]`).

    The token is a dedicated one the user made for sessions (a fine-grained,
    repository-scoped, short-lived token), read from `token_file` on the host at
    start. `remotes` are `owner/repo` globs on that host: the helper in the
    container hands the token out only for those. The token's own scope is the
    real limit, since whatever the container can use, the agent can read.

    `from_host` (instead of `token_file`, off unless an entry says it): the
    credential the host's own git has for `host`, asked of its credential
    helpers at start (`git credential fill`: the OS keychain, Git Credential
    Manager, `gh`...), for this host only. Usually the user's personal token,
    with all their access: the user chooses it, per host, knowing that.
    """

    host: str
    token_file: Optional[Path] = None
    username: str = DEFAULT_GIT_USERNAME
    remotes: list[str] = field(default_factory=lambda: ["*"])
    from_host: bool = False


@dataclass
class GitConfig:
    """
    `git:` (Low priority L1) - git inside the container.

    `identity`: `host` (default) copies user.name and user.email from the host's
    global git config, and nothing else; `none` sets no identity; a mapping
    {name, email} sets them. `credentials`: HTTPS tokens for pushes and private
    clones, none by default. `ssh_key`: the path of a private key to copy into
    the session for SSH remotes, off by default - a token is preferred, because
    a key in the container can be read by whatever runs there. `host_config`:
    keys of your global git config to carry into the session (empty by
    default), for the settings you actually work with; keys that would let a
    repository run a command or redirect credentials are refused.

    `clone` (off by default): the container gets a copy of the repository
    (gitclone.py) instead of the workspace itself; the agent asks for a
    branch to be pushed back, and only branches matching `push_branches`
    can be.
    """

    identity: str = GIT_IDENTITY_HOST
    name: Optional[str] = None
    email: Optional[str] = None
    credentials: list[GitCredential] = field(default_factory=list)
    ssh_key: Optional[Path] = None
    host_config: list[str] = field(default_factory=list)
    clone: bool = False
    push_branches: list[str] = field(default_factory=lambda: list(DEFAULT_PUSH_BRANCHES))

    @property
    def hosts(self) -> list[str]:
        """The hosts the container's git has a token for."""
        return list(dict.fromkeys(c.host for c in self.credentials))


@dataclass
class EgressConfig:
    """
    `egress:` (Low priority L3) - outbound network access of the work container.

    `open` (default): Docker's default, anything is reachable. `allowlist`: only
    through the session's proxy, to the built-in groups (AWS, the model's API,
    VS Code, and with `packages` PyPI, npm and the Terraform registry), the
    hosts of `git.credentials`, and `allow`. `deny` takes any of those back, a
    built-in one included; `packages: false` drops that whole group. `undeny`
    lifts entries of the built-in deny list (AWS_DENY). `analysis` confines
    the analysis sandbox to the model's API the same way. `upstream` is the
    proxy the network requires, which the session's proxies go through;
    `upstream_credentials` the file with its Basic sign-in, USER:PASSWORD.
    `exfiltration_guard` closes the way out inside AWS, which no proxy sees
    (exfiltration.py): `off`, `org` or `account`, or None for the mode's
    default (Config.exfiltration_guard).
    """

    mode: str = EGRESS_OPEN
    allow: list[str] = field(default_factory=list)
    # Host names or patterns never reachable, even when a built-in group or
    # `allow` covers them: how a built-in entry is taken back.
    deny: list[str] = field(default_factory=list)
    # Entries of AWS_DENY this config lifts, exactly as listed there.
    undeny: list[str] = field(default_factory=list)
    packages: bool = True
    analysis: bool = False
    # The network's own proxy, `http://host:port` (EGRESS_UPSTREAM_PATTERN), or None.
    upstream: Optional[str] = None
    # A file on this machine holding USER:PASSWORD for `upstream` (Basic), read at
    # each proxy start (egress.upstream_auth); never copied into the session.
    upstream_credentials: Optional[Path] = None
    # As written (EXFILTRATION_LEVELS), or None: `account` with the allowlist, `off` without.
    exfiltration_guard: Optional[str] = None

    @property
    def allowlist(self) -> bool:
        return self.mode == EGRESS_ALLOWLIST


@dataclass
class EscalationConfig:
    """
    `escalation_guard:` (Optional O2): the deny set carried by every session's
    guard layer, `off` | `low` | `medium` | `high`.

    `inline` false is `off`: only the always-on deny (sts:AssumeRo* and other credentials). With
    `inline` true the `level`'s compact deny set (see escalation.py) is added
    too.
    """

    level: str = DEFAULT_ESCALATION_LEVEL
    inline: bool = False

    @property
    def session_level(self) -> str:
        """`off`, or the level applied to the session policy."""
        return self.level if self.inline else "off"

    @classmethod
    def for_session(cls, level: str) -> "EscalationConfig":
        """The config for a session level (`off` | `low` | `medium` | `high`)."""
        return _parse_escalation(level)


# `_from_dict`'s file_agent when the data given is the file itself (no flags laid over it).
_FROM_DATA = object()


@dataclass
class Config:
    """Settings for a session. Precedence: CLI flag > config file > default."""

    # Host profiles (names or globs). `source_profile` is the Main-group single
    # profile and is used only when `profiles` is not set.
    profiles: list[str] = field(default_factory=lambda: [DEFAULT_SOURCE_PROFILE])
    # The optional cactus role (docs/aws-setup.md, "A cactus role"): an IAM role assumed in each
    # profile's account instead of scoping the profile's own credentials. None: no role, the default.
    # `roles` maps profile globs to a role name, None (scoped credentials), and, discouraged, `own`
    # (the profile's own role_arn, from its source_profile) or {role, source} (a role of the profile's
    # account assumed from another profile, e.g. the management account's); first match wins.
    role_name: Optional[str] = None
    roles: dict[str, Any] = field(default_factory=dict)
    # A ceiling of Cactus's own (a named policy or a JSON file) under the user's permissions: on scoped
    # credentials, the first guard layer allows only it, so no grant goes beyond it. None: Allow *.
    # A mapping gives each profile glob its own (None: none), first match wins, as `roles` does.
    ceiling: Union[str, dict[str, Optional[str]], None] = None
    # Deny deleting (destructive.py): off, on, or own (all but what the agent created; `tagged` reads as own).
    destructive_guard: str = "off"
    # With `own`: the tag (key=value) of the EC2, ELB, EFS and VPC Lattice resources the agent may delete.
    # None: workspace=<marker>.
    destructive_tag: Optional[str] = None
    # Guards of some profiles only: profile glob -> {escalation_guard, destructive_guard, exfiltration_guard: level},
    # first match wins (as `roles`, `ceiling`), each level set there replacing the session's for those profiles
    # (for_profile). The guards are per profile anyway: each profile's denies are its own session policy.
    profile_guards: dict[str, dict[str, str]] = field(default_factory=dict)
    region: Optional[str] = None
    # Renew when fewer than this many seconds remain (debug aid for testing rotation).
    debug_renewal_seconds: Optional[int] = None
    policies: PoliciesConfig = field(default_factory=PoliciesConfig)
    analysis: AnalysisConfig = field(default_factory=AnalysisConfig)
    escalation_guard: EscalationConfig = field(default_factory=EscalationConfig)
    policy_validation: PolicyCheckConfig = field(default_factory=PolicyCheckConfig)
    logging_account: LoggingAccountConfig = field(default_factory=LoggingAccountConfig)
    auth: AuthConfig = field(default_factory=AuthConfig)
    git: GitConfig = field(default_factory=GitConfig)
    egress: EgressConfig = field(default_factory=EgressConfig)
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    # Experimental tripwires (canaries.py), off by default.
    canaries: CanariesConfig = field(default_factory=CanariesConfig)
    remote: RemoteConfig = field(default_factory=RemoteConfig)
    channel: ChannelConfig = field(default_factory=ChannelConfig)
    resume: ResumeConfig = field(default_factory=ResumeConfig)
    # The model and effort each agent starts with (`models:`), by agent.
    models: dict[str, ModelChoice] = field(default_factory=dict)
    # The Web UI's help assistant (assistant.py): on, the Claude model it asks, and whether it reads the source too.
    assistant: bool = DEFAULT_ASSISTANT
    assistant_model: str = DEFAULT_ASSISTANT_MODEL
    assistant_code: bool = DEFAULT_ASSISTANT_CODE
    # Ask GitHub for the latest release once a day (updates.py).
    update_check: bool = DEFAULT_UPDATE_CHECK
    # The organization settings file this config came from (`--org NAME`), and
    # where such files live. Recorded so the UI can show and switch between them.
    org: Optional[str] = None
    orgs_dir: Path = field(default_factory=lambda: DEFAULT_ORGS_DIR)
    # `cactus-perm` inside the container: the session's policies and rules as
    # the agent's managed instructions (CLAUDE.md, or Codex's requirements) plus
    # the command the agent uses to ask you for an extra AWS permission. One
    # switch, on by default.
    ask_access: bool = True
    # The tools the agent may call (`Read`, `Bash`, `mcp__github__*`; globs),
    # or None for every tool. The host refuses any other tool call when the
    # agent's hook hands it in (journal.py), before it runs.
    allowed_tools: Optional[list[str]] = None
    # The coding agents in the container (agents.py), usually one, the first
    # being the primary; and the editor that attaches to it (launcher.py).
    # `editor` below is something else: the text editor for the `e` answer to
    # a permission request.
    agents: list[str] = field(default_factory=lambda: [DEFAULT_AGENT])
    # Whether the file (or a flag) names the agents; if not, they follow the editor.
    agents_set: bool = False
    # The agents the file names, whatever a flag or the editor chose for one
    # session (Claude Code when it names none): the CLI a session with no
    # agent of its own (the editor's AI) runs its analyses on.
    config_agents: list[str] = field(default_factory=lambda: [DEFAULT_AGENT])
    ide: str = DEFAULT_EDITOR
    # How the editor attaches (launcher.py): `ssh`, or `dev-container` for VS
    # Code's and Cursor's Dev Containers extensions, which forward the host's
    # SSH agent and credential helpers into the container (bridges.py). Kiro
    # attaches over SSH whatever this says.
    attach: str = DEFAULT_ATTACH
    # Build the agent's CLI into the tools image (the extensions need no CLI).
    # Baked into the prebuilt image, so it costs one build, not one per start.
    agent_cli: bool = False
    # No MCP server, hook, plugin or editor extension the session adds by
    # itself: only what cactus gives it (agents.py, managed_files). Off by default.
    lock_installs: bool = False
    # The MCP servers cactus gives the agents (agents.McpServer), in the
    # container's managed files: readable by the agent, so no secrets.
    mcp_servers: list[McpServer] = field(default_factory=list)
    # AWS only through the AWS MCP Server (policies.MCP_ONLY_DENY in every
    # session policy, the server given to the agents). Off by default.
    mcp_only: bool = False
    # Folders besides the workspace the agent may read, mounted read-only (devcontainer.read_only_mounts):
    # other repositories, documentation. A remote session sends copies (remote.read_only_plan).
    read_only_folders: list[str] = field(default_factory=list)
    # Preferred editor for the `e` (edit) answer to a permission request. None
    # falls back to $VISUAL / $EDITOR / nano / vi (see permissions.py).
    editor: Optional[str] = None
    # Extra VS Code extension ids installed in the container besides the
    # built-in ones; `-<id>` leaves a removable built-in one out.
    extensions: list[str] = field(default_factory=list)
    # Extra Ubuntu packages baked into the tools image besides the built-in
    # tools (installed from the distro repos, APT-verified; one image per
    # set); `-aws-cli` and `-terraform` leave those out.
    tools: list[str] = field(default_factory=list)
    # A Dockerfile of the user's own built on top of the tools image: the name
    # of ~/.cactus/dockerfiles/<name>.Dockerfile (devcontainer.ensure_user_image).
    dockerfile: Optional[str] = None
    # What cactus removes from Docker by itself (cleanup.py).
    cleanup: "CleanupConfig" = field(default_factory=lambda: CleanupConfig())
    # Profile to use as [default] in the container. None means no [default] section
    # is created (each profile keeps only its own name). When set, the profile
    # must be in the profiles list.
    default_profile: Optional[str] = None

    @property
    def no_aws(self) -> bool:
        """True for a session with no AWS credentials at all (`-p none`, `profiles: []`)."""
        return not self.profiles

    @property
    def aws_mcp(self) -> bool:
        """True when the session reaches AWS through the AWS MCP Server alone (`mcp_only` with AWS access)."""
        return self.mcp_only and not self.no_aws

    @property
    def session_allowed_tools(self) -> Optional[list[str]]:
        """`allowed_tools` as the session applies it: with mcp_only, the AWS MCP Server's tools too."""
        if self.allowed_tools is None or not self.aws_mcp or AWS_MCP_TOOLS in self.allowed_tools:
            return self.allowed_tools
        return [*self.allowed_tools, AWS_MCP_TOOLS]

    @property
    def agent(self) -> str:
        """The primary agent: the first of `agents`, or `none`."""
        return self.agents[0] if self.agents else NO_AGENT

    @property
    def agent_records(self) -> tuple[Agent, ...]:
        """The agents, none for the editor's own AI alone (`agent: none`, the default with Cursor and Kiro)."""
        return tuple(agent_named(name) for name in self.agents)

    @property
    def editor_record(self) -> Editor:
        """The editor, attached as `attach` says when it can be (Kiro attaches over SSH only)."""
        editor = editor_named(self.ide)
        return editor_named(self.ide, self.attach if self.attach in editor.attaches else None)

    @property
    def exfiltration_guard(self) -> str:
        """The exfiltration guard's level (exfiltration.py): as set, else `account` with the allowlist, else `off`."""
        if self.egress.exfiltration_guard is not None:
            return self.egress.exfiltration_guard
        return EXFILTRATION_ACCOUNT if self.egress.allowlist else EXFILTRATION_OFF

    @property
    def source_profile(self) -> Optional[str]:
        """The first profile (for backward compatibility), or None with no_aws."""
        return self.profiles[0] if self.profiles else None

    def role_for(self, profile: str) -> Any:
        """
        The role a (concrete) host profile assumes: a role name, `own`, {role, source}, or None (its own
        credentials, scoped).
        """
        for pattern, role in self.roles.items():
            if fnmatch.fnmatchcase(profile, pattern):
                return role
        return self.role_name

    def ceiling_for(self, profile: str) -> Optional[str]:
        """The ceiling of a (concrete) host profile: `ceiling:` itself, or its mapping's first match."""
        if not isinstance(self.ceiling, dict):
            return self.ceiling
        return next((ref for pattern, ref in self.ceiling.items() if fnmatch.fnmatchcase(profile, pattern)), None)

    def guards_for(self, profile: str) -> dict[str, str]:
        """The guard levels `profile_guards` sets for a (concrete) host profile: its first matching glob's, or {}."""
        return next((levels for pattern, levels in self.profile_guards.items()
                     if fnmatch.fnmatchcase(profile, pattern)), {})

    def for_profile(self, profile: str) -> "Config":
        """
        This config as a profile's guards see it: the levels `profile_guards` sets for it in place of the
        session's (escalation_guard, destructive_guard, egress.exfiltration_guard), the rest shared.
        """
        levels = self.guards_for(profile)
        if not levels:
            return self
        return replace(
            self,
            escalation_guard=(_parse_escalation(levels["escalation_guard"]) if "escalation_guard" in levels
                              else self.escalation_guard),
            destructive_guard=levels.get("destructive_guard", self.destructive_guard),
            egress=(replace(self.egress, exfiltration_guard=levels["exfiltration_guard"])
                    if "exfiltration_guard" in levels else self.egress))

    @property
    def ceilings(self) -> list[str]:
        """Every ceiling `ceiling:` names, for the profiles it applies to."""
        refs = self.ceiling.values() if isinstance(self.ceiling, dict) else [self.ceiling]
        return [ref for ref in refs if ref]

    def keep_git_tokens(self, hosts: Iterable[str]) -> None:
        """
        Give this session only the tokens of `git.credentials` for `hosts`
        (`--git token=HOST`; none for an empty list).

        Which tokens the session gets, not which hosts it reaches: with the
        allowlist a host left without its token stays reachable (public
        clones, a browser), as when every token is kept.

        Raises:
            ValueError: a host the config has no token for.
        """
        chosen = {h.lower() for h in hosts}
        unknown = sorted(chosen - set(self.git.hosts))
        if unknown:
            raise ValueError(f"--git token=: the config has no token for {', '.join(unknown)} "
                             f"(git.credentials: {', '.join(self.git.hosts) or 'none'})")
        kept = [h.split(":", 1)[0] for h in self.git.hosts if h not in chosen]
        self.egress.allow = list(dict.fromkeys(self.egress.allow + kept))
        self.git.credentials = [c for c in self.git.credentials if c.host in chosen]

    @classmethod
    def load(
        cls,
        config_path: Optional[Path] = None,
        cli_overrides: Optional[dict[str, Any]] = None,
        org: Optional[str] = None,
        orgs_dir: Optional[Path] = None,
        settings: Sequence[str] = (),
    ) -> "Config":
        """
        Load the config file, lay the organization's file over it and the
        `--set` settings over both, then apply non-None CLI overrides on top.

        A missing default file is fine; a missing file given explicitly - or a
        named org with no file - is an error. Two keys merge rather than
        replace: `extensions` and `tools` (the CLI's are added to the file's).

        Args:
            org: name of a file under `orgs_dir` (without the .yaml suffix)
                holding that organization's defaults, laid over the base config
                with `overlay`, so the shared settings can stay in one file.
            orgs_dir: where those files live; DEFAULT_ORGS_DIR unless the base
                config's `orgs_dir` or this argument says otherwise.
            settings: `KEY=VALUE` / `KEY+=VALUE` items (apply_settings), as
                if written in the file, so the file's own checks apply.

        Raises:
            ValueError: invalid values, unreadable file, or unknown org.
        """
        data: dict[str, Any] = {}

        if config_path is not None:
            data = cls._read_file(config_path)
        elif DEFAULT_CONFIG_PATH.exists():
            data = cls._read_file(DEFAULT_CONFIG_PATH)

        base_dir = orgs_dir or _parse_orgs_dir(data.get("orgs_dir"))
        if org is not None:
            data = overlay(data, cls._read_file(org_config_path(org, base_dir)))
        data["orgs_dir"] = str(base_dir)
        apply_settings(data, settings)
        file_agent = data.get("agent")  # before the flags: the analyses' fallback (config_agents)

        for key, value in (cli_overrides or {}).items():
            if value is None:
                continue
            if key == "egress" and isinstance(value, str) and isinstance(data.get("egress"), dict):
                value = {**data["egress"], "mode": value}  # --egress sets the mode, the file keeps its hosts
            if key == "exfiltration_guard":
                # A setting of the network section: the file keeps the rest of it.
                egress = data.get("egress")
                egress = {"mode": egress} if isinstance(egress, str) else dict(egress or {})
                key, value = "egress", {**egress, "exfiltration_guard": value}
            if key in ("analysis", "budget") and isinstance(value, dict) and isinstance(data.get(key), dict):
                # --scan after= / every=, -b tokens= / aws= set their own key; the file
                # keeps the rest.
                value = {**data[key], **value}
            if key == "roles" and isinstance(value, dict):
                # -p PROFILE:ROLE and -n: checked before the file's entries, which still apply to the rest.
                file_roles = data.get("roles") if isinstance(data.get("roles"), dict) else {}
                value = {**value, **{k: v for k, v in file_roles.items() if k not in value}}
            if key in ("extensions", "tools") and isinstance(value, list):
                existing = data.get(key) or []
                value = [*(existing if isinstance(existing, list) else [existing]), *value]
            data[key] = value

        config = cls._from_dict(data, file_agent=file_agent)
        config.org = org
        return config

    @staticmethod
    def _read_file(path: Path) -> dict[str, Any]:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        except OSError as e:
            raise ValueError(f"cannot read config file {path}: {e}") from e
        except yaml.YAMLError as e:
            raise ValueError(f"config file {path} is not valid YAML: {e}") from e

        if not isinstance(data, dict):
            raise ValueError(f"config file must be a YAML mapping, got {type(data).__name__}")

        retired = sorted(set(data) & set(RETIRED_KEYS))
        if retired:
            print(f"Warning: {path}: {', '.join(retired)} {RETIRED_NOTE}", file=sys.stderr)
        unknown = sorted(set(data) - KNOWN_KEYS - set(RETIRED_KEYS))
        if unknown:
            print(f"Warning: {path}: ignoring unknown config keys: {', '.join(unknown)}", file=sys.stderr)
        return data

    @classmethod
    def _from_dict(cls, data: dict[str, Any], file_agent: Any = _FROM_DATA) -> "Config":
        config = cls()
        named = data.get("agent") if file_agent is _FROM_DATA else file_agent
        config.config_agents = (parse_agent_names(named) if named is not None else []) or [DEFAULT_AGENT]

        if "source_profile" in data:
            value = data["source_profile"]
            if not isinstance(value, str) or not PROFILE_PATTERN.match(value):
                raise ValueError(
                    "source_profile must be 1-64 characters of letters, digits, '.', '_', '@' or '-'"
                )
            config.profiles = [value]

        if "profiles" in data:  # wins over source_profile
            config.profiles = _parse_profiles(data["profiles"])

        if "region" in data:
            value = data["region"]
            if value is not None and (not isinstance(value, str) or not REGION_PATTERN.match(value)):
                raise ValueError("region must be null or an AWS region name")
            config.region = value

        if "role_name" in data:
            config.role_name = _parse_role_name(data["role_name"], "role_name")

        if "roles" in data:
            config.roles = _parse_roles(data["roles"])

        if "debug_renewal_seconds" in data:
            value = data["debug_renewal_seconds"]
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
                raise ValueError("debug_renewal_seconds must be a positive integer")
            config.debug_renewal_seconds = value

        if "policies" in data:
            config.policies = _parse_policies(data["policies"])

        if "analysis" in data:
            config.analysis = _parse_analysis(data["analysis"])

        if "escalation_guard" in data:
            config.escalation_guard = _parse_escalation(data["escalation_guard"])

        if "ask_access" in data:
            if not isinstance(data["ask_access"], bool):
                raise ValueError("ask_access must be true or false")
            config.ask_access = data["ask_access"]

        if "allowed_tools" in data:
            config.allowed_tools = _parse_allowed_tools(data["allowed_tools"])

        if "agent_cli" in data:
            if not isinstance(data["agent_cli"], bool):
                raise ValueError("agent_cli must be true or false")
            config.agent_cli = data["agent_cli"]

        if data.get("lock_installs") is not None:
            if not isinstance(data["lock_installs"], bool):
                raise ValueError("lock_installs must be true or false")
            config.lock_installs = data["lock_installs"]

        if "mcp_servers" in data:
            config.mcp_servers = _parse_mcp_servers(data["mcp_servers"])

        if data.get("mcp_only") is not None:
            if not isinstance(data["mcp_only"], bool):
                raise ValueError("mcp_only must be true or false")
            config.mcp_only = data["mcp_only"]

        if "ceiling" in data:
            config.ceiling = _parse_ceiling(data["ceiling"])

        if "profile_guards" in data:
            config.profile_guards = _parse_profile_guards(data["profile_guards"])

        if data.get("destructive_guard") is not None:
            value = data["destructive_guard"]
            value = {True: "on", False: "off"}.get(value, value) if isinstance(value, bool) else value
            config.destructive_guard = normalize_destructive_level(str(value))
        if data.get("destructive_tag") is not None:
            if not isinstance(data["destructive_tag"], str):
                raise ValueError("destructive_tag must be key=value")
            parse_destructive_tag(data["destructive_tag"], "0" * 12)
            config.destructive_tag = data["destructive_tag"].strip()
        if config.mcp_only and any(s.name == AWS_MCP_SERVER for s in config.mcp_servers):
            raise ValueError(f"mcp_servers.{AWS_MCP_SERVER}: with mcp_only, that name is the AWS MCP Server's")

        if "agent" in data:  # one agent, or a list of them
            config.agents = parse_agent_names(data["agent"])

        if "ide" in data:
            value = data["ide"]
            if value is not None and value not in EDITORS:
                raise ValueError(f"ide must be one of {', '.join(EDITORS)} (`editor` is the text editor for "
                                 f"permission requests)")
            config.ide = value or DEFAULT_EDITOR

        if "attach" in data:
            value = data["attach"]
            if value is not None and value not in ATTACH_MODES:
                raise ValueError(f"attach must be one of {', '.join(ATTACH_MODES)}")
            config.attach = value or DEFAULT_ATTACH

        config.agents_set = "agent" in data
        if not config.agents_set and config.editor_record.own_ai:
            # Cursor and Kiro bring their own AI: an agent of cactus's only when asked for.
            config.agents = []

        if "editor" in data:
            value = data["editor"]
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError("editor must be null or a command string (e.g. vim)")
            config.editor = value.strip() if isinstance(value, str) else None

        if "extensions" in data:
            config.extensions = _parse_extensions(data["extensions"])

        if "tools" in data:
            config.tools = _parse_tools(data["tools"])

        if "dockerfile" in data:
            config.dockerfile = parse_dockerfile_name(data["dockerfile"])

        if "cleanup" in data:
            config.cleanup = parse_cleanup(data["cleanup"])

        if "default_profile" in data:
            value = data["default_profile"]
            if value is not None and (not isinstance(value, str) or not PROFILE_PATTERN.match(value)):
                raise ValueError("default_profile must be null or a valid profile name")
            config.default_profile = value

        if "policy_validation" in data:
            config.policy_validation = _parse_policy_validation(data["policy_validation"])

        if "logging_account" in data:
            config.logging_account = _parse_logging_account(data["logging_account"])

        if "orgs_dir" in data:
            config.orgs_dir = _parse_orgs_dir(data["orgs_dir"])

        if "auth" in data:
            config.auth = _parse_auth(data["auth"])

        if "git" in data:
            config.git = parse_git(data["git"])

        if "egress" in data:
            config.egress = parse_egress(data["egress"])

        if "budget" in data:
            config.budget = parse_budget(data["budget"])

        if "canaries" in data:
            config.canaries = parse_canaries(data["canaries"])

        if "remote" in data:
            config.remote = parse_remote(data["remote"])

        if "channel" in data:
            config.channel = parse_channel(data["channel"])

        if "resume" in data:
            config.resume = parse_resume(data["resume"])

        if "models" in data:
            config.models = parse_models(data["models"])

        if "assistant" in data:
            if not isinstance(data["assistant"], bool):
                raise ValueError("assistant must be true or false")
            config.assistant = data["assistant"]
        if data.get("assistant_model") is not None:
            model = data["assistant_model"]
            if not isinstance(model, str) or not MODEL_PATTERN.match(model):
                raise ValueError("assistant_model must be a model name or alias, such as sonnet or haiku")
            config.assistant_model = model
        if data.get("read_only_folders") is not None:
            config.read_only_folders = parse_read_only_folders(data["read_only_folders"])
        if data.get("assistant_code") is not None:
            if not isinstance(data["assistant_code"], bool):
                raise ValueError("assistant_code must be true or false")
            config.assistant_code = data["assistant_code"]
        if "update_check" in data:
            if not isinstance(data["update_check"], bool):
                raise ValueError("update_check must be true or false")
            config.update_check = data["update_check"]

        analysis = data.get("analysis")
        _resolve_analysis_engine(config, explicit=isinstance(analysis, dict) and analysis.get("engine") is not None)
        return config


def _parse_role_name(value: Any, where: str) -> Optional[str]:
    """A role name, or None (null, "", `none`) for the profile's own credentials, scoped."""
    if value is None or (isinstance(value, str) and value.strip().lower() in ("", "none")):
        return None
    if not isinstance(value, str) or not ROLE_NAME_PATTERN.match(value):
        raise ValueError(f"{where} must be null or an IAM role name (1-64 characters valid in a role name)")
    return value


def _parse_roles(value: Any) -> dict[str, Any]:
    """
    `roles:` - profile glob -> IAM role name, null (no role), `own`, or {role, source}, in order of
    precedence.
    """
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("roles must be a mapping of profile name or glob -> IAM role name (or null)")
    roles: dict[str, Any] = {}
    for pattern, role in value.items():
        where = f"roles: {pattern!r}"
        if not isinstance(pattern, str) or not PROFILE_GLOB_PATTERN.match(pattern):
            raise ValueError(f"roles: {pattern!r} is not a valid profile name or glob")
        if role == OWN_ROLE:
            roles[pattern] = OWN_ROLE
        elif isinstance(role, dict):
            if set(role) != {"role", "source"}:
                raise ValueError(f"{where}: a mapping takes `role` (a role of the profile's account) and `source` "
                                 f"(the profile that assumes it)")
            source = role["source"]
            if not isinstance(source, str) or not PROFILE_PATTERN.match(source):
                raise ValueError(f"{where}: source must be a host profile's name")
            name = _parse_role_name(role["role"], f"{where}: role")
            if name is None:
                raise ValueError(f"{where}: role must name an IAM role")
            roles[pattern] = {"role": name, "source": source}
        else:
            roles[pattern] = _parse_role_name(role, where)
    return roles


def _parse_ceiling(value: Any) -> Union[str, dict[str, Optional[str]], None]:
    """
    `ceiling:` - a named policy (as in a session policy) or a JSON policy file; null for none. Or a mapping of
    profile globs to one of those (null: none for them), first match wins, as `roles:` (a profile no glob
    matches has none).
    """
    if isinstance(value, dict):
        ceilings: dict[str, Optional[str]] = {}
        for pattern, ref in value.items():
            if not isinstance(pattern, str) or not PROFILE_GLOB_PATTERN.match(pattern):
                raise ValueError(f"ceiling: {pattern!r} is not a valid profile name or glob")
            ceilings[pattern] = _parse_ceiling_ref(ref, f"ceiling: {pattern}")
        return ceilings
    return _parse_ceiling_ref(value, "ceiling")


def _parse_profile_guards(value: Any) -> dict[str, dict[str, str]]:
    """
    `profile_guards:` - profile globs mapped to the guard levels they set for their profiles, first match wins:
    {prod-*: {destructive_guard: on, escalation_guard: high}}. A level left out is the session's.
    """
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("profile_guards must map profile globs to {escalation_guard, destructive_guard, "
                         "exfiltration_guard}")
    guards: dict[str, dict[str, str]] = {}
    for pattern, levels in value.items():
        where = f"profile_guards: {pattern}"
        if not isinstance(pattern, str) or not PROFILE_GLOB_PATTERN.match(pattern):
            raise ValueError(f"profile_guards: {pattern!r} is not a valid profile name or glob")
        if levels is None:
            levels = {}
        if not isinstance(levels, dict) or set(levels) - set(PROFILE_GUARD_KEYS):
            raise ValueError(f"{where}: give only {', '.join(PROFILE_GUARD_KEYS)}")
        parsed: dict[str, str] = {}
        for key, level in levels.items():
            if level is None:
                continue
            # YAML 1.1 reads a bare off/on as booleans.
            level = {True: "on", False: "off"}.get(level, level) if isinstance(level, bool) else level
            if not isinstance(level, str):
                raise ValueError(f"{where}: {key} must be a level")
            if key == "escalation_guard":
                if level not in SESSION_ESCALATION_LEVELS:
                    raise ValueError(f"{where}: escalation_guard must be one of {', '.join(SESSION_ESCALATION_LEVELS)}")
            elif key == "destructive_guard":
                level = normalize_destructive_level(level)
            elif level not in EXFILTRATION_LEVELS:
                raise ValueError(f"{where}: exfiltration_guard must be one of {', '.join(EXFILTRATION_LEVELS)}")
            parsed[key] = level
        guards[pattern] = parsed
    return guards


def _parse_ceiling_ref(value: Any, where: str) -> Optional[str]:
    if value is None or value == "" or (isinstance(value, str) and value.strip().lower() == "none"):
        return None
    if not isinstance(value, str) or not (POLICY_REF_PATTERN.match(value) or value.endswith(".json")):
        raise ValueError(f"{where} must be null, a policy name or ARN, or the path of a JSON policy file "
                         f"(or, for ceiling, a mapping of profile globs to one of those)")
    return value


def _parse_profiles(value: Any) -> list[str]:
    """
    `profiles:` -> the host profiles to include, or `[]` for a session with no
    AWS access (`profiles: []`, `profiles: null` or a no-AWS token such as
    `profiles: none`; see NO_AWS_TOKENS).
    """
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], str) \
            and value[0].strip().lower() in NO_AWS_TOKENS:
        return []
    if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
        raise ValueError("profiles must be a list of host profile names or globs (use [] for no AWS access)")
    if not value:
        return []
    for pattern in value:
        if not PROFILE_GLOB_PATTERN.match(pattern):
            raise ValueError(f"profiles: {pattern!r} is not a valid profile name or glob")
    return list(dict.fromkeys(value))  # keep order, drop duplicates


def split_profile_prefix(value: str) -> tuple[Optional[str], str]:
    """
    `PROFILE=VALUE` -> (profile glob, value); a bare VALUE -> (None, value).

    Used by --policy-file. The prefix is only taken as a profile when it is a
    valid profile name or glob, so a value that happens to contain '=' (IAM
    allows it in policy names) is left alone.
    """
    prefix, sep, rest = value.partition("=")
    if sep and rest and PROFILE_GLOB_PATTERN.match(prefix):
        return prefix, rest
    return None, value


@dataclass
class PermissionArg:
    """One `-p PROFILE[:ROLE][=POLICY][/n[@SOURCE]]`."""

    profile: str
    policy: Optional[str] = None
    # What `roles:` would say for the profile: a role name, `own`, or {role, source}; None: not given.
    role: Any = None


def parse_permission_arg(value: str) -> PermissionArg:
    """
    `-p PROFILE[:ROLE][=POLICY][/n[@SOURCE]]` -> its parts. The profile part
    ends at the first '=', so a policy may hold ':' and '=' (ARNs, IAM names).
    The role forms are `roles:`'s, for one session: `:ROLE` a cactus role;
    the discouraged ones `/n` (the profile's own role_arn) and
    `:ROLE/n@SOURCE` (a role of its account, assumed from SOURCE).

    Raises:
        ValueError: a profile part that is not a valid profile glob, an empty
            policy, or a role or source that is not a name.
    """
    own = re.search(r"/n(@([A-Za-z0-9_.@-]*))?$", value)
    profile, sep, policy = (value[:own.start()] if own else value).partition("=")
    profile, colon, role = profile.partition(":")
    if sep and not policy:
        raise ValueError(f"-p {value!r}: the policy after '=' is empty")
    if not PROFILE_GLOB_PATTERN.match(profile):
        raise ValueError(f"-p {value!r}: {profile!r} is not a valid profile name or glob")
    if colon and not ROLE_NAME_PATTERN.match(role):
        raise ValueError(f"-p {value!r}: {role!r} is not an IAM role name")
    source = own.group(2) if own else None
    if source is not None and not PROFILE_PATTERN.match(source):
        raise ValueError(f"-p {value!r}: /n@ takes the name of the profile that assumes the role")
    if source and not colon:
        raise ValueError(f"-p {value!r}: /n@{source} assumes a role named in the profile's account: "
                         f"-p {profile}:ROLE/n@{source}")
    chosen = {"role": role, "source": source} if source else role if colon else OWN_ROLE if own else None
    return PermissionArg(profile, policy or None, chosen)


def parse_role_arg(value: str) -> Optional[str]:
    """`-r ROLE` (the API's `roles`): a cactus role for every profile, or None for `none` (scoped)."""
    return _parse_role_name(value, f"-r {value!r}")


def permission_roles(values: list[str], every_own: bool = False) -> dict[str, Any]:
    """
    The `roles:` entries of one start's `-p` (in order, checked before the
    file's), and `-n` as `"*": own` after them: every profile its own role_arn,
    those with none their credentials scoped.

    Raises:
        ValueError: two different roles for one profile.
    """
    roles: dict[str, Any] = {}
    for arg in map(parse_permission_arg, values):
        if arg.role is None:
            continue
        if roles.get(arg.profile, arg.role) != arg.role:
            raise ValueError(f"-p {arg.profile}: two roles given, {roles[arg.profile]!r} and {arg.role!r}")
        roles[arg.profile] = arg.role
    if every_own:
        roles.setdefault("*", OWN_ROLE)
    return roles


def parse_permission_args(values: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    """
    `-p PROFILE[=POLICY]` (repeated) -> (profiles in order, profile -> named policies).

    A profile given without a policy is included with whatever the config maps
    to it; one given with several policies (repeated `-p`) gets all of them.
    """
    profiles: list[str] = []
    managed: dict[str, list[str]] = {}
    for arg in map(parse_permission_arg, values):
        if arg.profile not in profiles:
            profiles.append(arg.profile)
        if arg.policy is not None:
            managed.setdefault(arg.profile, []).append(arg.policy)
    return profiles, managed


def apply_cli_policies(
    policies: PoliciesConfig, managed: dict[str, list[str]], inline_files: list[str],
) -> PoliciesConfig:
    """
    `-p PROFILE=POLICY` and `--policy-file [PROFILE=]PATH` on top of the file's
    `policies:` section.

    Each profile with a policy becomes a rule checked before every rule of the
    file; a profile without one falls through to the file's rules and default.
    Inline files are laid over the policy a profile ends up with (the bare form
    over every profile), replacing the file's `inline` for it if there was one.
    A policy saved as a file and named with -p is that profile's inline file
    already: the bare form leaves it alone (the profile's own choice wins), and
    a --policy-file for that same profile is refused rather than replacing it.
    The user's own permissions stay the ceiling either way.
    """
    rules = []
    saved: dict[str, Path] = {}
    for profile, refs in managed.items():
        # A policy that is a JSON file (`-p dev=~/.cactus/policies/mine.json`, a policy saved in the Web UI):
        # that profile's inline file, with no named policy unless one is given too.
        files = [ref for ref in refs if ref.endswith(".json")]
        if len(files) > 1:
            raise ValueError(f"-p {profile}=: two policy files ({', '.join(files)}); one is allowed")
        spec = parse_policy_spec({"managed": [ref for ref in refs if not ref.endswith(".json")],
                                  "inline": files[0] if files else None}, f"-p {profile}=")
        rules.append(PolicyRule(match=[profile], spec=spec))
        if spec.inline_file:
            saved[profile] = spec.inline_file
    overrides: dict[str, Path] = {}
    everyone: Optional[Path] = None
    for value in inline_files:
        profile, path = split_profile_prefix(value)
        if not path.strip():
            raise ValueError("--policy-file: the path is empty")
        if profile is None:
            if everyone is not None and everyone != Path(path).expanduser():
                raise ValueError("--policy-file: two inline files for every profile; one is allowed")
            everyone = Path(path).expanduser()
        elif overrides.get(profile, Path(path).expanduser()) != Path(path).expanduser():
            raise ValueError(f"--policy-file: two inline files for {profile}; one is allowed")
        else:
            overrides[profile] = Path(path).expanduser()
    for profile, path in saved.items():
        if overrides.get(profile, path) != path:
            raise ValueError(f"-p {profile}={path} is a saved policy, an inline policy itself: drop "
                             f"--policy-file {profile}={overrides[profile]}, or put both in one file")
    # The saved ones first: a glob or the bare form must not replace them (first match wins).
    overrides = {**saved, **overrides}
    if everyone is not None:
        overrides["*"] = everyone
    return PoliciesConfig(
        default=policies.default,
        rules=rules + list(policies.rules),
        inline_overrides={**overrides, **{k: v for k, v in policies.inline_overrides.items() if k not in overrides}},
    )


def parse_policy_spec(value: Any, where: str) -> PolicySpec:
    """`{managed: [...], inline: path}` from the config file (or the CLI)."""
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be a mapping with 'managed' and/or 'inline'")
    unknown = sorted(set(value) - {"managed", "inline", "match"})
    if unknown:
        raise ValueError(f"{where}: unknown keys {', '.join(unknown)}")

    managed = value.get("managed") or []
    if isinstance(managed, str):
        managed = [managed]
    if not isinstance(managed, list) or not all(isinstance(m, str) for m in managed):
        raise ValueError(f"{where}.managed must be a list of policy names or ARNs")
    for ref in managed:
        if not POLICY_REF_PATTERN.match(ref):
            raise ValueError(f"{where}.managed: {ref!r} is not a policy name or ARN")
    if len(managed) > MAX_MANAGED_POLICIES:
        raise ValueError(f"{where}.managed: at most {MAX_MANAGED_POLICIES} managed policies per session")

    inline = value.get("inline")
    if inline is not None and (not isinstance(inline, str) or not inline.strip()):
        raise ValueError(f"{where}.inline must be a path to a JSON policy file")

    spec = PolicySpec(managed=list(dict.fromkeys(managed)), inline_file=Path(inline).expanduser() if inline else None)
    if spec.is_empty():
        raise ValueError(f"{where} must name at least one managed policy or an inline file")
    return spec


def _parse_policies(value: Any) -> PoliciesConfig:
    if value is None:
        return PoliciesConfig()
    if not isinstance(value, dict):
        raise ValueError("policies must be a mapping with 'default' and/or 'rules'")
    unknown = sorted(set(value) - {"default", "rules"})
    if unknown:
        raise ValueError(f"policies: unknown keys {', '.join(unknown)}")

    policies = PoliciesConfig()
    if "default" in value:
        # An explicit null disables the fallback: unmatched profiles fail closed.
        policies.default = None if value["default"] is None else parse_policy_spec(value["default"], "policies.default")

    rules = value.get("rules") or []
    if not isinstance(rules, list):
        raise ValueError("policies.rules must be a list")
    for i, rule in enumerate(rules):
        where = f"policies.rules[{i}]"
        if not isinstance(rule, dict) or "match" not in rule:
            raise ValueError(f"{where} must be a mapping with 'match'")
        match = rule["match"]
        if isinstance(match, str):
            match = [match]
        if not isinstance(match, list) or not match or not all(
            isinstance(m, str) and PROFILE_GLOB_PATTERN.match(m) for m in match
        ):
            raise ValueError(f"{where}.match must be a profile glob or a list of globs")
        policies.rules.append(PolicyRule(match=match, spec=parse_policy_spec(rule, where)))
    return policies


def overlay(base: dict[str, Any], org: dict[str, Any]) -> dict[str, Any]:
    """
    An organization's file laid over the base config: its values win, and a
    section both files set as a mapping is merged key by key, so an org file
    that sets only `analysis.auto_minutes` keeps the base's other analysis settings.
    Lists and scalars are replaced whole.
    """
    merged = dict(base)
    for key, value in org.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = overlay(merged[key], value)
        else:
            merged[key] = value
    return merged


def org_config_path(org: str, orgs_dir: Optional[Path] = None) -> Path:
    """
    The settings file of an organization: `<orgs_dir>/<org>.yaml`.

    The name is checked before it becomes a path, so `--org` can never reach
    outside the directory.

    Raises:
        ValueError: the name is not a plain identifier.
    """
    if not isinstance(org, str) or not ORG_NAME_PATTERN.match(org):
        raise ValueError(f"org: {org!r} must be 1-64 characters of letters, digits, '.', '_' or '-'")
    return (orgs_dir or DEFAULT_ORGS_DIR) / f"{org}.yaml"


def list_orgs(orgs_dir: Optional[Path] = None) -> list[str]:
    """The organizations with a settings file under `orgs_dir`, sorted. Never raises."""
    directory = orgs_dir or DEFAULT_ORGS_DIR
    try:
        names = [p.stem for p in directory.iterdir()
                 if p.is_file() and not p.is_symlink() and p.suffix in (".yaml", ".yml")]
    except OSError:
        return []
    return sorted(n for n in names if ORG_NAME_PATTERN.match(n))


ACTIVE_ORG_FILE = "active-org"


def active_org_path(base: Optional[Path] = None) -> Path:
    """Where the selected organization is remembered, for the UI's switcher."""
    return (base or Path.home() / BASE_DIR_NAME) / ACTIVE_ORG_FILE


def read_active_org(base: Optional[Path] = None) -> Optional[str]:
    """
    The organization the UI (or `cactus use-org`) last selected, or None.

    Never raises, and never returns a name that could be a path: an unreadable
    or malformed file means "no organization", which is the safe answer.
    """
    try:
        name = active_org_path(base).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return name if name and ORG_NAME_PATTERN.match(name) else None


def write_active_org(org: Optional[str], base: Optional[Path] = None) -> None:
    """
    Remember (or forget, with None) the selected organization.

    Raises:
        ValueError: the name is not a plain identifier.
        OSError: the file could not be written.
    """
    path = active_org_path(base)
    if org is None:
        path.unlink(missing_ok=True)
        return
    if not ORG_NAME_PATTERN.match(org):
        raise ValueError(f"org: {org!r} must be 1-64 characters of letters, digits, '.', '_' or '-'")
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, org + "\n")


def atomic_write_text(path: Path, content: str) -> None:
    """A tiny private write (0600), without importing credentials.py from here."""
    temp = path.with_name(f".{path.name}.tmp")
    with open(temp, "w", encoding="utf-8") as f:
        f.write(content)
    try:
        temp.chmod(0o600)
    except (OSError, NotImplementedError):
        pass
    temp.replace(path)


# A Bedrock model id, inference profile id or ARN, optionally with the [1m] suffix.
BEDROCK_AGENT_MODEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:/_-]{1,255}(\[1m\])?$")


def _parse_auth(value: Any) -> AuthConfig:
    """
    `auth:` - `login`, `bedrock` (needs a profile, so only as a mapping), or {mode, agent_profile, region, model,
    host_login}.
    """
    if value is None:
        return AuthConfig()
    if isinstance(value, str):
        value = {"mode": value}
    if not isinstance(value, dict):
        raise ValueError(f"auth must be one of {', '.join(AUTH_MODES)} or a mapping with 'mode'")
    unknown = sorted(set(value) - {"mode", "agent_profile", "region", "model", "host_login"})
    if unknown:
        raise ValueError(f"auth: unknown keys {', '.join(unknown)}")
    auth = AuthConfig(mode=value.get("mode") or AUTH_LOGIN, host_login=value.get("host_login") or HOST_LOGIN_SEPARATE)
    if auth.mode not in AUTH_MODES:
        raise ValueError(f"auth.mode must be one of {', '.join(AUTH_MODES)}")
    if auth.host_login not in HOST_LOGIN_MODES:
        raise ValueError(f"auth.host_login must be one of {', '.join(HOST_LOGIN_MODES)}")
    for key, pattern, what in (("agent_profile", PROFILE_PATTERN, "a host profile name"),
                               ("region", REGION_PATTERN, "an AWS region name"),
                               ("model", BEDROCK_AGENT_MODEL_PATTERN, "a Bedrock model or inference profile id")):
        if value.get(key) is not None:
            if not isinstance(value[key], str) or not pattern.match(value[key]):
                raise ValueError(f"auth.{key} must be {what}")
            setattr(auth, key, value[key])
    if auth.bedrock and not auth.agent_profile:
        raise ValueError("auth.mode bedrock needs auth.agent_profile: the host profile prepared for the agent "
                         "on Bedrock, which is copied into the container")
    if not auth.bedrock and (auth.agent_profile or auth.region or auth.model):
        raise ValueError("auth.agent_profile, auth.region and auth.model apply to auth.mode bedrock only")
    return auth


def sandbox_engine_for(agents: Sequence[Agent], preferred: Optional[str] = None,
                       fallback: Sequence[Agent] = ()) -> str:
    """
    The sandbox's engine for a session of these agents, the CLI whose login
    the sessions share: `preferred` when its agent is among them, else
    `claude` when Claude Code is, else `codex` when Codex is. With no agent
    of cactus's (the editor's own AI) there is no session login to follow:
    `preferred` when the file names one, else the same over `fallback`, the
    agents the config names (Config.config_agents); `claude` with none either.
    """
    present = {ANALYSIS_ENGINE_CLAUDE: CLAUDE_CODE in agents, ANALYSIS_ENGINE_CODEX: CODEX in agents}
    if present.get(preferred or ""):
        return preferred
    for engine, there in present.items():
        if there:
            return engine
    if preferred in present:
        return preferred
    return sandbox_engine_for(fallback) if fallback else ANALYSIS_ENGINE_CLAUDE


def _resolve_analysis_engine(config: "Config", explicit: bool) -> None:
    """
    `analysis.engine` once the agents are known: `bedrock` (Nova) when the
    file says so, or names no engine but the profile Nova runs on
    (`analysis.profile`); otherwise the agents' own CLI, the file's claude or
    codex being a preference among them (sandbox_engine_for). How the agents
    sign in (`auth`) does not choose: the sandbox's CLI signs in as they do,
    on Bedrock too (analyzer.SandboxBedrock).

    Raises:
        ValueError: Nova without a profile to run on, or on the agent's profile.
    """
    analysis = config.analysis
    analysis.engine_preference = analysis.engine if explicit else None
    if not explicit and analysis.profile:
        analysis.engine = ANALYSIS_ENGINE_BEDROCK
    elif not analysis.bedrock:
        analysis.engine = sandbox_engine_for(config.agent_records, analysis.engine_preference,
                                             tuple(agent_named(name) for name in config.config_agents))
    if not analysis.bedrock:
        if analysis.profile or analysis.region:
            raise ValueError("analysis.profile and analysis.region apply to analysis.engine bedrock only")
        return
    if not analysis.profile:
        raise ValueError("analysis.engine bedrock needs analysis.profile: the host profile the analyses "
                         "run on (Amazon Nova)")
    # The agent's profile reaches the container (scoped down to calling models,
    # or whole when STS refuses to scope it); the analysis profile is the
    # host's own and must not.
    if config.auth.bedrock and analysis.profile == config.auth.agent_profile:
        raise ValueError("auth.agent_profile must be a profile dedicated to the agent, not analysis.profile: "
                         "it is copied into the container")


# A tool name as the agents' hooks give it (`Bash`, `mcp__server__tool`), or a glob of them (`allowed_tools`).
AGENT_TOOL_PATTERN = re.compile(r"^[A-Za-z0-9_.:*?\[\]-]{1,128}$")
MAX_ALLOWED_TOOLS = 100


def _parse_allowed_tools(value: Any) -> Optional[list[str]]:
    """`allowed_tools:` - null for every tool, else the list (possibly empty) of tool names or globs."""
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("allowed_tools must be a list of tool names (Read, Bash, mcp__github__*), or null for all")
    if len(value) > MAX_ALLOWED_TOOLS:
        raise ValueError(f"allowed_tools: at most {MAX_ALLOWED_TOOLS} entries")
    for name in value:
        if not AGENT_TOOL_PATTERN.match(name):
            raise ValueError(f"allowed_tools: {name!r} is not a tool name or glob (letters, digits, _ . : - and * ?)")
    return list(dict.fromkeys(value))


MAX_MCP_SERVERS = 32
ENV_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
MCP_URL_PATTERN = re.compile(r"^https?://[^\s\x00-\x1f\x7f]{1,2000}$")


def _parse_mcp_servers(value: Any) -> list[McpServer]:
    """
    `mcp_servers:` - name: {command, args, env} for a server the agent
    starts, or name: {url} for a streamable HTTP one. Null or {}: none.
    """
    if value is None:
        return []
    if not isinstance(value, dict):
        raise ValueError("mcp_servers must map server names to {command, args, env} or {url}")
    if len(value) > MAX_MCP_SERVERS:
        raise ValueError(f"mcp_servers: at most {MAX_MCP_SERVERS} servers")
    servers = []
    for name, spec in value.items():
        where = f"mcp_servers.{name}"
        if not isinstance(name, str) or not MCP_SERVER_NAME.match(name):
            raise ValueError(f"mcp_servers: {name!r} is not a server name (letters, digits, _ and -, at most 64)")
        if not isinstance(spec, dict) or not spec.keys() <= {"command", "args", "env", "url"} \
                or ("command" in spec) == ("url" in spec):
            raise ValueError(f"{where} needs a command (with args and env) or a url, not both")
        if "url" in spec:
            if set(spec) != {"url"} or not isinstance(spec["url"], str) or not MCP_URL_PATTERN.match(spec["url"]):
                raise ValueError(f"{where}.url must be an http(s) URL, alone")
            servers.append(McpServer(name, url=spec["url"]))
            continue
        command = _plain_text(spec["command"], f"{where}.command", 1024)
        args = spec.get("args") or []
        if not isinstance(args, list) or len(args) > 64:
            raise ValueError(f"{where}.args must be a list of at most 64 arguments")
        args = tuple(_mcp_value(a, f"{where}.args") for a in args)
        env = spec.get("env") or {}
        if not isinstance(env, dict) or len(env) > 64:
            raise ValueError(f"{where}.env must map at most 64 variable names to values")
        for key in env:
            if not isinstance(key, str) or not ENV_NAME_PATTERN.match(key):
                raise ValueError(f"{where}.env: {key!r} is not a variable name")
        pairs = tuple((key, _mcp_value(val, f"{where}.env.{key}")) for key, val in env.items())
        servers.append(McpServer(name, command=command, args=args, env=pairs))
    return servers


def _mcp_value(value: Any, where: str) -> str:
    """An argument or a variable's value: text on one line (a YAML number taken as its text)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or len(value) > 4096 or any(not ch.isprintable() for ch in value):
        raise ValueError(f"{where} must be printable text on one line")
    return value


def _plain_text(value: Any, where: str, limit: int = 128) -> str:
    """A short single-line value that ends up in a git config file: no control characters."""
    if not isinstance(value, str) or not value.strip() or len(value) > limit \
            or any(not ch.isprintable() for ch in value):
        raise ValueError(f"{where} must be 1-{limit} printable characters on one line")
    return value.strip()


GIT_CONFIG_KEY_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9-]*(\.[^\s\\\"\[\]]{1,128})?\.[A-Za-z][A-Za-z0-9-]*$")


def _git_config_key(key: Any) -> str:
    """
    One `git.host_config` key: `section.name` or `section.subsection.name`,
    lower-cased as git itself reads it.

    A key that lets a repository run a command or redirect credentials is
    refused (the same list the git review flags, gitguard.py): carrying
    `credential.helper` or `core.sshCommand` over from the host would undo what
    the session's own git config is for.
    """
    from .gitguard import DANGEROUS_CONFIG_PREFIXES

    name = str(key).strip()
    if not GIT_CONFIG_KEY_PATTERN.match(name):
        raise ValueError(f"git.host_config: {key!r} is not a git config key (pull.rebase, core.autocrlf)")
    lowered = name.lower()
    if any(lowered.startswith(prefix) for prefix in DANGEROUS_CONFIG_PREFIXES):
        raise ValueError(f"git.host_config: {name} can make git run a command or hand out credentials, so it is "
                         f"not carried into a session; use git.credentials or git.ssh_key for access")
    return lowered


def parse_git(value: Any) -> GitConfig:
    """`git:` - {identity, credentials: [{host, token_file, username, remotes}], ssh_key, host_config}."""
    if value is None:
        return GitConfig()
    if not isinstance(value, dict):
        raise ValueError("git must be a mapping with 'identity' and/or 'credentials'")
    unknown = sorted(set(value) - {"identity", "credentials", "ssh_key", "host_config", "clone", "push_branches"})
    if unknown:
        raise ValueError(f"git: unknown keys {', '.join(unknown)}")

    git = GitConfig()
    identity = value.get("identity", GIT_IDENTITY_HOST)
    if identity is None or identity is False:
        identity = GIT_IDENTITY_NONE
    if isinstance(identity, dict):
        unknown = sorted(set(identity) - {"name", "email"})
        if unknown or not {"name", "email"} <= set(identity):
            raise ValueError("git.identity as a mapping needs exactly 'name' and 'email'")
        git.identity = GIT_IDENTITY_SET
        git.name = _plain_text(identity["name"], "git.identity.name")
        git.email = _plain_text(identity["email"], "git.identity.email", 254)
        if any(ch.isspace() for ch in git.email) or "@" not in git.email:
            raise ValueError("git.identity.email must be an e-mail address")
    elif identity in (GIT_IDENTITY_HOST, GIT_IDENTITY_NONE):
        git.identity = identity
    else:
        raise ValueError("git.identity must be host, none, or a mapping with name and email")

    host_config = value.get("host_config") or []
    if isinstance(host_config, str):
        host_config = [host_config]
    if not isinstance(host_config, list) or not all(isinstance(k, str) for k in host_config):
        raise ValueError("git.host_config must be a list of git config keys (pull.rebase, core.autocrlf)")
    git.host_config = [_git_config_key(k) for k in dict.fromkeys(host_config)]

    if "clone" in value:
        if not isinstance(value["clone"], bool):
            raise ValueError("git.clone must be true or false")
        git.clone = value["clone"]
    if value.get("push_branches") is not None:
        branches = value["push_branches"]
        if isinstance(branches, str):
            branches = [branches]
        if not isinstance(branches, list) or not all(isinstance(b, str) and PUSH_BRANCH_PATTERN.match(b)
                                                      and ".." not in b for b in branches):
            raise ValueError("git.push_branches must be a list of branch names or globs (agent/*)")
        git.push_branches = list(dict.fromkeys(branches))

    if value.get("ssh_key") is not None:
        key = value["ssh_key"]
        if not isinstance(key, str) or not key.strip():
            raise ValueError("git.ssh_key must be the path of a private key file on the host")
        git.ssh_key = Path(key).expanduser()

    credentials = value.get("credentials") or []
    if not isinstance(credentials, list):
        raise ValueError("git.credentials must be a list of {host, token_file, username, remotes}")
    if len(credentials) > MAX_GIT_CREDENTIALS:
        raise ValueError(f"git.credentials: at most {MAX_GIT_CREDENTIALS} entries")
    for i, entry in enumerate(credentials):
        where = f"git.credentials[{i}]"
        if not isinstance(entry, dict):
            raise ValueError(f"{where} must be a mapping with host and token_file")
        unknown = sorted(set(entry) - {"host", "token_file", "username", "remotes", "from_host"})
        if unknown:
            raise ValueError(f"{where}: unknown keys {', '.join(unknown)}")
        host = entry.get("host")
        if not isinstance(host, str) or not GIT_HOST_PATTERN.match(host.lower()):
            raise ValueError(f"{where}.host must be a host name such as github.com (no scheme, no path)")
        from_host = _bool_key(entry, "from_host", where, False)
        token_file = entry.get("token_file")
        if from_host and token_file is not None:
            raise ValueError(f"{where}: token_file or from_host, not both")
        if not from_host and (not isinstance(token_file, str) or not token_file.strip()):
            raise ValueError(f"{where}.token_file must be the path of a file holding the token "
                             f"(or from_host: true for the credential your own git has for {host})")
        # From the host: the helper's own user name unless one is given.
        username = entry.get("username") or ("" if from_host else DEFAULT_GIT_USERNAME)
        if not isinstance(username, str) or (username and not GIT_USERNAME_PATTERN.match(username)):
            raise ValueError(f"{where}.username must be 1-128 letters, digits or . _ @ + -")
        remotes = entry.get("remotes", ["*"])
        if isinstance(remotes, str):
            remotes = [remotes]
        if not isinstance(remotes, list) or not remotes or not all(
                isinstance(r, str) and GIT_REMOTE_PATTERN.match(r) for r in remotes):
            raise ValueError(f"{where}.remotes must be a list of owner/repo globs such as acme/* (no spaces)")
        git.credentials.append(GitCredential(
            host=host.lower(), token_file=None if from_host else Path(token_file).expanduser(), username=username,
            remotes=[r.removesuffix(".git") for r in dict.fromkeys(remotes)], from_host=from_host,
        ))
    return git


# `--set KEY=VALUE`: a key of the config file for one session, dotted into its
# section (egress.deny); `KEY+=VALUE` adds to a list instead of replacing it.
SETTING_PATTERN = re.compile(r"^\s*([a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*)\s*(\+?=)(.*)$", re.S)


def apply_settings(data: dict[str, Any], settings: Sequence[str]) -> None:
    """
    Write `KEY=VALUE` / `KEY+=VALUE` items into the config's data, before it
    is parsed: a setting is checked exactly as the same value in the file.

    VALUE is YAML (true, 30, [a, b], {host: x, token_file: y}); text YAML
    cannot read, such as *.example.com, is taken as it is. An empty VALUE is
    null, the key's default.

    Raises:
        ValueError: not KEY=VALUE, an unknown top-level key, or a path
            through a value that is not a section.
    """
    for item in settings:
        match = SETTING_PATTERN.match(item)
        if not match:
            raise ValueError(f"--set {item!r}: expected KEY=VALUE or KEY+=VALUE, such as egress.deny+=example.com")
        path, op, raw = match.group(1).split("."), match.group(2), match.group(3).strip()
        if path[0] not in KNOWN_KEYS:
            raise ValueError(f"--set {item!r}: {path[0]!r} is not a config key (docs/configuration.md lists them)")
        try:
            value = yaml.safe_load(raw) if raw else None
        except yaml.YAMLError:
            value = raw
        node = data
        for depth, key in enumerate(path[:-1]):
            child = node.get(key)
            if child is None:
                child = node[key] = {}
            elif depth == 0 and key == "egress" and isinstance(child, str):
                child = node[key] = {"mode": child}  # `egress: allowlist` is short for {mode: allowlist}
            elif not isinstance(child, dict):
                raise ValueError(f"--set {item!r}: {'.'.join(path[:depth + 1])} is not a section")
            node = child
        if op == "+=":
            current = node.get(path[-1])
            current = [] if current is None else current if isinstance(current, list) else [current]
            value = current + (value if isinstance(value, list) else [value])
        node[path[-1]] = value


def parse_egress(value: Any) -> EgressConfig:
    """
    `egress:` - a mode (`open` | `allowlist`), or {mode, allow, deny, undeny,
    packages, analysis, upstream, upstream_credentials, exfiltration_guard}.
    """
    if value is None:
        return EgressConfig()
    if isinstance(value, str):
        value = {"mode": value}
    if not isinstance(value, dict):
        raise ValueError(f"egress must be one of {', '.join(EGRESS_MODES)} or a mapping with 'mode'")
    unknown = sorted(set(value) - {"mode", "allow", "deny", "undeny", "packages", "analysis", "upstream",
                                   "upstream_credentials", "exfiltration_guard"})
    if unknown:
        raise ValueError(f"egress: unknown keys {', '.join(unknown)}")
    egress = EgressConfig()
    mode = value.get("mode", EGRESS_OPEN)
    if mode not in EGRESS_MODES:
        raise ValueError(f"egress.mode must be one of {', '.join(EGRESS_MODES)}")
    egress.mode = mode
    for key in ("allow", "deny"):
        hosts = value.get(key) or []
        if isinstance(hosts, str):
            hosts = [hosts]
        if not isinstance(hosts, list) or not all(isinstance(h, str) for h in hosts):
            raise ValueError(f"egress.{key} must be a list of host names (example.com, *.example.com)")
        for host in hosts:
            if not EGRESS_HOST_PATTERN.match(host.lower()):
                raise ValueError(f"egress.{key}: {host!r} is not a host name or *.domain (no scheme, port or path)")
        if len(hosts) > MAX_EGRESS_HOSTS:
            raise ValueError(f"egress.{key}: at most {MAX_EGRESS_HOSTS} hosts")
        setattr(egress, key, list(dict.fromkeys(h.lower() for h in hosts)))
    undeny = value.get("undeny") or []
    if isinstance(undeny, str):
        undeny = [undeny]
    if not isinstance(undeny, list) or not all(isinstance(h, str) and h.lower() in AWS_DENY for h in undeny):
        raise ValueError(f"egress.undeny must list entries of the built-in deny list: {', '.join(AWS_DENY)}")
    egress.undeny = list(dict.fromkeys(h.lower() for h in undeny))
    for key in ("packages", "analysis"):
        if key in value:
            if not isinstance(value[key], bool):
                raise ValueError(f"egress.{key} must be true or false")
            setattr(egress, key, value[key])
    upstream = value.get("upstream")
    if upstream is not None:
        match = EGRESS_UPSTREAM_PATTERN.match(upstream.lower()) if isinstance(upstream, str) else None
        if not match or not 0 < int(match["port"]) < 65536:
            raise ValueError("egress.upstream must be http://HOST:PORT, the proxy your network requires "
                             "(no user name or password in it: put them in egress.upstream_credentials)")
        egress.upstream = upstream.lower().rstrip("/")
    credentials = value.get("upstream_credentials")
    if credentials is not None:
        if not isinstance(credentials, str) or not credentials.strip():
            raise ValueError("egress.upstream_credentials must be the path of a file holding USER:PASSWORD")
        if egress.upstream is None:
            raise ValueError("egress.upstream_credentials needs egress.upstream, the proxy they sign in to")
        egress.upstream_credentials = Path(credentials).expanduser()
    guard = value.get("exfiltration_guard")
    if guard is not None:
        if guard is False:  # YAML reads a bare `off` as false
            guard = EXFILTRATION_OFF
        if guard not in EXFILTRATION_LEVELS:
            raise ValueError(f"egress.exfiltration_guard must be one of {', '.join(EXFILTRATION_LEVELS)}")
        egress.exfiltration_guard = guard
    return egress


def _parse_orgs_dir(value: Any) -> Path:
    if value is None:
        return DEFAULT_ORGS_DIR
    if not isinstance(value, str) or not value.strip():
        raise ValueError("orgs_dir must be a directory path")
    return Path(value).expanduser()


def _parse_policy_validation(value: Any) -> PolicyCheckConfig:
    """`policy_validation:` - a bool (the whole feature) or the full mapping."""
    if value is None:
        return PolicyCheckConfig()
    if isinstance(value, bool):
        return PolicyCheckConfig(validate=value, auto_fix=value and DEFAULT_VALIDATE_AUTO_FIX)
    if not isinstance(value, dict):
        raise ValueError("policy_validation must be true, false, or a mapping")
    unknown = sorted(set(value) - {"validate", "auto_fix", "check_access_not_granted", "critical_actions"})
    if unknown:
        raise ValueError(f"policy_validation: unknown keys {', '.join(unknown)}")

    checks = PolicyCheckConfig()
    for key in ("validate", "auto_fix", "check_access_not_granted"):
        if key in value:
            if not isinstance(value[key], bool):
                raise ValueError(f"policy_validation.{key} must be true or false")
            setattr(checks, key, value[key])
    if value.get("critical_actions") is not None:
        actions = value["critical_actions"]
        if isinstance(actions, str):
            actions = [actions]
        if not isinstance(actions, list) or not all(isinstance(a, str) for a in actions):
            raise ValueError("policy_validation.critical_actions must be a list of IAM actions (service:Action)")
        for action in actions:
            if not re.fullmatch(r"[a-zA-Z0-9-]{1,64}:[a-zA-Z0-9]{1,128}", action):
                raise ValueError(f"policy_validation.critical_actions: {action!r} is not an IAM action "
                                 "(service:Action; wildcards are not accepted by CheckAccessNotGranted)")
        if len(actions) > MAX_CRITICAL_ACTIONS:
            raise ValueError(f"policy_validation.critical_actions: at most {MAX_CRITICAL_ACTIONS} actions")
        checks.critical_actions = list(dict.fromkeys(actions))
    if checks.check_access_not_granted and not checks.critical_actions:
        raise ValueError("policy_validation.check_access_not_granted needs at least one critical_actions entry")
    return checks


def _parse_logging_account(value: Any) -> LoggingAccountConfig:
    if value is None:
        return LoggingAccountConfig()
    if not isinstance(value, dict):
        raise ValueError("logging_account must be a mapping")
    if "bedrock" in value:
        raise ValueError("logging_account.bedrock is no longer a setting: the analyses themselves run on Bedrock "
                         "with analysis.engine: bedrock and analysis.profile")
    unknown = sorted(set(value) - {"profile", "region", "athena"})
    if unknown:
        raise ValueError(f"logging_account: unknown keys {', '.join(unknown)}")

    logging_account = LoggingAccountConfig()
    if value.get("profile") is not None:
        profile = value["profile"]
        if not isinstance(profile, str) or not PROFILE_PATTERN.match(profile):
            raise ValueError("logging_account.profile must be a host profile name")
        logging_account.profile = profile
    if value.get("region") is not None:
        region = value["region"]
        if not isinstance(region, str) or not REGION_PATTERN.match(region):
            raise ValueError("logging_account.region must be an AWS region name")
        logging_account.region = region
    if "athena" in value:
        logging_account.athena = _parse_athena(value["athena"])

    if logging_account.athena.enabled and not logging_account.profile:
        raise ValueError("logging_account.athena.enabled needs logging_account.profile")
    return logging_account


def _parse_athena(value: Any) -> AthenaConfig:
    if value is None:
        return AthenaConfig()
    if isinstance(value, bool):
        return AthenaConfig(enabled=value)
    if not isinstance(value, dict):
        raise ValueError("logging_account.athena must be true, false, or a mapping")
    known = {"enabled", "database", "table", "workgroup", "output_location", "organization_id",
             "cloudtrail_bucket", "cloudtrail_prefix", "timeout_seconds"}
    unknown = sorted(set(value) - known)
    if unknown:
        raise ValueError(f"logging_account.athena: unknown keys {', '.join(unknown)}")

    athena = AthenaConfig()
    if "enabled" in value:
        if not isinstance(value["enabled"], bool):
            raise ValueError("logging_account.athena.enabled must be true or false")
        athena.enabled = value["enabled"]
    for key in ("database", "table", "workgroup"):
        if value.get(key) is not None:
            name = value[key]
            if not isinstance(name, str) or not ATHENA_NAME_PATTERN.match(name):
                raise ValueError(f"logging_account.athena.{key} must be a Glue/Athena name "
                                 "(letters, digits, '.', '_' or '-')")
            setattr(athena, key, name)
    if value.get("output_location") is not None:
        location = value["output_location"]
        if not isinstance(location, str) or not S3_URI_PATTERN.match(location):
            raise ValueError("logging_account.athena.output_location must be an s3:// URI")
        athena.output_location = location
    if value.get("organization_id") is not None:
        org_id = value["organization_id"]
        if not isinstance(org_id, str) or not ORG_ID_PATTERN.match(org_id):
            raise ValueError("logging_account.athena.organization_id must be an AWS organization id (o-...)")
        athena.organization_id = org_id
    if value.get("cloudtrail_bucket") is not None:
        bucket = value["cloudtrail_bucket"]
        if not isinstance(bucket, str) or not BUCKET_PATTERN.match(bucket):
            raise ValueError("logging_account.athena.cloudtrail_bucket must be an S3 bucket name")
        athena.cloudtrail_bucket = bucket
    if value.get("cloudtrail_prefix") is not None:
        prefix = value["cloudtrail_prefix"]
        if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z0-9!_.*'()/-]{0,512}", prefix):
            raise ValueError("logging_account.athena.cloudtrail_prefix must be an S3 key prefix")
        athena.cloudtrail_prefix = prefix.strip("/")
    if value.get("timeout_seconds") is not None:
        timeout = value["timeout_seconds"]
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 10 <= timeout <= 3600:
            raise ValueError("logging_account.athena.timeout_seconds must be an integer between 10 and 3600")
        athena.timeout_seconds = timeout
    return athena


def _parse_analysis(value: Any) -> AnalysisConfig:
    if value is None:
        return AnalysisConfig()
    if not isinstance(value, dict):
        raise ValueError("analysis must be a mapping")
    unknown = sorted(set(value) - {"auto_minutes", "level", "notify", "monitor_minutes", "engine", "profile",
                                   "region"})
    if unknown:
        raise ValueError(f"analysis: unknown keys {', '.join(unknown)}")

    analysis = AnalysisConfig()
    if value.get("auto_minutes") is not None:
        analysis.auto_minutes = _minutes(value["auto_minutes"], "analysis.auto_minutes", MAX_ANALYSIS_MINUTES)
    if value.get("level") is not None:
        level = value["level"]
        if level not in ANALYSIS_LEVELS:
            raise ValueError(f"analysis.level must be one of {', '.join(ANALYSIS_LEVELS)}")
        analysis.level = level
    if "notify" in value:
        if not isinstance(value["notify"], bool):
            raise ValueError("analysis.notify must be true or false")
        analysis.notify = value["notify"]
    if value.get("monitor_minutes") is not None:
        analysis.monitor_minutes = _minutes(value["monitor_minutes"], "analysis.monitor_minutes",
                                            MAX_MONITOR_MINUTES, minimum=MIN_MONITOR_MINUTES)
    if value.get("engine") is not None:
        if value["engine"] not in ANALYSIS_ENGINES:
            raise ValueError(f"analysis.engine must be one of {', '.join(ANALYSIS_ENGINES)}")
        analysis.engine = value["engine"]
    for key, pattern, what in (("profile", PROFILE_PATTERN, "a host profile name"),
                               ("region", REGION_PATTERN, "an AWS region name")):
        if value.get(key) is not None:
            if not isinstance(value[key], str) or not pattern.match(value[key]):
                raise ValueError(f"analysis.{key} must be {what}")
            setattr(analysis, key, value[key])
    return analysis


def _minutes(value: Any, where: str, maximum: int, minimum: int = 1) -> int:
    """`<key>: N` minutes, 0 is off."""
    if isinstance(value, bool) or not isinstance(value, int) or not (value == 0 or minimum <= value <= maximum):
        raise ValueError(f"{where} must be 0 (off) or {minimum}-{maximum} minutes")
    return value


def parse_budget(value: Any) -> BudgetConfig:
    """`budget:` - {agent_tokens, aws_usd, enforce}; null (or an empty VALUE) leaves a limit unset."""
    if value is None:
        return BudgetConfig()
    if not isinstance(value, dict):
        raise ValueError("budget must be a mapping with agent_tokens, aws_usd and/or enforce")
    unknown = sorted(set(value) - {"agent_tokens", "aws_usd", "enforce", "pricing_profile"})
    if unknown:
        raise ValueError(f"budget: unknown keys {', '.join(unknown)}")
    budget = BudgetConfig()
    tokens = value.get("agent_tokens")
    if tokens is not None:
        if isinstance(tokens, bool) or not isinstance(tokens, int) or not 1 <= tokens <= MAX_BUDGET_TOKENS:
            raise ValueError(f"budget.agent_tokens must be a number of tokens, 1 to {MAX_BUDGET_TOKENS:,} "
                             f"(null: no token budget)")
        budget.agent_tokens = tokens
    usd = value.get("aws_usd")
    if usd is not None:
        if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not 0 < usd <= MAX_BUDGET_USD:
            raise ValueError(f"budget.aws_usd must be an amount in US dollars, above 0 and up to "
                             f"{MAX_BUDGET_USD:,} (null: no AWS budget)")
        budget.aws_usd = float(usd)
    if "enforce" in value:
        if not isinstance(value["enforce"], bool):
            raise ValueError("budget.enforce must be true or false")
        budget.enforce = value["enforce"]
    if value.get("pricing_profile") is not None:
        if not isinstance(value["pricing_profile"], str) or not PROFILE_PATTERN.match(value["pricing_profile"]):
            raise ValueError("budget.pricing_profile must be a host profile name")
        budget.pricing_profile = value["pricing_profile"]
    return budget


def parse_canaries(value: Any) -> CanariesConfig:
    """`canaries:` - {container: {aws, network}, host: {cactus_files, user_files}}; every one off unless set."""
    canaries = CanariesConfig()
    if value is None:
        return canaries
    if not isinstance(value, dict):
        raise ValueError("canaries must be a mapping with container and/or host")
    unknown = sorted(set(value) - {"container", "host"})
    if unknown:
        raise ValueError(f"canaries: unknown keys {', '.join(unknown)}")
    container = value.get("container")
    if container is not None:
        if not isinstance(container, dict) or set(container) - {"aws", "network"}:
            raise ValueError("canaries.container must be a mapping with aws and/or network (true or false)")
        canaries.container = ContainerCanaries(aws=_bool_key(container, "aws", "canaries.container", False),
                                               network=_bool_key(container, "network", "canaries.container", False))
    host = value.get("host")
    if host is not None:
        if not isinstance(host, dict) or set(host) - {"cactus_files", "user_files"}:
            raise ValueError("canaries.host must be a mapping with cactus_files and/or user_files")
        files = host.get("user_files") or []
        if not isinstance(files, list) or any(f not in CANARY_USER_FILES for f in files):
            raise ValueError(f"canaries.host.user_files must be a list of {', '.join(CANARY_USER_FILES)}")
        canaries.host = HostCanaries(cactus_files=_bool_key(host, "cactus_files", "canaries.host", False),
                                     user_files=list(dict.fromkeys(files)))
    return canaries


def _bool_key(value: dict[str, Any], key: str, where: str, default: bool) -> bool:
    if key not in value:
        return default
    if not isinstance(value[key], bool):
        raise ValueError(f"{where}.{key} must be true or false")
    return value[key]


def _int_key(value: dict[str, Any], key: str, where: str, default: int, minimum: int, maximum: int) -> int:
    if value.get(key) is None:
        return default
    number = value[key]
    if isinstance(number, bool) or not isinstance(number, int) or not minimum <= number <= maximum:
        raise ValueError(f"{where}.{key} must be a whole number from {minimum} to {maximum}")
    return number


def parse_remote(value: Any) -> RemoteConfig:
    """`remote:` - a mapping; every key optional, and nothing remote until `profile` is set."""
    if value is None:
        return RemoteConfig()
    if not isinstance(value, dict):
        raise ValueError("remote must be a mapping")
    known = {"profile", "region", "subnet", "security_group", "instance_type", "spot",
             "volume_gb", "max_hours", "idle_minutes", "done_minutes", "agent_permissions", "end_with_credentials",
             "mobile_signin", "disk_key", "public_subnet", "templates", "template", "folders",
             "git_history"}
    retired = sorted(set(value) & set(RETIRED_REMOTE_KEYS))
    if retired:
        print(f"Warning: remote: {', '.join(retired)} {RETIRED_NOTE}", file=sys.stderr)
    unknown = sorted(set(value) - known - set(RETIRED_REMOTE_KEYS))
    if unknown:
        raise ValueError(f"remote: unknown keys {', '.join(unknown)}")
    remote = RemoteConfig()

    def text(key: str, pattern: re.Pattern, what: str) -> Optional[str]:
        given = value.get(key)
        if given is not None and (not isinstance(given, str) or not pattern.match(given)):
            raise ValueError(f"remote.{key} must be null or {what}")
        return given

    remote.profile = text("profile", PROFILE_PATTERN, "a profile name")
    remote.region = text("region", REGION_PATTERN, "an AWS region name")
    remote.subnet = text("subnet", SUBNET_PATTERN, "the id of a private subnet (subnet-...)")
    remote.public_subnet = _bool_key(value, "public_subnet", "remote", False)
    remote.security_group = text("security_group", SECURITY_GROUP_PATTERN, "a security group id (sg-...)")
    remote.instance_type = text("instance_type", INSTANCE_TYPE_PATTERN, "an EC2 instance type (t3.large)") \
        or DEFAULT_REMOTE_INSTANCE_TYPE
    remote.spot = _bool_key(value, "spot", "remote", True)
    remote.volume_gb = _int_key(value, "volume_gb", "remote", DEFAULT_REMOTE_VOLUME_GB,
                                MIN_REMOTE_VOLUME_GB, MAX_REMOTE_VOLUME_GB)
    remote.max_hours = _int_key(value, "max_hours", "remote", DEFAULT_REMOTE_MAX_HOURS, 1, MAX_REMOTE_HOURS)
    remote.idle_minutes = _int_key(value, "idle_minutes", "remote", DEFAULT_REMOTE_IDLE_MINUTES, 1,
                                   MAX_REMOTE_IDLE_MINUTES)
    remote.done_minutes = _int_key(value, "done_minutes", "remote", DEFAULT_REMOTE_DONE_MINUTES, 1,
                                   MAX_REMOTE_IDLE_MINUTES)
    if value.get("agent_permissions") is not None:
        if value["agent_permissions"] not in REMOTE_AGENT_PERMISSIONS:
            raise ValueError(f"remote.agent_permissions must be one of {', '.join(REMOTE_AGENT_PERMISSIONS)}")
        remote.agent_permissions = value["agent_permissions"]
    remote.end_with_credentials = _bool_key(value, "end_with_credentials", "remote", False)
    remote.git_history = _bool_key(value, "git_history", "remote", True)
    remote.disk_key = text("disk_key", DISK_KEY_PATTERN, "cactus, account, or a KMS key's ARN or alias") or "cactus"
    if value.get("mobile_signin") is not None:
        remote.mobile_signin = _bool_key(value, "mobile_signin", "remote", False)
    remote.templates = parse_templates(value.get("templates"))
    if value.get("template") is not None:
        if value["template"] not in remote.templates:
            raise ValueError(f"remote.template must name one of remote.templates "
                             f"({', '.join(remote.templates) or 'none defined'})")
        remote.template = value["template"]
    if value.get("folders") is not None:
        folders = value["folders"]
        if not isinstance(folders, str) or not folders.strip() or "\0" in folders or len(folders) > 1024:
            raise ValueError("remote.folders must be a directory (where sessions on a new folder come back)")
        remote.folders = folders.strip()
    return remote


def _template_text(entry: dict[str, Any], key: str, where: str) -> Optional[str]:
    text = entry.get(key)
    if text is None:
        return None
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEMPLATE_TEXT or "\0" in text:
        raise ValueError(f"{where}.{key} must be text of up to {MAX_TEMPLATE_TEXT} characters")
    return text.strip()


def parse_repo(value: Any, where: str) -> RepoSpec:
    """A template's repository: its URL alone, or {url, branch, path}."""
    if isinstance(value, str):
        value = {"url": value}
    if not isinstance(value, dict) or set(value) - {"url", "branch", "path"}:
        raise ValueError(f"{where} must be a repository URL or a mapping with url, branch and path")
    url = value.get("url")
    if not isinstance(url, str) or not REPO_URL_PATTERN.match(url) or ".." in url.split("/"):
        raise ValueError(f"{where}.url must be an https:// git URL without credentials in it (a private "
                         f"repository's token comes from git.credentials)")
    branch = value.get("branch")
    if branch is not None and (not isinstance(branch, str) or not REPO_BRANCH_PATTERN.match(branch)
                               or ".." in branch):
        raise ValueError(f"{where}.branch must be a branch or tag name")
    path = value.get("path")
    if path is None:
        path = url.rstrip("/").rsplit("/", 1)[-1]
        path = path[:-4] if path.endswith(".git") else path
    if not isinstance(path, str) or not (path == "." or (REPO_PATH_PATTERN.match(path) and path != "..")):
        raise ValueError(f"{where}.path must be a folder name (no slash), or . for the session's folder itself")
    return RepoSpec(url=url, branch=branch, path=path)


def parse_templates(value: Any) -> dict[str, RemoteTemplate]:
    """`remote.templates` - {name: {base, repos, tools, instance_type, volume_gb, spot, setup, task, ...}}."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("remote.templates must be a mapping of template name to its settings")
    if len(value) > MAX_TEMPLATES:
        raise ValueError(f"remote.templates: at most {MAX_TEMPLATES}")
    known = {"base", "repos", "tools", "instance_type", "volume_gb", "spot", "setup", "task", "instructions",
             "description"}
    templates: dict[str, RemoteTemplate] = {}
    for name, entry in value.items():
        where = f"remote.templates.{name}"
        if not isinstance(name, str) or not TEMPLATE_NAME_PATTERN.match(name):
            raise ValueError(f"remote.templates: {name!r} is not a template name (lowercase letters, digits, -)")
        entry = entry or {}
        if not isinstance(entry, dict):
            raise ValueError(f"{where} must be a mapping")
        unknown = sorted(set(entry) - known)
        if unknown:
            raise ValueError(f"{where}: unknown keys {', '.join(unknown)}")
        template = RemoteTemplate(name=name)
        base = entry.get("base")
        if base is not None:
            if not isinstance(base, str) or not (base in REMOTE_BASES or AMI_PATTERN.match(base)):
                raise ValueError(f"{where}.base must be one of {', '.join(REMOTE_BASES)}, or the id of an image "
                                 f"of the instances' account (ami-...)")
            template.base = base
        repos = entry.get("repos") or []
        if not isinstance(repos, list) or len(repos) > MAX_TEMPLATE_REPOS:
            raise ValueError(f"{where}.repos must be a list of up to {MAX_TEMPLATE_REPOS} repositories")
        template.repos = [parse_repo(r, f"{where}.repos[{i}]") for i, r in enumerate(repos)]
        paths = [r.path for r in template.repos]
        if len(set(paths)) != len(paths) or ("." in paths and len(paths) > 1):
            raise ValueError(f"{where}.repos: each needs a path of its own (. only for a single repository)")
        template.tools = _parse_tools(entry.get("tools"))
        if entry.get("instance_type") is not None:
            if not isinstance(entry["instance_type"], str) or not INSTANCE_TYPE_PATTERN.match(entry["instance_type"]):
                raise ValueError(f"{where}.instance_type must be an EC2 instance type (t3.large)")
            template.instance_type = entry["instance_type"]
        if entry.get("volume_gb") is not None:
            template.volume_gb = _int_key(entry, "volume_gb", where, DEFAULT_REMOTE_VOLUME_GB, MIN_REMOTE_VOLUME_GB,
                                          MAX_REMOTE_VOLUME_GB)
        if entry.get("spot") is not None:
            template.spot = _bool_key(entry, "spot", where, True)
        for key in ("setup", "task", "instructions", "description"):
            setattr(template, key, _template_text(entry, key, where))
        templates[name] = template
    return templates


RESUME_PERMISSIONS = ("edits", "all")
MAX_RESUME_MESSAGE = 2000


def parse_resume(value: Any) -> ResumeConfig:
    """`resume:` - {local, remote, message, permissions}, each optional."""
    if value is None:
        return ResumeConfig()
    if not isinstance(value, dict):
        raise ValueError("resume must be a mapping with local, remote, message and/or permissions")
    unknown = sorted(set(value) - {"local", "remote", "message", "permissions"})
    if unknown:
        raise ValueError(f"resume: unknown keys {', '.join(unknown)}")
    resume = ResumeConfig(local=_bool_key(value, "local", "resume", False),
                          remote=_bool_key(value, "remote", "resume", True))
    message = value.get("message")
    if message is not None:
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_RESUME_MESSAGE:
            raise ValueError(f"resume.message must be text of up to {MAX_RESUME_MESSAGE} characters")
        resume.message = message.strip()
    if value.get("permissions") is not None:
        if value["permissions"] not in RESUME_PERMISSIONS:
            raise ValueError(f"resume.permissions must be one of {', '.join(RESUME_PERMISSIONS)}")
        resume.permissions = value["permissions"]
    return resume


# `dockerfile:` names a file of ~/.cactus/dockerfiles (Layout.dockerfile): a name, never a path, so the
# file is always in a directory no container mounts (what it says runs as root in the image's build).
# What an image name can carry (it becomes part of one): lower case, separators only between characters.
DOCKERFILE_NAME = re.compile(r"^[a-z0-9]+(?:[-_][a-z0-9]+)*$")
MAX_DOCKERFILE_NAME = 40
MAX_CLEANUP_DAYS = 3650


def parse_dockerfile_name(value: Any) -> Optional[str]:
    """`dockerfile:` - null, or the name of ~/.cactus/dockerfiles/<name>.Dockerfile."""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > MAX_DOCKERFILE_NAME or not DOCKERFILE_NAME.match(value):
        raise ValueError(f"dockerfile must be the name of ~/.cactus/dockerfiles/<name>.Dockerfile: up to "
                         f"{MAX_DOCKERFILE_NAME} lower-case letters and digits, '-' or '_' between them")
    return value


def parse_cleanup(value: Any) -> CleanupConfig:
    """`cleanup:` - {auto, images_days}, each optional."""
    if value is None:
        return CleanupConfig()
    if not isinstance(value, dict):
        raise ValueError("cleanup must be a mapping with auto and/or images_days")
    unknown = sorted(set(value) - {"auto", "images_days"})
    if unknown:
        raise ValueError(f"cleanup: unknown keys {', '.join(unknown)}")
    days = value.get("images_days", CleanupConfig.images_days)
    if isinstance(days, bool) or not isinstance(days, int) or not 0 <= days <= MAX_CLEANUP_DAYS:
        raise ValueError(f"cleanup.images_days must be a whole number of days from 0 to {MAX_CLEANUP_DAYS}")
    return CleanupConfig(auto=_bool_key(value, "auto", "cleanup", True), images_days=days)


MAX_READ_ONLY_FOLDERS = 10


def parse_read_only_folders(value: Any) -> list[str]:
    """
    `read_only_folders:` - paths (`~` allowed). Where each may be is checked
    at the start, on the path it resolves to (devcontainer.read_only_mounts);
    here, only what a Docker mount option cannot carry: a comma would end
    the `source=` field and start another option.
    """
    folders = [value] if isinstance(value, str) else value
    if not isinstance(folders, list) or not all(isinstance(f, str) and f.strip() for f in folders):
        raise ValueError("read_only_folders must be a list of folder paths")
    if len(folders) > MAX_READ_ONLY_FOLDERS:
        raise ValueError(f"read_only_folders: at most {MAX_READ_ONLY_FOLDERS} folders")
    for folder in folders:
        if any(c in folder for c in ',"\n\r\0'):
            raise ValueError(f"read_only_folders: {folder!r} has a character a mount cannot take (a comma, a quote)")
    return [f.strip() for f in folders]


def parse_models(value: Any) -> dict[str, ModelChoice]:
    """`models:` - {agent: {model, effort}}, each key optional."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("models must be a mapping of agent to {model, effort}")
    choices: dict[str, ModelChoice] = {}
    for agent, entry in value.items():
        if agent not in MODEL_AGENTS:
            raise ValueError(f"models: {agent!r} is not one of {', '.join(MODEL_AGENTS)}")
        if entry is None:
            continue
        if not isinstance(entry, dict) or set(entry) - {"model", "effort"}:
            raise ValueError(f"models.{agent} must be a mapping with model and/or effort")
        model, effort = entry.get("model"), entry.get("effort")
        if model is not None and (not isinstance(model, str) or not MODEL_PATTERN.match(model)):
            raise ValueError(f"models.{agent}.model must be a model id")
        if effort is not None and effort not in EFFORT_LEVELS:
            raise ValueError(f"models.{agent}.effort must be one of {', '.join(EFFORT_LEVELS)}")
        if model or effort:
            choices[agent] = ModelChoice(model=model, effort=effort)
    return choices


def parse_channel(value: Any) -> ChannelConfig:
    """`channel:` - a mapping; nothing is sent until `type` names a channel."""
    if value is None:
        return ChannelConfig()
    if not isinstance(value, dict):
        raise ValueError("channel must be a mapping")
    unknown = sorted(set(value) - {"type", "notify", "agent_replies", "totp", "voice", "voice_languages", "commands"})
    if unknown:
        raise ValueError(f"channel: unknown keys {', '.join(unknown)} (the bot's token and the pairing are kept "
                         f"in ~/.cactus/channel/: Settings, or cactus setup channel)")
    channel = ChannelConfig()
    kind = value.get("type")
    if kind is not None and kind not in CHANNEL_TYPES:
        raise ValueError(f"channel.type must be null or one of {', '.join(CHANNEL_TYPES)}")
    channel.type = kind
    channel.notify = _bool_key(value, "notify", "channel", False)
    channel.agent_replies = _bool_key(value, "agent_replies", "channel", True)
    channel.totp = _bool_key(value, "totp", "channel", False) if value.get("totp") is not None else None
    channel.voice = _bool_key(value, "voice", "channel", False)
    channel.voice_languages = _voice_languages(value.get("voice_languages"))
    channel.commands = _bool_key(value, "commands", "channel", False)
    return channel


VOICE_LANGUAGE = re.compile(r"^[a-z]{2,3}$")
MAX_VOICE_LANGUAGES = 5


def _voice_languages(value: Any) -> list[str]:
    """`channel.voice_languages` - a list of language codes, or one string of them (`it, en`, as the Web UI writes)."""
    if value is None or value == "":
        return []
    items = re.split(r"[\s,]+", value.strip()) if isinstance(value, str) else value
    if not isinstance(items, list) or not all(isinstance(i, str) and VOICE_LANGUAGE.match(i.strip().lower())
                                              for i in items if i):
        raise ValueError("channel.voice_languages must list language codes (it, en)")
    found = list(dict.fromkeys(i.strip().lower() for i in items if i))
    if len(found) > MAX_VOICE_LANGUAGES:
        raise ValueError(f"channel.voice_languages: at most {MAX_VOICE_LANGUAGES} languages")
    return found


def _parse_escalation(value: Any) -> EscalationConfig:
    """
    `escalation_guard:` - the session level (`off` | `low` | `medium` | `high`):
    `off` is the level's statements left out of the session policy (`inline`).
    """
    if value is None:
        return EscalationConfig()
    if value is False:
        # YAML 1.1 reads a bare `off` as the boolean false; it is the `off` level.
        value = "off"
    if not isinstance(value, str) or (value != "off" and value not in ESCALATION_LEVELS):
        raise ValueError(f"escalation_guard must be one of {', '.join(SESSION_ESCALATION_LEVELS)}")
    if value == "off":
        return EscalationConfig(level="low", inline=False)
    return EscalationConfig(level=value, inline=True)


def _parse_tools(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
        raise ValueError("tools must be a list of Ubuntu package names")
    for tool in value:
        if tool.startswith(REMOVE_PREFIX):
            if tool[len(REMOVE_PREFIX):] not in REMOVABLE_TOOLS:
                raise ValueError(f"tools: {tool!r}: only {', '.join(REMOVABLE_TOOLS)} can be left out")
        elif not TOOL_PATTERN.match(tool):
            raise ValueError(f"tools: {tool!r} is not a valid package name (lowercase letters, digits, '+', '.', '-')")
    if len(value) > MAX_TOOLS:
        raise ValueError(f"tools: at most {MAX_TOOLS} packages")
    return sorted(dict.fromkeys(value))  # one image per set: the order must not matter


def _parse_extensions(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(e, str) for e in value):
        raise ValueError("extensions must be a list of VS Code extension ids (publisher.name)")
    for ext in value:
        if ext.startswith(REMOVE_PREFIX):
            if ext[len(REMOVE_PREFIX):] not in REMOVABLE_EXTENSIONS:
                raise ValueError(f"extensions: {ext!r}: only {', '.join(REMOVABLE_EXTENSIONS)} can be left out "
                                 f"(an agent's extension goes with the agent: see `agent`)")
        elif not EXTENSION_PATTERN.match(ext):
            raise ValueError(f"extensions: {ext!r} is not a valid extension id (publisher.name)")
    if len(value) > MAX_EXTENSIONS:
        raise ValueError(f"extensions: at most {MAX_EXTENSIONS} extensions")
    return list(dict.fromkeys(value))


class Layout:
    """
    Host directory layout under ~/.cactus.

        sessions/<session-id>/meta.json        audit record, host only
        sessions/<session-id>/aws/             credential_process files (and the Claude profile's, auth bedrock), mounted read-only
        sessions/<session-id>/context/         the agent's managed instructions (ask_access) and settings, mounted read-only
        sessions/<session-id>/bin/cactus-perm  the request command (ask_access), mounted read-only
        sessions/<session-id>/requests/        permission requests written by the container, mounted read-write
        sessions/<session-id>/responses/       answers written by the tool, mounted read-only
        sessions/<session-id>/git/             git config and tokens for the container (git:), mounted read-only
        sessions/<session-id>/egress/          egress proxy allowlist and log (egress: allowlist), proxy only
        sessions/<session-id>/permission-requests.jsonl   log of every request and answer, host only
        sessions/<session-id>/evidence.json    report input (cactus scan), host only
        sessions/<session-id>/report.md        analysis result, host only
        sessions/<session-id>/journal/         the chat as the host recorded it (journal.py), host only
        sessions/<session-id>/budget.json      the session's use of its budget (budget.py), host only
        sessions/<session-id>/record/          prompts and tool calls from the agent's hooks, mounted read-write
        sessions/<session-id>/record-ack/      the host's acknowledgements, mounted read-only
        claude-auth/.credentials.json          Claude login, shared: copied to and from every workspace's
                                               claude-data by the host, never mounted (see login.py)
        codex-auth/auth.json                   Codex login, shared the same way with codex-data
        kiro-auth/                             Kiro's login (ide: kiro), shared the same way with kiro-data
        workspaces/<hash>/claude-data/         the container's ~/.claude, kept between sessions
        workspaces/<hash>/codex-data/          the container's ~/.codex (agent: codex)
        workspaces/<hash>/kiro-data/           the container's ~/.aws/sso/cache (ide: kiro): Kiro's login only
        workspaces/<hash>/active.json          pid of the running session, if any
        workspaces/<hash>/policies/<profile>.json   statements granted with `A`, merged into every session here
        analyzer-token                         Claude token for the analysis sandbox, mode 0600
        ca-certificates.pem                    extra CAs the images trust (a TLS-inspecting proxy's), optional
        dockerfiles/<name>.Dockerfile          the user's own layer on the tools image (`dockerfile:`), never mounted
        update-check.json                      the last check for a new release (updates.py), host only

    Credentials are per session, so two sessions on the same project can run
    with different policies; agent state is per workspace, so a project keeps
    its history across sessions and never sees another project's.
    """

    def __init__(self, base: Optional[Path] = None):
        self.base = base or Path.home() / BASE_DIR_NAME

    @property
    def sessions(self) -> Path:
        return self.base / "sessions"

    @property
    def ca_file(self) -> Path:
        """Extra CAs the images trust (devcontainer.extra_ca): a company proxy's that inspects TLS."""
        return self.base / "ca-certificates.pem"

    @property
    def claude_auth(self) -> Path:
        """Claude's shared login: the one the analysis sandbox runs on with `analysis.engine: claude`."""
        return self.agent_auth(CLAUDE_CODE)

    def agent_auth(self, agent: Agent) -> Path:
        return self.base / agent.auth_dir

    @property
    def workspaces(self) -> Path:
        return self.base / "workspaces"

    @property
    def dockerfiles(self) -> Path:
        """The user's own Dockerfiles (`dockerfile:`): read on the host, never mounted into a container."""
        return self.base / "dockerfiles"

    def dockerfile(self, name: str) -> Path:
        return self.dockerfiles / f"{name}.Dockerfile"

    @property
    def notifications(self) -> Path:
        """Queue the UI and the VS Code extension poll; see notify.py."""
        return self.base / "notifications.jsonl"

    def session_dir(self, session_id: str) -> Path:
        return self.sessions / session_id

    def aws_dir(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "aws"

    def context_dir(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "context"

    def bin_dir(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "bin"

    def requests_dir(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "requests"

    def responses_dir(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "responses"

    def stop_request_file(self, session_id: str) -> Path:
        """Written by `cactus stop`, read by the session's process (or the Web UI's server); host only."""
        return self.session_dir(session_id) / "stop-requested"

    def editor_request_file(self, session_id: str) -> Path:
        """Written by the Web UI's Reopen editor, read by the session's process; host only."""
        return self.session_dir(session_id) / "editor-requested"

    def egress_dir(self, session_id: str) -> Path:
        """The egress proxy's allowlist and decision log (egress.py); never mounted into the work container."""
        return self.session_dir(session_id) / "egress"

    def git_dir(self, session_id: str) -> Path:
        """The container's git config and tokens, mounted read-only; tokens deleted at stop (gitaccess.py)."""
        return self.session_dir(session_id) / "git"

    def permission_log(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "permission-requests.jsonl"

    def workspace_dir(self, workspace_hash: str) -> Path:
        return self.workspaces / workspace_hash

    def claude_data_dir(self, workspace_hash: str) -> Path:
        return self.agent_data_dir(workspace_hash, CLAUDE_CODE)

    def agent_data_dir(self, workspace_hash: str, agent: Agent) -> Path:
        """The container's agent home (~/.claude, ~/.codex) for this workspace."""
        return self.workspace_dir(workspace_hash) / agent.data_dir

    def journal_dir(self, session_id: str) -> Path:
        """The chat as the host recorded it (journal.py); never mounted."""
        return self.session_dir(session_id) / "journal"

    def record_dir(self, session_id: str) -> Path:
        """What the agent's hooks send (cactus-record), mounted read-write."""
        return self.session_dir(session_id) / "record"

    def record_ack_dir(self, session_id: str) -> Path:
        """The host's answers to the hooks, mounted read-only."""
        return self.session_dir(session_id) / "record-ack"

    def active_file(self, workspace_hash: str) -> Path:
        return self.workspace_dir(workspace_hash) / "active.json"

    def workspace_policy_file(self, workspace_hash: str, profile: str) -> Path:
        return self.workspace_dir(workspace_hash) / "policies" / f"{profile}.json"

    @property
    def clones(self) -> Path:
        """
        git.clone: the sessions' copies of their repositories. Next to the
        base, not in it: the copy is the folder the container mounts, and
        nothing under the base is ever mounted whole.
        """
        return self.base.parent / "cactus-clones"

    @property
    def remote(self) -> Path:
        """Remote sessions (remote.py): one directory each, their state and SSH key; the shadow repositories."""
        return self.base / "remote"

    def remote_dir(self, remote_id: str) -> Path:
        return self.remote / remote_id

    def shadow_repo(self, workspace_hash: str) -> Path:
        """The workspace's shadow repository (shadow.py): git's data for it, outside the workspace."""
        return self.remote / "shadow" / f"{workspace_hash}.git"

    @property
    def channel(self) -> Path:
        """The messaging channel's token, pairing and authenticator seed (channel.py): never in the config file."""
        return self.base / "channel"

    def workspace_egress_file(self, workspace_hash: str) -> Path:
        """The hosts the user approved with `a` for this workspace (egress allowlist)."""
        return self.workspace_dir(workspace_hash) / "egress-allow.json"

    def ensure(self, workspace_hash: Optional[str] = None, session_id: Optional[str] = None,
               agents: Union[Agent, Iterable[Agent]] = CLAUDE_CODE) -> "Layout":
        """Create the base directories, plus the workspace and session ones (for every agent) when given."""
        agents = as_agents(agents)
        dirs = [self.base, self.sessions, self.claude_auth, *(self.agent_auth(a) for a in agents), self.workspaces]
        if workspace_hash:
            dirs += [self.workspace_dir(workspace_hash), *(self.agent_data_dir(workspace_hash, a) for a in agents)]
        if session_id:
            dirs += [self.session_dir(session_id), self.aws_dir(session_id)]
        self.ensure_dirs(*dirs)
        return self

    @staticmethod
    def ensure_dirs(*dirs: Path) -> None:
        """Create directories (mode 0700) before Docker gets a chance to create them as root."""
        for d in dirs:
            d.mkdir(parents=True, exist_ok=True)
            restrict(d)


def restrict(path: Path) -> None:
    """Best-effort 0700: credentials and login tokens live here."""
    try:
        path.chmod(0o700)
    except (OSError, NotImplementedError):
        pass
