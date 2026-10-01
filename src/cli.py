"""Command-line interface."""

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Optional

from botocore.exceptions import BotoCoreError, ClientError

from .config import (
    ANALYSIS_ENGINES,
    DEFAULT_CONFIG_PATH,
    DEFAULT_ORGS_DIR,
    DEFAULT_ROLE_NAME,
    EGRESS_MODES,
    NO_AWS_TOKENS,
    SESSION_ESCALATION_LEVELS,
    Config,
    Layout,
    apply_cli_policies,
    parse_permission_args,
    parse_role_args,
    read_active_org,
)
from .agents import AGENTS, NO_AGENT
from .devcontainer import WorkspaceSafetyError
from .launcher import EDITORS
from .session import Session, SessionError, list_sessions, start_options, stop_workspace

COMMANDS = ("start", "setup", "stop", "report")
# `start` options that consume the next token; the shorthand detection must not take that token for the workspace
START_VALUE_OPTIONS = (
    "--config", "-c", "--permission", "-p", "--policy-file", "--role", "-r", "--region", "--ask-access", "-a",
    "--escalation-guard", "-g", "--extension", "-e", "--tool", "-t", "--org", "--egress", "--agent", "--ide",
    "--report-after", "--monitor-every", "--set", "-s", "--git-token", "--token-budget", "--aws-budget",
)
HELP_OPTIONS = ("--help", "-h")

# Shown by `cactus` alone and --help, `setup`, and a session started from the
# terminal: the moments a person is looking at the screen, not every command.
BANNER = r"""
            ___
           |   |
      _    |   |   _        C A C T U S
     | |   |   |  | |       Coding Agents Cloud
     | |   |   |  | |       Temporary User Sessions
     | |___|   |__| |
      \____|   |___/        temporary, restricted, rotated
           |   |            AWS credentials for coding agents
      ~~~~~|___|~~~~~
"""


def print_banner(stream=None) -> None:
    """The cactus, in green on a terminal that takes colours (NO_COLOR is respected)."""
    stream = stream or sys.stdout
    color = stream.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"
    print(f"\033[32m{BANNER}\033[0m" if color else BANNER, file=stream)


def main(argv: Optional[list[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in HELP_OPTIONS:
        print_banner()
        build_parser().print_help()
        return 0
    args = build_parser().parse_args(normalize_argv(argv))
    try:
        return args.func(args)
    except (SessionError, WorkspaceSafetyError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def normalize_argv(argv: list[str]) -> list[str]:
    """
    `cactus [options] ~/project [options]` is shorthand for `cactus start ...`:
    `start` is implied when the first positional is not a command (or when there are only
    start options, for a proper "workspace required" error). A token after a value option
    (`-p x`, `-c cfg`) is that option's value, never the workspace.
    """
    positional = first_positional(argv)
    if positional is None:
        has_options = any(token not in HELP_OPTIONS for token in argv)
        return ["start", *argv] if has_options else argv
    return argv if positional in COMMANDS else ["start", *argv]


def first_positional(argv: list[str]) -> Optional[str]:
    tokens = iter(argv)
    for token in tokens:
        if token == "--":
            return next(tokens, None)
        if token in START_VALUE_OPTIONS:
            next(tokens, None)  # the option's value
        elif not token.startswith("-"):
            return token
    return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cactus",
        description="Run a coding agent (Claude Code, Codex) in a devcontainer with temporary, restricted AWS "
                    "credentials.",
        epilog="cactus [options] <workspace> is shorthand for cactus start [options] <workspace>.",
        allow_abbrev=False,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser(
        "start",
        allow_abbrev=False,  # --policy must not silently mean --policy-file
        help="start a session and open the editor in the container",
        description="Start a session on a workspace directory and open the editor (VS Code, Cursor or Kiro) on "
                    "the container, with the coding agent (Claude Code, Codex, or both) in it.",
        epilog=(
            "Examples: -p dev=poweruser -p prod   (dev with PowerUserAccess, prod with the configured policy);  "
            "-p 'dev-*=ReadOnlyAccess' -p 'dev-*=AWSLambda_FullAccess'   (two policies for the matching profiles)."
        ),
    )
    start.add_argument("workspace", help="workspace directory (asks before creating a missing one)")
    start.add_argument("--config", "-c", type=Path, help=f"config file (default: {DEFAULT_CONFIG_PATH})")
    start.add_argument(
        "--permission", "-p", action="append", metavar="PROFILE[=POLICY]",
        help="host AWS profile (name or glob) to include, with the managed policy this session gets there, within "
             "the role's own (`cactus setup -p` sets that one): "
             "a short form (readonly, poweruser), a policy name or an ARN. Without =POLICY the profile gets the "
             "policy from the config (ReadOnlyAccess by default). Repeat for several profiles or policies. "
             f"-p {'|'.join(NO_AWS_TOKENS)} (alone) starts the session with no AWS access at all, like --no-aws",
    )
    start.add_argument(
        "--no-aws", action="store_true",
        help="no AWS credentials in this session: no role is assumed and ~/.aws is not mounted into the "
             "container (same as -p none). The sandbox, the git review and the workspace still work",
    )
    start.add_argument(
        "--policy-file", action="append", metavar="[PROFILE=]PATH",
        help="inline JSON policy file added to the session policy of the matching profiles (of every profile without PROFILE=)",
    )
    start.add_argument(
        "--role", "-r", action="append", metavar="[PROFILE=]ROLE",
        help=f"IAM role name to assume in each account (default {DEFAULT_ROLE_NAME}); "
             "with PROFILE= only for the matching profiles",
    )
    start.add_argument("--region", help="AWS region (overrides region)")
    start.add_argument(
        "--ask-access", "-a", type=parse_bool, metavar="true|false", default=None,
        help="tell the agent the session's policies and rules (its managed instructions) and let it ask you for "
             "extra AWS access with `cactus-perm`; you answer y/a/e/n on this terminal (e edits the statements in "
             "your editor first). Default true; false mounts neither",
    )
    start.add_argument(
        "--escalation-guard", "-g", choices=SESSION_ESCALATION_LEVELS, metavar="off|low|medium|high", default=None,
        help="privilege-escalation denies added to this session's inline policy (default from config: off = only the "
             "always-on sts:AssumeRole* deny); each level is a compact set that leaves room for grants",
    )
    start.add_argument(
        "--egress", choices=EGRESS_MODES, metavar="open|allowlist", default=None,
        help="outbound network access of the container (default from config: open). allowlist: only through the "
             "session's proxy, to AWS, the model's API, the editor's servers, package registries and egress.allow",
    )
    start.add_argument(
        "--agent", action="append", metavar="|".join([*sorted(AGENTS), NO_AGENT]), default=None,
        help="the coding agent in the container (default from config: claude-code, or none with cursor and "
             "kiro, which bring their own AI; codex is experimental): its extension, its managed instructions and "
             "its sign-in (auth). Repeat it, or separate names with commas, for both in one session "
             "(--agent claude-code,codex); none for the editor's own AI only",
    )
    start.add_argument(
        "--ide", choices=sorted(EDITORS), default=None,
        help="the editor that opens on the container (default from config: vscode; cursor and kiro are "
             "experimental). VS Code and Cursor attach "
             "with their Dev Containers extension; Kiro over SSH (Open Remote - SSH, and the Dev Containers CLI "
             "on this machine)",
    )
    start.add_argument(
        "--report-after", type=int, metavar="MINUTES", default=None,
        help="run the activity report on its own that many minutes after this session ends (0: off). "
             "Default from analysis.auto_minutes; it also turns on the checks and the AI review on permission "
             "requests. The report sends the session's chat and AWS activity to a model",
    )
    start.add_argument(
        "--monitor-every", type=int, metavar="MINUTES", default=None,
        help="review the session's new AWS activity every that many minutes while it runs (0: off, 5-240), "
             "alerting only on anomalies. Default from analysis.monitor_minutes",
    )
    start.add_argument(
        "--token-budget", type=int, metavar="TOKENS", default=None,
        help="the agents' token budget for this session (0: none). Default from budget.agent_tokens; over it "
             "you are notified, or with budget.enforce the session stops",
    )
    start.add_argument(
        "--aws-budget", type=float, metavar="USD", default=None,
        help="the AWS spend budget for this session in US dollars, estimated by the live monitor (0: none). "
             "Default from budget.aws_usd; over it you are notified, or with budget.enforce the session's AWS "
             "credentials are revoked",
    )
    start.add_argument(
        "--extension", "-e", action="append", metavar="ID",
        help="extra editor extension (publisher.name) for this session, added to the config's `extensions`; repeatable",
    )
    start.add_argument(
        "--tool", "-t", action="append", metavar="PACKAGE",
        help="extra Ubuntu package baked into the tools image for this session, added to the config's `tools` "
             "(a new package set builds a new image once); repeatable",
    )
    start.add_argument(
        "--org", metavar="NAME",
        help="organization settings file to lay over the config "
             f"(<orgs_dir>/NAME.yaml, default dir {DEFAULT_ORGS_DIR}); default: the one selected in the UI's Settings",
    )
    start.add_argument(
        "--set", "-s", action="append", metavar="KEY=VALUE", dest="settings",
        help="any key of the config file for this session, dotted into its section, the value in YAML: "
             "--set egress.deny+=example.com (+= adds to a list), --set egress.packages=false, "
             "--set 'git.identity={name: Ada, email: ada@example.com}'. Checked as in the file; repeatable",
    )
    start.add_argument(
        "--git-token", action="append", metavar="HOST|none",
        help="give this session only the git.credentials token of HOST (repeatable); none: no token",
    )
    start.add_argument("--yes", "-y", action="store_true", help="do not ask to confirm the policy table or the new directory")
    start.add_argument("--no-ide", action="store_true", help="do not open the editor")
    start.set_defaults(func=cmd_start)

    setup = sub.add_parser(
        "setup",
        allow_abbrev=False,  # --permission must not silently mean --permission-set (-t's earlier name)
        help="deploy the cactus role (and the Athena table) in one account or across an organization",
        description="Deploy the IAM role the agent assumes (iam/cactus-agent-role.yaml): as a CloudFormation stack "
                    "in one account (-p), or as service-managed StackSets on organizational units (-m and -o, run "
                    "with the management account's profile); optionally the Athena table over the organization "
                    "trail (-a). Who the role trusts (-t), the region and the organization id are read "
                    "from the deploying profile, and shown before anything is deployed. A setup file says the same "
                    "and more (several roles, single accounts of an OU, source identity). Running it again applies "
                    "the changes.",
        epilog="Examples: -p my-sandbox=poweruser   (one account);  -m org-management -o ou-abcd-dev00000=poweruser "
               "-o ou-abcd-prod0000=readonly -a org-logging=my-org-trail   (an organization, with Athena);  "
               "examples/setup/teams.yaml   (a file). The policy after = is never optional. See docs/aws-setup.md.",
    )
    setup.add_argument("file", type=Path, nargs="?", help="a setup file (YAML), instead of the flags below")
    setup.add_argument(
        "--permission", "-p", metavar="PROFILE=POLICY",
        help="deploy the role in this profile's own account. POLICY becomes the role's own managed policy, so it is "
             "the ceiling of every session in that account: the most one will ever be able to do, whatever policy it "
             "is started with. A short form (readonly, poweruser, viewonly, admin), a managed policy name, an ARN, or "
             "a JSON policy file (*.json, created as the role's own managed policy); always spelled out, there is no "
             "default",
    )
    setup.add_argument(
        "--management", "-m", metavar="PROFILE",
        help="deploy as StackSets from this profile: the management account, or an account registered as a "
             "delegated CloudFormation administrator (setup tells the two apart itself). The organizational "
             "units come from -o",
    )
    setup.add_argument(
        "--ou", "-o", action="append", metavar="OU=POLICY",
        help="organizational unit (ou-..., or the root r-... for the whole organization) to deploy to, with the "
             "policy the role gets there; repeatable. OUs sharing a policy share one role, a different one gets "
             "a role of its own",
    )
    setup.add_argument(
        "--athena", "-a", metavar="[PROFILE=]BUCKET",
        help="also deploy the Athena table over the organization trail, in the log archive account: PROFILE is its "
             "host profile, BUCKET the bucket the trail delivers to (the organization id is read from AWS)",
    )
    setup.add_argument(
        "--trust", "-t", "--permission-set", dest="trust", metavar="PERMISSION_SET|ARN",
        help="who may assume the role: an IAM Identity Center permission set, or an IAM role or user ARN, where * "
             "matches any characters (arn:aws:iam::*:role/Developers). Default: the deploying profile's permission "
             "set or, for a profile that is not an Identity Center session, its own role or user",
    )
    setup.add_argument(
        "--role", "-r", metavar="NAME",
        help=f"name of the IAM role to deploy in AWS (default {DEFAULT_ROLE_NAME}; with several ceilings, each role "
             "is named after its own). The client config then needs the same `role_name`",
    )
    setup.add_argument("--region", help="region for the stacks or the StackSet instances (default: the deploying "
                                        "profile's own; without one, setup asks)")
    setup.add_argument(
        "--org", metavar="NAME",
        help=f"write the matching client settings to <orgs_dir>/NAME.yaml (default dir {DEFAULT_ORGS_DIR}): NAME is "
             "a name you choose for the file, to select in the UI's Settings. An existing file is never "
             "overwritten. With a setup file, it wins over its `client.org`",
    )
    setup.add_argument("--profile", help="host profile that deploys (with a setup file: overrides its `profile`)")
    setup.add_argument("--dry-run", action="store_true", help="show the plan and the client settings, deploy nothing")
    setup.add_argument("--yes", "-y", action="store_true", help="do not ask to confirm the plan")
    setup.add_argument("--config", "-c", type=Path, help=f"config file, for orgs_dir (default: {DEFAULT_CONFIG_PATH})")
    setup.set_defaults(func=cmd_setup)

    stop = sub.add_parser("stop", help="stop the session running on a workspace")
    stop.add_argument("workspace", help="workspace directory")
    stop.set_defaults(func=cmd_stop)

    report = sub.add_parser("report", help="offline activity analysis of a finished session")
    report.add_argument("session_id", nargs="?", help="session id (omit to list recent sessions)")
    report.add_argument("--config", "-c", type=Path, help=f"config file (default: {DEFAULT_CONFIG_PATH})")
    report.add_argument("--no-analysis", action="store_true", help="collect the evidence only, do not run the sandboxed analysis")
    report.add_argument("--build", action="store_true", help="rebuild the analyzer image even if it exists")
    report.add_argument("--level", choices=("critical", "medium", "low"), help="report level (default from config: critical); low also analyses read events")
    report.add_argument("--org", metavar="NAME", help="organization settings file to use")
    report.add_argument(
        "--athena", type=parse_bool, metavar="true|false", default=None,
        help="query the organizational trail's Athena table in the logging account instead of CloudTrail "
             "LookupEvents (default from logging_account.athena.enabled)",
    )
    report.add_argument(
        "--engine", choices=ANALYSIS_ENGINES, default=None,
        help="where the analysis runs: claude or codex (the sandbox, on that agent's login) or bedrock "
             "(Amazon Nova on analysis.profile, no Claude or OpenAI tokens); default from analysis.engine, "
             "else the session's agent",
    )
    report.add_argument("--no-notify", action="store_true", help="do not raise a UI notification for this run")
    # Used by the automatic analysis (analysis.auto_minutes): wait N seconds first, so CloudTrail can catch up.
    report.add_argument("--after", type=int, default=0, help=argparse.SUPPRESS)
    report.set_defaults(func=cmd_report)

    return parser


def cmd_start(args: argparse.Namespace) -> int:
    print_banner()
    workspace = resolve_workspace(args.workspace, create=True, assume_yes=args.yes)
    org = selected_org(args)
    no_aws = wants_no_aws(args.permission or [], args.no_aws)
    agents = agent_args(args.agent)
    profiles, permissions = parse_permission_args([] if no_aws else (args.permission or []))
    role_name, roles = parse_role_args(args.role or [])
    if org:
        print(f"Organization settings: {org}")
    git_tokens = git_token_args(args.git_token)
    config = Config.load(
        config_path=args.config,
        org=org,
        settings=args.settings or (),
        cli_overrides={
            # [] is a real override ("no AWS"); None means "leave the config alone".
            "profiles": [] if no_aws else (profiles or None),
            "role_name": role_name, "roles": roles or None, "region": args.region,
            "ask_access": args.ask_access, "escalation_guard": args.escalation_guard,
            "extensions": args.extension or None, "tools": args.tool or None, "egress": args.egress,
            "analysis": _analysis_overrides(args), "budget": budget_overrides(args.token_budget, args.aws_budget),
            "agent": agents, "ide": args.ide,
        },
    )
    if permissions or args.policy_file:
        config.policies = apply_cli_policies(config.policies, permissions, args.policy_file or [])
    if git_tokens is not None:
        config.keep_git_tokens(git_tokens)
    options = start_options(
        str(workspace), permissions=args.permission, no_aws=no_aws or None,
        policy_files=args.policy_file, roles=args.role,
        region=args.region, ask_access=args.ask_access, escalation_guard=args.escalation_guard,
        extensions=args.extension, tools=args.tool, egress=args.egress, launch_ide=not args.no_ide,
        config_path=str(args.config) if args.config else None, org=org,
        report_after=args.report_after, monitor_every=args.monitor_every,
        token_budget=args.token_budget, aws_budget=args.aws_budget,
        agent=(agents[0] if len(agents) == 1 else agents) if agents else None, ide=args.ide,
        settings=args.settings, git_credentials=git_tokens,
    )
    session = Session(
        config, str(workspace), launch_ide=not args.no_ide, assume_yes=args.yes, config_path=args.config,
        options=options,
    )
    try:
        session.start()
        session.wait()
    except (ClientError, BotoCoreError) as e:  # e.g. ProfileNotFound, AccessDenied on AssumeRole
        print(f"AWS error: {e}", file=sys.stderr)
        return 1
    finally:
        session.stop()
    return 0


# `setup` flags that describe a deployment on their own; a setup file says all of it already.
SETUP_PLAN_OPTIONS = (("-p", "permission"), ("-m", "management"), ("-o", "ou"), ("-a", "athena"),
                      ("-t", "trust"), ("--region", "region"), ("-r", "role"))


def agent_args(values: Optional[list[str]]) -> Optional[list[str]]:
    """--agent a --agent b, or --agent a,b: the names in order (checked by the config's own parser); None without."""
    return [name.strip() for value in values or [] for name in value.split(",") if name.strip()] or None


def git_token_args(values: Optional[list[str]]) -> Optional[list[str]]:
    """--git-token HOST (repeatable, or separated by commas): the hosts; [] for none; None without the flag."""
    if not values:
        return None
    hosts = [h.strip().lower() for value in values for h in value.split(",") if h.strip()]
    return [h for h in hosts if h != "none"]


def _analysis_overrides(args: argparse.Namespace) -> Optional[dict[str, int]]:
    """`--report-after` and `--monitor-every` as the `analysis:` keys they set; None when neither was given."""
    given = {key: value for key, value in (("auto_minutes", args.report_after),
                                           ("monitor_minutes", args.monitor_every)) if value is not None}
    return given or None


def budget_overrides(tokens: Optional[float], usd: Optional[float]) -> Optional[dict[str, Any]]:
    """`--token-budget` and `--aws-budget` as the `budget:` keys they set (0: none for this session); None without."""
    given = {key: (value or None) for key, value in (("agent_tokens", tokens), ("aws_usd", usd)) if value is not None}
    return given or None


def cmd_setup(args: argparse.Namespace) -> int:
    """Deploy what the flags, or the setup file, describe (see deploy.py)."""
    import boto3

    from .deploy import (SetupError, client_settings_text, deploy, describe_plan, load_setup, org_name,
                         plan_from_flags, write_client_settings)

    print_banner()
    try:
        if args.file:
            given = [flag for flag, name in SETUP_PLAN_OPTIONS if getattr(args, name, None)]
            if given:
                raise SetupError(f"the setup file {args.file} already says what {', '.join(given)} would: "
                                 f"use the file or the flags, not both (--profile and --dry-run work with either)")
            plan, notes = load_setup(args.file, profile=args.profile), []
            plan.client_org = org_name(args.org) or plan.client_org  # --org wins over the file's client.org
        else:
            plan, notes = plan_from_flags(
                boto3.Session, permission=args.permission, management=args.management, ous=args.ou,
                athena=args.athena, region=args.region, trust=args.trust,
                role=args.role, org=args.org,
                ask=None if args.yes else input,  # a profile with no region is asked about, not given one
            )
    except SetupError as e:
        raise ValueError(str(e)) from e
    for note in notes:
        print(note)
    print(("\n" if notes else "") + "\n".join(describe_plan(plan)))
    orgs_dir = Config.load(config_path=args.config).orgs_dir
    if args.dry_run:
        where = (f"they would be written to {orgs_dir / (plan.client_org + '.yaml')}" if plan.client_org
                 else "pass --org NAME to have them written")
        print(f"\nClient settings that match ({where}):\n{client_settings_text(plan)}")
        print("--dry-run: nothing was deployed.")
        return 0
    if not args.yes:
        try:
            answer = input("\nDeploy? [y/N] ")
        except EOFError:
            raise ValueError("no terminal to confirm the plan on; pass --yes") from None
        if answer.strip().lower() not in ("y", "yes"):
            print("Nothing deployed.")
            return 1
    try:
        deploy(plan, boto3.Session)
    except SetupError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (ClientError, BotoCoreError) as e:
        print(f"AWS error: {e}", file=sys.stderr)
        return 1

    path, text = write_client_settings(plan, orgs_dir)
    if path:
        print(f"\nClient settings written to {path}: select {plan.client_org} in the Web UI's Settings, or pass --org.")
    else:
        where = (f"{orgs_dir / (plan.client_org + '.yaml')} already exists and was left alone; merge by hand"
                 if plan.client_org else "pass --org NAME, or set client.org in the setup file, to have them written")
        print(f"\nClient settings that match ({where}):\n{text}")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    return 0 if stop_workspace(str(resolve_workspace(args.workspace))) else 1


def cmd_report(args: argparse.Namespace) -> int:
    from .report import run_report  # boto3 CloudTrail + docker: imported only when needed

    layout = Layout()
    if not args.session_id:
        sessions = list_sessions(layout)
        if not sessions:
            print("No sessions recorded yet.")
            return 1
        print("Recent sessions (cactus report <session-id>):")
        for meta in sessions:
            status = "ended " + meta.end_time[:16] if meta.end_time else "running"
            print(f"  {meta.session_id}  {meta.start_time[:16]}  {status}  {', '.join(meta.profiles)}  {meta.workspace_path or ''}")
        return 0

    if args.after and args.after > 0:
        import time
        time.sleep(args.after)

    config = Config.load(config_path=args.config, org=selected_org(args))
    if args.level:
        config.analysis.level = args.level
    if args.athena is not None:
        config.logging_account.athena.enabled = args.athena
    if args.engine is not None:
        config.analysis.engine, config.analysis.engine_forced = args.engine, True
    if args.no_notify:
        config.analysis.notify = False
    if config.logging_account.athena.enabled and not config.logging_account.profile:
        raise ValueError("--athena needs logging_account.profile in the config")
    if config.analysis.bedrock and not config.analysis.profile:
        raise ValueError("--engine bedrock needs analysis.profile in the config: the host profile Amazon Nova runs on")
    return run_report(args.session_id, config, layout, analyze=not args.no_analysis, rebuild_image=args.build)


def selected_org(args: argparse.Namespace) -> Optional[str]:
    """
    `--org NAME`, else the organization selected in the UI's Settings
    (~/.cactus/active-org). None means the base config alone.
    """
    return getattr(args, "org", None) or read_active_org()


def wants_no_aws(permissions: list[str], flag: bool) -> bool:
    """
    True when this start asks for no AWS access: `--no-aws`, or `-p none` (see
    NO_AWS_TOKENS). A no-AWS token cannot be mixed with real profiles - the two
    ask for opposite things, and silently picking one would be a surprise.
    """
    tokens = [v for v in permissions if v.strip().lower() in NO_AWS_TOKENS]
    others = [v for v in permissions if v.strip().lower() not in NO_AWS_TOKENS]
    if (tokens or flag) and others:
        asked = f"-p {tokens[0]}" if tokens else "--no-aws"
        raise ValueError(f"{asked} means no AWS access at all; it cannot be combined with -p {others[0]}")
    return flag or bool(tokens)


def parse_bool(value: str) -> bool:
    """`--flag true|false` (also yes/no, on/off, 1/0, any case)."""
    lowered = value.strip().lower()
    if lowered in ("true", "yes", "on", "1"):
        return True
    if lowered in ("false", "no", "off", "0"):
        return False
    raise argparse.ArgumentTypeError(f"expected true or false, got {value!r}")


def resolve_workspace(path: str, create: bool = False, assume_yes: bool = False) -> Path:
    """
    Absolute workspace path. With `create`, a missing directory is made (a new
    project) after asking on the terminal; `assume_yes` skips the question.
    """
    workspace = Path(path).expanduser().resolve()
    if workspace.is_dir():
        return workspace
    if workspace.exists():
        raise ValueError(f"{workspace} is not a directory")
    if not create:
        raise ValueError(f"workspace does not exist: {workspace}")
    if not assume_yes:
        try:
            answer = input(f"Workspace {workspace} does not exist. Create it? [y/N] ")
        except EOFError:
            raise ValueError(f"workspace does not exist: {workspace} (no terminal to confirm; pass --yes to create it)") from None
        if answer.strip().lower() not in ("y", "yes"):
            raise ValueError(f"workspace does not exist: {workspace}")
    try:
        workspace.mkdir(parents=True)
    except OSError as e:
        raise ValueError(f"cannot create workspace {workspace}: {e}") from e
    print(f"Created workspace directory {workspace}")
    return workspace


if __name__ == "__main__":
    sys.exit(main())
