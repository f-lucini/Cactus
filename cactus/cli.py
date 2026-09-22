"""Command-line interface."""

import argparse
import sys
from pathlib import Path
from typing import Optional

from botocore.exceptions import BotoCoreError, ClientError

from .config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_ORGS_DIR,
    DEFAULT_ROLE_NAME,
    NO_AWS_TOKENS,
    SESSION_ESCALATION_LEVELS,
    Config,
    Layout,
    apply_cli_policies,
    list_orgs,
    parse_permission_args,
    parse_role_args,
    read_active_org,
    write_active_org,
)
from .devcontainer import WorkspaceSafetyError
from .session import Session, SessionError, list_sessions, start_options, stop_workspace

COMMANDS = ("start", "setup", "setup-athena", "stop", "report", "orgs", "notifications")
# `start` options that consume the next token; the shorthand detection must not take that token for the workspace
START_VALUE_OPTIONS = (
    "--config", "-c", "--permission", "-p", "--policy-file", "--role", "-r", "--region", "--ask-access", "-a",
    "--escalation-guard", "-g", "--extension", "-e", "--tool", "-t", "--org",
)
HELP_OPTIONS = ("--help", "-h")


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(normalize_argv(sys.argv[1:] if argv is None else argv))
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
        description="Run Claude Code in a devcontainer with temporary, restricted AWS credentials.",
        epilog="cactus [options] <workspace> is shorthand for cactus start [options] <workspace>.",
        allow_abbrev=False,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser(
        "start",
        allow_abbrev=False,  # --policy must not silently mean --policy-file
        help="start a session and open VS Code in the container",
        description="Start a session on a workspace directory and open VS Code in the container.",
        epilog=(
            "Examples: -p dev=poweruser -p prod   (dev with PowerUserAccess, prod with the configured policy);  "
            "-p 'dev-*=ReadOnlyAccess' -p 'dev-*=AWSLambda_FullAccess'   (two policies for the matching profiles)."
        ),
    )
    start.add_argument("workspace", help="workspace directory (asks before creating a missing one)")
    start.add_argument("--config", "-c", type=Path, help=f"config file (default: {DEFAULT_CONFIG_PATH})")
    start.add_argument(
        "--permission", "-p", action="append", metavar="PROFILE[=POLICY]",
        help="host AWS profile (name or glob) to include, with the managed policy for its session: "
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
        help="tell Claude the session's policies and rules (a managed CLAUDE.md) and let it ask you for extra AWS "
             "access with `cactus-perm`; you answer y/a/e/n on this terminal (e edits the statements in your editor "
             "first). Default true; false mounts neither",
    )
    start.add_argument(
        "--escalation-guard", "-g", choices=SESSION_ESCALATION_LEVELS, metavar="off|low|medium|high", default=None,
        help="privilege-escalation denies added to this session's inline policy (default from config: off = only the "
             "always-on sts:AssumeRole* deny); each level is a compact set that leaves room for grants",
    )
    start.add_argument(
        "--extension", "-e", action="append", metavar="ID",
        help="extra VS Code extension (publisher.name) for this session, added to the config's `extensions`; repeatable",
    )
    start.add_argument(
        "--tool", "-t", action="append", metavar="PACKAGE",
        help="extra Ubuntu package baked into the tools image for this session, added to the config's `tools` "
             "(a new package set builds a new image once); repeatable",
    )
    start.add_argument(
        "--org", metavar="NAME",
        help="organization settings file to lay over the config "
             f"(<orgs_dir>/NAME.yaml, default dir {DEFAULT_ORGS_DIR}); see `cactus orgs`",
    )
    start.add_argument("--yes", "-y", action="store_true", help="do not ask to confirm the policy table or the new directory")
    start.add_argument("--no-ide", action="store_true", help="do not open VS Code")
    start.set_defaults(func=cmd_start)

    setup = sub.add_parser("setup", help="create ~/.cactus without starting a session")
    setup.set_defaults(func=cmd_setup)

    setup_athena = sub.add_parser(
        "setup-athena",
        help="deploy the Athena table for the organizational CloudTrail in the logging account",
        description="Deploy iam/cactus-athena-audit.yaml into logging_account.profile: a Glue database, a "
                    "CloudTrail table with partition projection, an Athena workgroup and a results bucket. "
                    "The organizational trail and its bucket must already exist.",
    )
    setup_athena.add_argument("--config", "-c", type=Path, help=f"config file (default: {DEFAULT_CONFIG_PATH})")
    setup_athena.add_argument("--org", metavar="NAME", help="organization settings file to use")
    setup_athena.add_argument("--stack-name", default="cactus-athena-audit", help="CloudFormation stack name")
    setup_athena.add_argument("--bucket", help="CloudTrail bucket (default from logging_account.athena.cloudtrail_bucket)")
    setup_athena.add_argument("--organization-id", help="AWS organization id (default from the config)")
    setup_athena.add_argument("--prefix", help="S3 prefix of the trail inside the bucket")
    setup_athena.add_argument("--kms-key-arn", default="", help="KMS key that encrypts the trail, when it is encrypted")
    setup_athena.add_argument("--dry-run", action="store_true", help="print the parameters and the template path, deploy nothing")
    setup_athena.set_defaults(func=cmd_setup_athena)

    orgs = sub.add_parser(
        "orgs", help="list the organization settings files, or select the one to use by default")
    orgs.add_argument("--config", "-c", type=Path, help=f"config file (default: {DEFAULT_CONFIG_PATH})")
    orgs.add_argument("--use", metavar="NAME",
                      help="remember NAME as the organization to use when --org is not given (the UI's switcher "
                           "writes the same file); --use '' forgets it")
    orgs.set_defaults(func=cmd_orgs)

    notifications = sub.add_parser(
        "notifications", help="show the analysis notifications (dangerous actions or security problems)")
    notifications.add_argument("--all", action="store_true", help="include the ones already marked read")
    notifications.add_argument("--mark-read", action="store_true", help="mark them read and exit")
    notifications.set_defaults(func=cmd_notifications)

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
        "--bedrock", type=parse_bool, metavar="true|false", default=None,
        help="also run the cheap Bedrock cross-check on the logging account (default from logging_account.bedrock.enabled)",
    )
    report.add_argument("--no-notify", action="store_true", help="do not raise a UI notification for this run")
    # Used by the automatic analysis (analysis.auto): wait N seconds first, so CloudTrail can catch up.
    report.add_argument("--after", type=int, default=0, help=argparse.SUPPRESS)
    report.set_defaults(func=cmd_report)

    return parser


def cmd_start(args: argparse.Namespace) -> int:
    workspace = resolve_workspace(args.workspace, create=True, assume_yes=args.yes)
    org = selected_org(args)
    no_aws = wants_no_aws(args.permission or [], args.no_aws)
    profiles, permissions = parse_permission_args([] if no_aws else (args.permission or []))
    role_name, roles = parse_role_args(args.role or [])
    if org:
        print(f"Organization settings: {org}")
    config = Config.load(
        config_path=args.config,
        org=org,
        cli_overrides={
            # [] is a real override ("no AWS"); None means "leave the config alone".
            "profiles": [] if no_aws else (profiles or None),
            "role_name": role_name, "roles": roles or None, "region": args.region,
            "ask_access": args.ask_access, "escalation_guard": args.escalation_guard,
            "extensions": args.extension or None, "tools": args.tool or None,
        },
    )
    if permissions or args.policy_file:
        config.policies = apply_cli_policies(config.policies, permissions, args.policy_file or [])
    options = start_options(
        str(workspace), permissions=args.permission, no_aws=no_aws or None,
        policy_files=args.policy_file, roles=args.role,
        region=args.region, ask_access=args.ask_access, escalation_guard=args.escalation_guard,
        extensions=args.extension, tools=args.tool, launch_ide=not args.no_ide,
        config_path=str(args.config) if args.config else None, org=org,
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


def cmd_setup(args: argparse.Namespace) -> int:
    layout = Layout().ensure()
    print(f"Created {layout.base}")
    print("A workspace's .devcontainer/devcontainer.json is generated by `cactus start`.")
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
    if args.bedrock is not None:
        config.logging_account.bedrock.enabled = args.bedrock
    if args.no_notify:
        config.analysis.notify = False
    for what, enabled in (("athena", config.logging_account.athena.enabled),
                          ("bedrock", config.logging_account.bedrock.enabled)):
        if enabled and not config.logging_account.profile:
            raise ValueError(f"--{what} needs logging_account.profile in the config")
    return run_report(args.session_id, config, layout, analyze=not args.no_analysis, rebuild_image=args.build)


def cmd_orgs(args: argparse.Namespace) -> int:
    config = Config.load(config_path=args.config)
    names = list_orgs(config.orgs_dir)

    if args.use is not None:
        wanted = args.use.strip() or None
        if wanted and wanted not in names:
            raise ValueError(f"no organization settings file {wanted!r} in {config.orgs_dir} "
                             f"(found: {', '.join(names) or 'none'})")
        write_active_org(wanted)
        print(f"Using organization {wanted}." if wanted else "No organization selected.")
        return 0

    if not names:
        print(f"No organization settings files in {config.orgs_dir}.")
        print("Create one (same schema as cactus.yaml) and select it with --org <name>.")
        return 0
    active = read_active_org()
    print(f"Organization settings in {config.orgs_dir} (use with --org <name>, or `cactus orgs --use <name>`):")
    for name in names:
        marker = "*" if name == active else " "
        try:
            org_config = Config.load(config_path=args.config, org=name)
        except ValueError as e:
            print(f"{marker} {name}  (unreadable: {e})")
            continue
        logging_account = org_config.logging_account
        backend = "athena" if logging_account.athena_enabled else "cloudtrail lookup"
        print(f"{marker} {name}  profiles={', '.join(org_config.profiles) or 'none'}  role={org_config.role_name}  "
              f"analysis={'auto' if org_config.analysis.auto else 'manual'}  events={backend}")
    if active:
        print(f"\n* is the selected organization; it applies when --org is not given.")
    return 0


def cmd_notifications(args: argparse.Namespace) -> int:
    from .notify import mark_read, read_notifications

    path = Layout().notifications
    if args.mark_read:
        print(f"Marked {mark_read(path)} notification(s) read.")
        return 0
    records = [r for r in read_notifications(path) if args.all or not r.get("read")]
    if not records:
        print("No notifications." if args.all else "No unread notifications.")
        return 0
    for record in records:
        print(f"\n[{record.get('severity', '?')}] {record.get('title', '')}  ({record.get('time', '')})")
        print(f"  session {record.get('session_id', '')}  {record.get('workspace') or ''}")
        for reason in record.get("reasons") or []:
            print(f"  - {reason}")
        if record.get("report_path"):
            print(f"  report: {record['report_path']}")
    return 0


def cmd_setup_athena(args: argparse.Namespace) -> int:
    """Deploy the Athena audit stack into the logging account."""
    from .athenasetup import AthenaSetupError, deploy_stack, stack_parameters

    config = Config.load(config_path=args.config, org=selected_org(args))
    logging_account = config.logging_account
    if not logging_account.profile:
        raise ValueError("logging_account.profile must be set in the config before running setup-athena")
    try:
        parameters = stack_parameters(
            logging_account,
            cloudtrail_bucket=args.bucket,
            organization_id=args.organization_id,
            cloudtrail_prefix=args.prefix,
            kms_key_arn=args.kms_key_arn,
        )
    except AthenaSetupError as e:
        raise ValueError(str(e)) from e

    print(f"Stack {args.stack_name} on profile {logging_account.profile} "
          f"({logging_account.region or 'the profile default region'}):")
    for key, value in parameters.items():
        print(f"  {key} = {value}")
    if args.dry_run:
        print("\n--dry-run: nothing was deployed.")
        return 0
    try:
        return deploy_stack(logging_account, args.stack_name, parameters)
    except AthenaSetupError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def selected_org(args: argparse.Namespace) -> Optional[str]:
    """
    `--org NAME`, else the organization remembered by `cactus orgs --use` (the
    same file the UI's settings window writes). None means the base config alone.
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
