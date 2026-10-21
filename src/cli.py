"""
Command-line interface.

`start` keeps its flags few: the frequent ones have a short form, and related
settings share one flag of KEY=VALUE items (`--budget tokens=N,aws=USD`,
`--egress allowlist,allow=HOST`, `--git token=HOST`, `--scan every=MIN`,
`--with tool=PKG`). Each item is one of the session's own start options (the
names the record in meta.json and the Web UI use), or any other key of that
config section, as `--set` would set it.
"""

import argparse
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from botocore.exceptions import BotoCoreError, ClientError

from .config import (
    ANALYSIS_ENGINES,
    DEFAULT_ROLE_NAME,
    EGRESS_MODES,
    NO_AWS_TOKENS,
    SESSION_ESCALATION_LEVELS,
    Config,
    Layout,
    apply_cli_policies,
    parse_permission_args,
    read_active_org,
    refuse_direct_policies,
    session_direct,
    session_roles,
)
from .agents import AGENTS, NO_AGENT
from .devcontainer import WorkspaceSafetyError
from .host import unsupported_platform
from .launcher import ATTACH_MODES, EDITORS
from .session import Session, SessionError, list_sessions, option_settings, start_options, stop_workspace

# In the order of the help: the everyday command first, the one-off setup last.
COMMANDS = ("start", "stop", "continue", "resume", "schedule", "scan", "channel", "setup", "update")
# `start` options that consume the next token; the shorthand detection must not take that token for the workspace
START_VALUE_OPTIONS = (
    "--permission", "-p", "--role", "-r", "--ask-access", "-a", "--exfiltration-guard", "-x",
    "--escalation-guard", "-g", "--budget", "-b",
    "--with", "-w", "--set", "-s", "--config", "-c", "--agent", "--ide", "--attach", "--egress", "--git", "--scan",
    "--policy-file", "--region", "--org", "--task", "--task-file", "--template",
)
HELP_OPTIONS = ("--help", "-h")
TOP_USAGE = "cactus <command> [options]\n       cactus [start options] <workspace>"
# command -> (its argument, its line in the help), in the help's order
COMMAND_HELP = {
    "start": ("<workspace>", "start a session and open the editor on its container"),
    "stop": ("<workspace>", "stop a workspace's session; a remote one's work comes back"),
    "continue": ("<remote id>", "carry a remote session on, on its stopped instance (now or --at a time)"),
    "resume": ("<session>", "resume a local session's agent stopped at its usage limit (--at, --cancel)"),
    "schedule": ("[list|run|cancel]", "what is scheduled; run: keep running the schedule and phone commands"),
    "scan": ("[<session id>]", "analyse a finished session's activity; no id: the recent sessions"),
    "channel": ("<action>", "Telegram on your mobile device: setup, test, companion"),
    "setup": ("[<file>]", "deploy the cactus role, in one account or an organization"),
    "update": ("", "install the latest release, once you have seen what changes"),
}

# The KEY=VALUE options of `start`: flag -> (its dest, the config section any
# other key is set in, {key: the start option it stands for}).
GROUPED_OPTIONS: dict[str, tuple[str, Optional[str], dict[str, str]]] = {
    "--budget": ("budget", "budget", {"tokens": "token_budget", "aws": "aws_budget"}),
    "--with": ("with_items", None, {"tool": "tools", "ext": "extensions"}),
    "--egress": ("egress", "egress", {"allow": "egress_allow", "deny": "egress_deny", "undeny": "egress_undeny",
                                      "packages": "egress_packages"}),
    "--git": ("git", "git", {"token": "git_credentials", "identity": "git_identity", "ssh_key": "git_ssh_key",  # an option name  # nosec B105
                             "host_config": "git_host_config", "clone": "git_clone", "push_branches": "git_push_branches"}),
    "--scan": ("scan", "analysis", {"after": "report_after", "every": "monitor_every"}),
}
LIST_OPTIONS = ("tools", "extensions", "egress_allow", "egress_deny", "egress_undeny", "git_credentials",
                "git_host_config", "git_push_branches")
NUMBER_OPTIONS = {"token_budget": int, "aws_budget": float, "report_after": int, "monitor_every": int}
# Recorded next to start_options' own, under the names the Web UI's form sends.
RECORDED_OPTIONS = ("egress_allow", "egress_deny", "egress_undeny", "egress_packages", "git_identity",
                    "git_host_config", "git_ssh_key", "git_clone", "git_push_branches")
ITEM_PATTERN = re.compile(r"^([a-z_]+)(\+?=)(.*)$", re.S)
IDENTITY_PATTERN = re.compile(r"^(.+?)\s*<([^<>\s]+)>$")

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

START_EPILOG = f"""\
permissions:
  POLICY is readonly, poweruser, viewonly, admin, securityaudit, a managed
  policy name or an ARN, always within the role's own (cactus setup -p).
  Without =POLICY, the configuration's (ReadOnlyAccess by default). Repeat -p
  for several profiles or policies; -p {NO_AWS_TOKENS[0]} starts without any AWS access.
  :ROLE assumes that role instead of {DEFAULT_ROLE_NAME} in this profile (-r: every
  profile). /n at the end assumes the profile's own role (its role_arn, from
  its source_profile) with the session policy and no cactus role: no ceiling
  but that role's (-n: every profile). With :ROLE, that role of the profile's
  account instead; /n@SOURCE, the host profile that assumes it (an SSO
  profile then stands for its account):
    -p 'acme-*:OrganizationAccountAccessRole=readonly/n@acme-management'
  Prefer a deployed cactus role. Discouraged: /d alone (-p PROFILE/d, --direct:
  every profile) hands over the profile's own credentials, with no session
  policy, permission requests or revocation.

KEY=VALUE options (-b, -w, --egress, --git, --scan):
  Items separated by commas, or the option repeated. 0 turns a budget or a
  scan off; -NAME in -w leaves a built-in tool or extension out. Any other
  key of the section is set as with -s: --egress analysis=false is
  -s egress.analysis=false. -s sets any configuration key, VALUE in YAML;
  KEY+=VALUE adds to a list.

examples:
  cactus ~/proj -p dev=poweruser -p prod
  cactus ~/proj -p dev:TeamRole=readonly -p mgmt=readonly/n
  cactus ~/proj --agent codex --egress allowlist,allow=example.com
  cactus ~/proj -b tokens=500000,aws=5 --scan after=5,every=15
  cactus ~/proj --git 'token=github.com,identity=Ada <ada@example.com>'

cactus <workspace> is short for cactus start <workspace>. Docs: docs/cli.md"""

SETUP_EPILOG = """\
ceilings:
  The POLICY after = becomes the role's own managed policy, the most any
  session in that account can ever do: readonly, poweruser, viewonly, admin,
  a managed policy name, an ARN, or a JSON file. It is never optional.
  Who may assume the role (-t), the region and the organization id are read
  from the deploying profile and shown before anything is deployed.

examples:
  cactus setup -p my-sandbox=poweruser
  cactus setup -p my-sandbox:TeamRole=readonly
  cactus setup -m org-management -o ou-abcd-dev00000=poweruser \\
               -o ou-abcd-prod0000=readonly -a org-logging=my-org-trail
  cactus setup examples/setup/teams.yaml

remote sessions, the role way (docs/remote.md):
  cactus setup -p my-sandbox=poweruser --remote my-ec2=CactusRemoteHost
                                     the instances' role, in my-ec2's account, first; then the role trusting it
  cactus setup remote --remote my-ec2 --roles-in org-management
                                     the instances' role; roles deployed before, updated to trust it

Running it again applies the changes. Docs: docs/aws-setup.md"""


def print_banner(stream=None) -> None:
    """The cactus, in green on a terminal that takes colours (NO_COLOR is respected)."""
    stream = stream or sys.stdout
    color = stream.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"
    print(f"\033[32m{BANNER}\033[0m" if color else BANNER, file=stream)


def top_help() -> str:
    """`cactus` alone, or --help: the commands first, each with its argument, then how to read on."""
    width = max(len(f"{name} {arg}") for name, (arg, _) in COMMAND_HELP.items()) + 2
    rows = "\n".join(f"  {f'{name} {arg}':<{width}}{text}" for name, (arg, text) in COMMAND_HELP.items())
    return (f"usage: {TOP_USAGE}\n\n"
            "Run a coding agent (Claude Code, Codex) in a devcontainer with temporary, restricted\n"
            f"AWS credentials.\n\ncommands:\n{rows}\n\n"
            "cactus <workspace> is short for cactus start <workspace>.\n"
            "cactus <command> -h lists a command's options. Docs: docs/cli.md")


def main(argv: Optional[list[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in HELP_OPTIONS:
        print_banner()
        print(top_help())
        return 0
    args = build_parser().parse_args(normalize_argv(argv))
    if reason := unsupported_platform():
        print(f"Error: {reason}", file=sys.stderr)
        return 1
    if args.command != "stop":
        print_remote_notices()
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
    index = first_positional(argv)
    if index is None:
        has_options = any(token not in HELP_OPTIONS for token in argv)
        return ["start", *argv] if has_options else argv
    return argv if argv[index] in COMMANDS else ["start", *argv]


def first_positional(argv: list[str]) -> Optional[int]:
    """The index of the first positional token, or None."""
    value_next = False
    for index, token in enumerate(argv):
        if value_next:  # the option's value
            value_next = False
        elif token == "--":  # an argument separator  # nosec B105
            return index + 1 if index + 1 < len(argv) else None
        elif token in START_VALUE_OPTIONS:
            value_next = True
        elif not token.startswith("-"):
            return index
    return None


class HelpFormatter(argparse.RawDescriptionHelpFormatter):
    """
    One line per option where the terminal allows: `-p, --permission
    PROFILE[=POLICY]` instead of argparse's `-p PROFILE[=POLICY], --permission
    PROFILE[=POLICY]`, aliases left out. The description and the epilog keep
    their own layout, a short man page's.
    """

    def __init__(self, prog: str) -> None:
        super().__init__(prog, max_help_position=38)

    def _format_action_invocation(self, action: argparse.Action) -> str:
        if not action.option_strings:
            return super()._format_action_invocation(action)
        short = [s for s in action.option_strings if not s.startswith("--")][:1]
        names = ", ".join(short + [s for s in action.option_strings if s.startswith("--")][:1])
        if action.nargs == 0:
            return names
        return f"{names} {self._format_args(action, self._get_default_metavar_for_optional(action))}"


def _command(sub: Any, name: str, **kwargs: Any) -> argparse.ArgumentParser:
    """A subcommand with the house formatter, abbreviations off (--policy must not mean --policy-file)."""
    return sub.add_parser(name, formatter_class=HelpFormatter, allow_abbrev=False, add_help=False, **kwargs)


def _help_option(parser: argparse.ArgumentParser) -> None:
    """-h last: the options that matter come first."""
    parser.add_argument("-h", "--help", action="help", help="show this help")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cactus", usage=TOP_USAGE, allow_abbrev=False, add_help=False)
    parser.format_help = lambda: top_help() + "\n"  # laid out by hand: the commands first
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")
    _help_option(parser)

    start = _command(
        sub, "start", help=COMMAND_HELP["start"][1],
        usage="cactus start [options] <workspace>",
        description="Start a session on <workspace> and open the editor on its container, with the coding\n"
                    "agent in it. Each option changes the configuration (~/.cactus/cactus.yaml, the Web UI's\n"
                    "Settings) for this session only.",
        epilog=START_EPILOG,
    )
    start.add_argument("workspace", help="the project directory (asks before creating a missing one)")
    start.add_argument("-p", "--permission", action="append", metavar="PROFILE[:ROLE][=POLICY][/n[@SOURCE]]",
                       help="host AWS profile (name or glob), its role and session policy")
    start.add_argument("-r", "--role", action="append", metavar="ROLE",
                       help=f"IAM role to assume in every profile (default {DEFAULT_ROLE_NAME})")
    start.add_argument("-n", "--no-role", action="store_true",
                       help="assume each profile's own role, not the cactus role (/n for one profile)")
    start.add_argument("--direct", action="store_true",
                       help="discouraged: each profile's own credentials, with no session policy, permission "
                            "requests or revocation (/d for one profile)")
    start.add_argument("-a", "--ask-access", type=parse_bool, metavar="true|false", default=None,
                       help="the agent may ask you for more AWS access (on by default)")
    start.add_argument("-x", "--exfiltration-guard", type=parse_bool, metavar="true|false", default=None,
                       help="deny moving data out of the account through AWS (off by default)")
    start.add_argument("-g", "--escalation-guard", choices=SESSION_ESCALATION_LEVELS, metavar="LEVEL", default=None,
                       help=f"privilege-escalation denies: {', '.join(SESSION_ESCALATION_LEVELS)}")
    start.add_argument("-b", "--budget", action="append", metavar="KEY=VALUE,...",
                       help="tokens=N, aws=USD (estimated), enforce=true|false")
    start.add_argument("-w", "--with", dest="with_items", action="append", metavar="KEY=VALUE,...",
                       help="tool=PACKAGE (tools image), ext=PUBLISHER.NAME (editor)")
    start.add_argument("-s", "--set", dest="settings", action="append", metavar="KEY=VALUE",
                       help="any configuration key, for this session")
    start.add_argument("-c", "--config", type=Path, metavar="PATH", help="configuration file (default ~/.cactus/cactus.yaml)")
    start.add_argument("-y", "--yes", action="store_true", help="do not ask to confirm the policies or a new workspace")
    start.add_argument("--agent", action="append", metavar="NAME[,NAME]", default=None,
                       help=f"{', '.join(sorted(AGENTS))}, or {NO_AGENT}: the editor's own AI")
    start.add_argument("--ide", choices=sorted(EDITORS), metavar="NAME", default=None,
                       help=f"the editor: {', '.join(EDITORS)}")
    start.add_argument("--attach", choices=ATTACH_MODES, metavar="WAY", default=None,
                       help="how the editor attaches: ssh (default), or dev-container (VS Code, Cursor: it forwards "
                            "your SSH agent and credentials into the container)")
    start.add_argument("--egress", action="append", metavar="MODE,KEY=VALUE,...",
                       help=f"{'|'.join(EGRESS_MODES)}, allow|deny|undeny=HOST, packages=BOOL, upstream=URL")
    start.add_argument("--git", action="append", metavar="KEY=VALUE,...",
                       help="token=HOST|none, identity=host|none|NAME <EMAIL>, ssh_key=false, host_config=KEY, "
                            "clone=BOOL, push_branches=GLOB")
    start.add_argument("--scan", action="append", metavar="KEY=VALUE,...",
                       help="after=MIN (when the session ends), every=MIN (while it runs)")
    start.add_argument("--policy-file", action="append", metavar="[PROFILE=]PATH",
                       help="inline JSON policy, for the matching profiles or all")
    start.add_argument("--region", metavar="REGION", help="STS region (default: each profile's)")
    start.add_argument("--org", metavar="NAME",
                       help="organization settings (default: the Web UI's choice; '' for the main config alone)")
    start.add_argument("--no-ide", action="store_true", help="do not open the editor")
    start.add_argument("--remote", action="store_true",
                       help="run on an EC2 instance (remote:), the agent working alone on --task")
    start.add_argument("--task", metavar="TEXT", help="--remote: the agent's first instruction")
    start.add_argument("--task-file", type=Path, metavar="PATH", help="--remote: the first instruction, from a file")
    start.add_argument("--continue", dest="continue_session", action="store_true",
                       help="--remote: carry on the workspace's last conversation (a running session is stopped first)")
    start.add_argument("--template", metavar="NAME",
                       help="--remote: a template of remote.templates (repositories, tools, image, setup)")
    start.add_argument("--new-folder", action="store_true",
                       help="--remote: <workspace> is a new folder (a bare name: under remote.folders), made here "
                            "only when the work comes back; nothing of this computer's is sent")
    _help_option(start)
    start.set_defaults(func=cmd_start)

    carry = _command(sub, "continue", help=COMMAND_HELP["continue"][1],
                     usage="cactus continue [options] <remote id | workspace>",
                     description="Carry a remote session on where its work is: its stopped instance started again,\n"
                                 "checked as Bring back checks it, given new credentials and a new token for its\n"
                                 "bot, and its agent resumed in the same conversation. --at schedules it: run by\n"
                                 "the Web UI's server (cactus-ui) or cactus schedule run, whichever runs then.",
                     epilog="Docs: docs/remote.md")
    carry.add_argument("target", help="the remote session's id, or its workspace")
    carry.add_argument("--at", metavar="TIME", help="HH:MM, +2h, or a date and time: when (default now)")
    carry.add_argument("--task", metavar="TEXT", help="the agent's instruction (default: carry on where it left off)")
    carry.add_argument("-c", "--config", type=Path, metavar="PATH", help="configuration file (default ~/.cactus/cactus.yaml)")
    carry.add_argument("-y", "--yes", action="store_true", help="do not ask")
    _help_option(carry)
    carry.set_defaults(func=cmd_continue)

    resume = _command(sub, "resume", help=COMMAND_HELP["resume"][1],
                      usage="cactus resume [options] <session id | workspace>",
                      description="A local session whose agent stopped at its plan's usage limit: resume it when\n"
                                  "the limit resets (the default), at --at TIME, now (--at now), or --cancel a\n"
                                  "resume set. The session's own process does it, in its container.",
                      epilog="Docs: docs/agents-and-editors.md")
    resume.add_argument("target", help="the session's id, or its workspace")
    resume.add_argument("--at", metavar="TIME", help="HH:MM, +2h, now, or a date and time")
    resume.add_argument("--cancel", action="store_true", help="cancel the resume set")
    _help_option(resume)
    resume.set_defaults(func=cmd_resume)

    schedule = _command(sub, "schedule", help=COMMAND_HELP["schedule"][1],
                        usage="cactus schedule [list | run | cancel <job>]",
                        description="The remote sessions scheduled to continue (cactus continue --at), the new\n"
                                    "sessions scheduled in the Web UI (Schedule > New), and with `run`, the process\n"
                                    "that runs them (remote starts only: a local one needs the Web UI's server); it\n"
                                    "also reads your cactus chat's commands (channel.commands). The Web UI's server\n"
                                    "(cactus-ui) does the same while it runs.",
                        epilog="Docs: docs/remote.md")
    schedule.add_argument("action", nargs="?", default="list", choices=("list", "run", "cancel"), metavar="action")
    schedule.add_argument("job", nargs="?", help="cancel: the job's id, or its remote session's")
    schedule.add_argument("-c", "--config", type=Path, metavar="PATH", help="configuration file (default ~/.cactus/cactus.yaml)")
    _help_option(schedule)
    schedule.set_defaults(func=cmd_schedule)

    stop = _command(sub, "stop", help=COMMAND_HELP["stop"][1], usage="cactus stop [options] <workspace>",
                    description="Stop the session running on <workspace>. A remote session (start --remote) is\n"
                                "stopped on its instance, its work and records come back (you are asked before\n"
                                "they touch the folder), and its instance is terminated.",
                    epilog="Docs: docs/remote.md")
    stop.add_argument("workspace", help="the session's workspace directory, or a remote session's id")
    stop.add_argument("--discard", action="store_true",
                      help="a remote session: terminate its instance without bringing anything back")
    stop.add_argument("-y", "--yes", action="store_true", help="a remote session: do not ask")
    _help_option(stop)
    stop.set_defaults(func=cmd_stop)

    scan = _command(
        sub, "scan", help=COMMAND_HELP["scan"][1],
        usage="cactus scan [options] [<session id>]",
        description="Collect a finished session's AWS activity (CloudTrail) and chat, check them, and have a\n"
                    "model analyse them in the sandbox: the session's activity report. Without an id, the\n"
                    "recent sessions.",
        epilog="Docs: docs/reports.md",
    )
    scan.add_argument("session_id", nargs="?", metavar="session id", help="the session (omit to list recent sessions)")
    scan.add_argument("-c", "--config", type=Path, metavar="PATH", help="configuration file (default ~/.cactus/cactus.yaml)")
    scan.add_argument("--level", choices=("critical", "medium", "low"), metavar="LEVEL",
                      help="critical (default), medium, or low: read events too")
    scan.add_argument("--no-analysis", action="store_true", help="evidence and rule-based findings only, no model")
    scan.add_argument("--engine", choices=ANALYSIS_ENGINES, metavar="ENGINE", default=None,
                      help="claude or codex (the sandbox), or bedrock (Amazon Nova on analysis.profile)")
    scan.add_argument("--athena", type=parse_bool, metavar="true|false", default=None,
                      help="the organization trail through Athena, not CloudTrail LookupEvents")
    scan.add_argument("--org", metavar="NAME", help="organization settings (default: the Web UI's choice)")
    scan.add_argument("--no-notify", action="store_true", help="do not raise a notification")
    scan.add_argument("--build", action="store_true", help="rebuild the analysis image")
    # Used by the automatic scan (analysis.auto_minutes): wait N seconds first, so CloudTrail can catch up.
    scan.add_argument("--after", type=int, default=0, help=argparse.SUPPRESS)
    _help_option(scan)
    scan.set_defaults(func=cmd_scan)

    channel = _command(
        sub, "channel", help=COMMAND_HELP["channel"][1],
        usage="cactus channel <setup|test|companion|bots> [options]",
        description="Telegram on your mobile device (channel:): local sessions' notifications, and for remote sessions\n"
                    "the agent's replies, your next instruction, permission requests and commands.\n"
                    "  setup      your bot's token, then pair this computer with your chat\n"
                    "             (--totp: an authenticator app for the high-risk answers)\n"
                    "  test       send a test message\n"
                    "  companion  pair the companion, to sign in to AWS from the mobile device: its page hosted\n"
                    "             in remote.profile's account the first time, its QR code, and the button that\n"
                    "             opens it in your cactus chat (remote.mobile_signin; --new-key: replace its key)\n"
                    "  bots       the session bots your cactus bot made for remote sessions (--remove: give up\n"
                    "             those no session uses, then delete them in @BotFather)",
        epilog="Docs: docs/telegram.md",
    )
    channel.add_argument("action", choices=("setup", "test", "companion", "bots"), metavar="action")
    channel.add_argument("--totp", action="store_true", help="setup: also an authenticator app (a new seed)")
    channel.add_argument("--new-token", action="store_true", help="setup: ask for the bot's token again")
    channel.add_argument("--new-key", action="store_true", help="companion: a new key (pair the companion again)")
    channel.add_argument("--remove", action="store_true", help="bots: give up the session bots no session uses")
    channel.add_argument("-c", "--config", type=Path, metavar="PATH", help="configuration file (default ~/.cactus/cactus.yaml)")
    _help_option(channel)
    channel.set_defaults(func=cmd_channel)

    setup = _command(
        sub, "setup", help=COMMAND_HELP["setup"][1],
        usage="cactus setup [options] [<file>]",
        description="Deploy the IAM role the agent assumes (templates/cactus-agent-role.yaml): a CloudFormation\n"
                    "stack in one account (-p), or StackSets on organizational units (-m and -o), and\n"
                    "optionally the Athena table over the organization trail (-a). A setup file says the\n"
                    "same and more (several roles, single accounts of an OU, source identity).",
        epilog=SETUP_EPILOG,
    )
    setup.add_argument("file", type=Path, nargs="?",
                       help="a setup file (YAML), instead of the options; or `remote`: what remote sessions need")
    setup.add_argument("-p", "--permission", metavar="PROFILE[:ROLE]=POLICY",
                       help="deploy in this profile's account; POLICY is the role's ceiling")
    setup.add_argument("-m", "--management", metavar="PROFILE",
                       help="StackSets from the management or delegated admin account")
    setup.add_argument("-o", "--ou", action="append", metavar="OU=POLICY",
                       help="organizational unit (ou-..., or the root r-...) and its ceiling")
    setup.add_argument("-a", "--athena", metavar="[PROFILE=]BUCKET",
                       help="the Athena table over the trail's bucket (log archive account)")
    setup.add_argument("-t", "--trust", dest="trust", metavar="PERMISSION_SET|ARN",
                       help="who may assume the role (* matches in an ARN)")
    setup.add_argument("-r", "--role", metavar="NAME",
                       help=f"the role's name (default {DEFAULT_ROLE_NAME}, the config's role_name)")
    setup.add_argument("-y", "--yes", action="store_true", help="do not ask to confirm the plan")
    setup.add_argument("-c", "--config", type=Path, metavar="PATH", help="configuration file, for orgs_dir")
    setup.add_argument("--region", metavar="REGION", help="the stacks' region (default: the deploying profile's)")
    setup.add_argument("--org", metavar="NAME",
                       help="write the client settings to ~/.cactus/orgs/NAME.yaml")
    setup.add_argument("--profile", metavar="PROFILE", help="the profile that deploys (overrides a setup file's)")
    setup.add_argument("--remote", metavar="PROFILE[=ROLE]|ROLE_ARN",
                       help="remote sessions, the role way: deploy the instances' role ROLE (default CactusRemoteHost) "
                            "in that profile's account first, or name one deployed before, and have the roles trust it")
    setup.add_argument("--prepare", action="store_true",
                       help="setup remote: make once what remote sessions need in the remote profile's account (the "
                            "network with --network, the endpoint; with --keep-nat, --keep-disk-key, --image what "
                            "costs, kept)")
    setup.add_argument("--network", choices=("config", "public", "private"),
                       help="setup remote --prepare: remote.subnet as it is (default), or a VPC of cactus's, public or "
                            "private, whose subnet is then written to the config")
    setup.add_argument("--keep-nat", action="store_true",
                       help="setup remote --prepare: keep the private network's NAT gateway (else one per start)")
    setup.add_argument("--keep-disk-key", action="store_true",
                       help="setup remote --prepare: keep a disk key (else one per session)")
    setup.add_argument("--image", action="store_true",
                       help="setup remote --prepare: build an image (AMI) with the tools preinstalled")
    setup.add_argument("--image-agents", metavar="AGENT,...",
                       help="setup remote --prepare --image: the agents whose tools images it holds (claude-code, "
                            "codex, editor; default: the settings')")
    setup.add_argument("--image-template", metavar="NAME",
                       help="setup remote --prepare --image: build it for this template of remote.templates (its "
                            "base image and tools), kept apart from the general image")
    setup.add_argument("--cleanup", action="store_true",
                       help="setup remote: list what cactus keeps for remote sessions in the remote profile's account "
                            "(endpoint, security groups, disk key, leftovers) and remove what no session needs")
    setup.add_argument("--roles-in", action="append", metavar="PROFILE",
                       help="setup remote: also update the cactus roles that profile deployed (stacks, StackSets) "
                            "to trust the instances' role; the remote profile's own are always looked for")
    setup.add_argument("--dry-run", action="store_true", help="show the plan and the client settings, deploy nothing")
    _help_option(setup)
    setup.set_defaults(func=cmd_setup)

    update = _command(
        sub, "update", help=COMMAND_HELP["update"][1], usage="cactus update [--check] [-y]",
        description="Fetch the releases, check the newest one's signature against the signers of the version\n"
                    "installed, show what changes and, once you say yes, install it. Nothing runs on its own.",
    )
    update.add_argument("--check", action="store_true", help="only say whether a newer release exists")
    update.add_argument("-y", "--yes", action="store_true", help="do not ask before installing")
    update.add_argument("-c", "--config", type=Path, metavar="PATH", help="configuration file (default ~/.cactus/cactus.yaml)")
    _help_option(update)
    update.set_defaults(func=cmd_update)

    return parser


def cmd_start(args: argparse.Namespace) -> int:
    print_banner()
    grouped, group_settings = grouped_options(args)  # before the workspace: a typo creates no directory
    if args.new_folder or args.template:
        if not args.remote:
            raise ValueError("--new-folder and --template are for --remote sessions")
    if args.new_folder:
        workspace = new_folder_arg(args)
    else:
        workspace = resolve_workspace(args.workspace, create=True, assume_yes=args.yes)
    org = selected_org(args)
    no_aws = wants_no_aws(args.permission or [])
    agents = agent_args(args.agent)
    profiles, permissions = parse_permission_args([] if no_aws else (args.permission or []))
    role_name, roles, no_role = session_roles(args.role or [], [] if no_aws else (args.permission or []),
                                              args.no_role)
    direct = session_direct(args.role or [], [] if no_aws else (args.permission or []), args.no_role,
                            args.direct and not no_aws)
    if org:
        print(f"Organization settings: {org}")
    settings = [*(args.settings or []), *group_settings]
    recorded = {key: grouped[key] for key in RECORDED_OPTIONS if key in grouped}
    config = Config.load(
        config_path=args.config,
        org=org,
        settings=option_settings({**recorded, "settings": settings}),
        cli_overrides={
            # [] is a real override ("no AWS"); None means "leave the config alone".
            "profiles": [] if no_aws else (profiles or None),
            "role_name": role_name, "roles": roles or None, "no_role": no_role, "direct": direct,
            "region": args.region,
            "ask_access": args.ask_access, "escalation_guard": args.escalation_guard,
            "exfiltration_guard": args.exfiltration_guard,
            "extensions": grouped.get("extensions"), "tools": grouped.get("tools"), "egress": grouped.get("egress"),
            "analysis": analysis_overrides(grouped.get("report_after"), grouped.get("monitor_every")),
            "budget": budget_overrides(grouped.get("token_budget"), grouped.get("aws_budget")),
            "agent": agents, "ide": args.ide, "attach": args.attach,
        },
    )
    refuse_direct_policies(config, [] if no_aws else (args.permission or []), args.policy_file or [])
    if permissions or args.policy_file:
        config.policies = apply_cli_policies(config.policies, permissions, args.policy_file or [])
    if grouped.get("git_ssh_key") and config.git.ssh_key is None:
        raise ValueError("--git ssh_key=true: the config sets no git.ssh_key")
    if "git_credentials" in grouped:
        config.keep_git_tokens(grouped["git_credentials"])
    from . import updates  # a newer release: one line, from the last check; the next one runs in the background
    if line := updates.notice(config):
        print(line)
    updates.check_in_background(config)
    options = start_options(
        str(workspace), permissions=args.permission, no_aws=no_aws or None,
        policy_files=args.policy_file, roles=args.role, no_role=args.no_role or None, direct=args.direct or None,
        region=args.region, ask_access=args.ask_access, escalation_guard=args.escalation_guard,
        exfiltration_guard=args.exfiltration_guard,
        extensions=grouped.get("extensions"), tools=grouped.get("tools"), egress=grouped.get("egress"),
        launch_ide=not args.no_ide, config_path=str(args.config) if args.config else None,
        org=org if org or args.org is None else "",  # "" recorded, so Start again keeps "no organization"
        report_after=grouped.get("report_after"), monitor_every=grouped.get("monitor_every"),
        token_budget=grouped.get("token_budget"), aws_budget=grouped.get("aws_budget"),
        agent=(agents[0] if len(agents) == 1 else agents) if agents else None, ide=args.ide, attach=args.attach,
        settings=settings, git_credentials=grouped.get("git_credentials"),
    )
    options.update(recorded)  # as the Web UI records them, so its Start again shows them in their fields
    if args.remote:
        return start_remote(args, config, workspace, options)
    if args.task or args.task_file or args.continue_session:
        raise ValueError("--task and --continue are for --remote sessions; a local session takes its instructions "
                         "in the editor")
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


def start_remote(args: argparse.Namespace, config: Config, workspace: Path, options: dict[str, Any]) -> int:
    """`start --remote`: the session on an instance (remote.py); this computer can then be closed."""
    from .remote import RemoteError, launch

    if args.task_file:
        try:
            task = args.task_file.read_text(encoding="utf-8")
        except OSError as e:
            raise ValueError(f"--task-file: {e}") from e
    else:
        task = args.task or ""
    template = config.remote.template_named(args.template)  # ValueError for a name the settings lack
    if not task.strip() and not (template and template.task):
        raise ValueError("--remote needs the agent's first instruction: --task TEXT or --task-file PATH")
    layout = Layout()
    if args.new_folder and args.continue_session:
        raise ValueError("--continue carries a local conversation on: a new folder has none")
    try:
        carry_on = continue_locally_started(config, layout, workspace) if args.continue_session else None
        options.update({"template": args.template, "new_folder": workspace.name if args.new_folder else None})
        launch(config, layout, workspace, task.strip(), options, carry_on=carry_on,
               confirm_send=lambda plan: args.yes or input("Start the instance and send these files? [y/N] ")
               .strip().lower() in ("y", "yes"), template=args.template, new_folder=args.new_folder)
    except RemoteError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (ClientError, BotoCoreError) as e:
        print(f"AWS error: {e}", file=sys.stderr)
        return 1
    return 0


def new_folder_arg(args: argparse.Namespace) -> Path:
    """--new-folder: a path that must not exist yet, or a bare name under remote.folders."""
    from .remote import RemoteError, new_folder_path

    name = args.workspace
    if "/" not in name and not name.startswith("~"):
        config = Config.load(config_path=args.config, org=selected_org(args))
        try:
            return new_folder_path(config, name)
        except RemoteError as e:
            raise ValueError(str(e)) from e
    folder = Path(name).expanduser().resolve()
    if folder.exists():
        raise ValueError(f"--new-folder: {folder} exists already")
    return folder


def remote_target(layout: Layout, target: str) -> str:
    """A remote session's id, or the workspace of an open one on this computer."""
    from .remote import OPEN_STATUSES, REMOTE_ID_PATTERN, list_states

    if REMOTE_ID_PATTERN.match(target):
        return target
    workspace = str(Path(target).expanduser().resolve())
    found = [s.id for s in list_states(layout) if s.workspace == workspace and s.status in OPEN_STATUSES
             and s.instance_id]
    if not found:
        raise ValueError(f"no remote session with work on its instance for {workspace}")
    return found[0]


def cmd_continue(args: argparse.Namespace) -> int:
    from .limits import hhmm, parse_when
    from .remote import RemoteError, continue_session
    from .schedule import add_job, waiting_for

    print_banner()
    layout = Layout()
    target = remote_target(layout, args.target)
    if args.at and args.at.strip().lower() != "now":
        job = add_job(layout, target, parse_when(args.at), args.task or "", by="cli",
                      config=str(args.config.resolve()) if args.config else None)
        print(f"{target} continues at {hhmm(job.when)} ({job.id}).")
        print("It runs if the Web UI's server (cactus-ui) or `cactus schedule run` is "
              "running then; otherwise as soon as one starts (within a day). cactus schedule cancel "
              f"{job.id} cancels it.")
        return 0
    config = Config.load(config_path=args.config, org=selected_org(args))
    if waiting_for(layout, target):
        print(f"A scheduled continuation of {target} is set too: it is cancelled, since it continues now.")
        from .schedule import cancel_job
        cancel_job(layout, target)
    try:
        continue_session(config, layout, target, args.task or "",
                         confirm_send=lambda _plan: args.yes or input("Start the instance and continue it? [y/N] ")
                         .strip().lower() in ("y", "yes"))
    except RemoteError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (ClientError, BotoCoreError) as e:
        print(f"AWS error: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    from .devcontainer import workspace_hash
    from .limits import hhmm, load_state, parse_when, write_request
    from .session import read_active

    layout = Layout()
    session_id = args.target
    if not re.match(r"^[\w-]{1,64}$", session_id) or not layout.session_dir(session_id).is_dir():
        active = read_active(layout.active_file(workspace_hash(str(Path(args.target).expanduser().resolve()))))
        session_id = str((active or {}).get("session_id") or "")
    session_dir = layout.session_dir(session_id) if session_id else None
    if session_dir is None or not session_dir.is_dir() or not (layout.session_dir(session_id) / "meta.json").exists():
        raise ValueError(f"no running session for {args.target}")
    if args.cancel:
        write_request(session_dir, "cancel", by="cli")
        print("Cancelled (the session's process applies it within seconds).")
        return 0
    state = load_state(session_dir) or {}
    if args.at:
        at = parse_when(args.at)
    else:
        limit = state.get("limit") or {}
        if not limit:
            raise ValueError("its agent has not reached a usage limit in this session: --at TIME to resume it anyway")
        from .limits import LimitHit
        resets = datetime.fromisoformat(limit["resets_at"]) if limit.get("resets_at") else None
        at = LimitHit(agent=str(limit.get("agent", "")), resets_at=resets).resume_at()
    write_request(session_dir, "schedule", at, by="cli")
    print(f"The agent resumes at {hhmm(at)} (the session's process applies it within seconds).")
    return 0


def cmd_schedule(args: argparse.Namespace) -> int:
    from .limits import hhmm
    from .schedule import Runner, cancel_job, load_jobs

    layout = Layout()
    if args.action == "cancel":
        if not args.job:
            raise ValueError("cancel: the job's id, or its remote session's")
        job = cancel_job(layout, args.job)
        print(f"Cancelled {job.id} ({_job_what(job)})." if job else "No such scheduled job.")
        return 0 if job else 1
    if args.action == "run":
        runner = Runner(layout, lambda: Config.load(config_path=args.config, org=selected_org(args)),
                        start_session=_remote_starts())
        if not runner.acquire():
            print("Another cactus process runs the schedule already (cactus-ui, or another cactus schedule run).",
                  file=sys.stderr)
            return 1
        runner.release()
        if not runner.start():
            return 1
        print("Running the schedule" + (" and your cactus chat's commands" if Config.load(
            config_path=args.config, org=selected_org(args)).channel.commands else "") + ". Ctrl+C stops it.")
        try:
            while runner._thread is not None and runner._thread.is_alive():
                runner._thread.join(timeout=1)
        except KeyboardInterrupt:
            runner.stop()
        return 0
    jobs = load_jobs(layout)
    if not jobs:
        print("Nothing scheduled.")
        return 0
    for job in sorted(jobs, key=lambda j: j.at):
        print(f"  {job.id}  {job.status:<9}  {_job_what(job)}  at {hhmm(job.when)}"
              + (f"  ({job.detail})" if job.detail else ""))
    return 0


def _job_what(job: Any) -> str:
    return f"start {job.where} {job.target}" if job.kind == "start" else f"continue {job.target}"


def _remote_starts() -> Optional[Callable[..., str]]:
    """
    The scheduled new sessions this runner can start: the remote ones, with
    the Web UI's parser of their options (installed with cactus[ui]). A local
    one fails with why: only the Web UI's server answers its requests.
    """
    try:
        from api.schedule_runner import start_session
    except ImportError:
        return None
    return lambda job, say: start_session(job, say, local=False)


def continue_locally_started(config: Config, layout: Layout, workspace: Path) -> Callable[[], Any]:
    """
    --continue: the workspace's last conversation must exist (checked now);
    what `launch` calls once the plan's checks passed and the user said yes:
    the workspace's session stopped if it runs, and that conversation read,
    as it is once the session is over.
    """
    from .devcontainer import workspace_hash
    from .remote import RemoteError, find_handoff, remote_agent

    remote_agent(config)
    ws_hash = workspace_hash(str(workspace))

    def conversation() -> Any:
        handoff = find_handoff(layout, ws_hash, config.agent_records[0])
        if handoff is None:
            raise RemoteError(f"--continue: no conversation of {config.agent_records[0].title} on this workspace to "
                              f"carry on (a session of the editor's own AI has none cactus can resume)")
        return handoff

    conversation()

    def carry_on() -> Any:
        if layout.active_file(ws_hash).exists():
            print("Stopping the session running on this workspace, so the remote one starts from its files...")
            if not stop_workspace(str(workspace), layout):
                raise RemoteError("the running session did not stop: stop it, then start the remote one")
        return conversation()

    return carry_on


def print_remote_notices() -> None:
    """Remote sessions whose work is still on their instance: said whenever cactus runs, until fetched."""
    try:
        from .remote import pending_notices
        for line in pending_notices(Layout()):
            print(line, file=sys.stderr)
    except Exception:  # nosec B110: a reminder must never stop a command
        pass


def cmd_channel(args: argparse.Namespace) -> int:
    import getpass
    import shutil
    import subprocess

    from . import totp
    from .channel import ChannelError, ChannelStore, connect, provider

    store = ChannelStore(Layout().channel)
    try:
        loaded = Config.load(config_path=args.config)
        service = provider(loaded.channel.type or "telegram")
        if args.action == "companion":
            return companion_pairing(store, service, args.new_key, loaded)
        if args.action == "bots":
            return session_bots(store, args.remove)
        if args.action == "test":
            messenger = connect(service.type, store)
            messenger.send("cactus: a test message from your computer.")
            print(f"Sent to {messenger.pairing.username or messenger.pairing.chat} on {service.title}.")
            return 0
        secret = None
        if args.new_token or store.secret(service) is None:
            print(service.secret_help[0].upper() + service.secret_help[1:])
            secret = getpass.getpass(f"{service.secret_label} (not shown): ")
        start = service.begin(store, secret)
        print(f"\n{service.title}: {start.instructions} Waiting up to 3 minutes...")
        pairing = service.finish(store, start)
        print(f"Paired with {pairing.username or pairing.user} on {service.title}.")
        if args.totp:
            seed = totp.new_seed()
            uri = totp.provisioning_uri(seed, pairing.bot or service.type)
            print("\nAdd this to your authenticator app (scan it, or type the key):")
            if shutil.which("qrencode"):  # on stdin: the seed stays out of the process list
                subprocess.run(["qrencode", "-t", "ANSIUTF8"], input=uri.encode(), check=False)
            else:
                print("  (no QR code: install qrencode to scan one, apt install qrencode or brew install qrencode)")
            print(f"  key: {seed}\n  link: {uri}")
            code = input("Then the code it shows, to check: ").strip()
            if totp.verify(seed, code) is None:
                print("That code does not match: the authenticator was not saved. Run cactus channel setup --totp "
                      "again.", file=sys.stderr)
                return 1
            store.save_totp_seed(seed)
            print("Authenticator saved: high-risk requests from your mobile device now need a code from it "
                  "(channel.totp; false turns it off).")
        print(f"\nIn the config (or the Web UI's Settings): channel.type: {service.type}.")
        return 0
    except ChannelError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def companion_pairing(store: Any, service: Any, new_key: bool, config: Config) -> int:
    """
    `cactus channel companion`: the companion's page hosted in the account of
    remote.profile (made the first time, once asked), then the QR code the
    companion scans, with a key shared with this computer and the Identity
    Center portals of the AWS config, shown on this screen only (it never
    goes through a chat); and the cactus chat's menu button and a Pair
    button, which open the companion.
    """
    import shutil
    import subprocess

    import botocore.session

    from .channel import ChannelError
    from .companion import CompanionError, Pairing, open_from_chat, portals
    from .remotesetup import SetupError, hosted_page, prepare_page, record_page
    from .sessionbots import cactus_bot

    pairing = store.pairing(service)
    if pairing is None or not pairing.bot:
        print("Error: pair Telegram first: cactus channel setup", file=sys.stderr)
        return 1
    found = portals(botocore.session.get_session().full_config)
    if not found:
        print("Error: no profile of your AWS config signs in with IAM Identity Center (sso_start_url)",
              file=sys.stderr)
        return 1
    if not shutil.which("qrencode"):
        print("Error: the pairing is a QR code for this screen only: install qrencode (apt install qrencode, "
              "brew install qrencode)", file=sys.stderr)
        return 1
    layout = Layout()
    if hosted_page(layout) is None:
        print(f"The companion is a page your cactus bot opens in Telegram: cactus hosts it in the account of "
              f"remote.profile ({config.remote.profile or 'not set'}), in a private S3 bucket behind CloudFront "
              f"(cents a month at most), and checks it before every button that opens it.")
        if input("Host it now? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing done.")
            return 1
    try:
        api, chat = cactus_bot(store)
        page_url, record = prepare_page(layout, config, make=True, restore=new_key)
        open_from_chat(api, chat.chat, page_url)
    except (SetupError, CompanionError, ChannelError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (ClientError, BotoCoreError) as e:
        print(f"AWS error: {e}", file=sys.stderr)
        return 1
    companion, created = Pairing.ensure(store.dir, found, new_key)
    # Only now: a page sent again with the old key still there would otherwise pass the next check.
    record_page(layout, record)
    print(f"In Telegram, in your cactus chat (@{pairing.bot}), tap Pair (or Companion in the chat's menu), then "
          f"\"Pair: scan the code\", and scan this one."
          + (" A new key: a companion paired before has to scan it again." if created else ""))
    subprocess.run(["qrencode", "-t", "ANSIUTF8"], input=companion.text().encode(), check=False)
    print(f"The companion then shows {companion.fingerprint()}: the same four groups as here.\n"
          f"Portals: {', '.join(url for url, _region in companion.portals)}.\n"
          f"Keep this code to yourself: it is the key that makes a sign-in request valid.")
    return 0


def session_bots(store: Any, remove: bool) -> int:
    """`cactus channel bots`: the session bots the cactus bot made; --remove gives up those no session uses."""
    from . import sessionbots
    from .remote import open_ids

    pool = sessionbots.bots(store)
    if not remove:
        if not pool:
            print("No session bot yet: the first remote session with Telegram makes one (one tap in your chat).")
        for bot in pool:
            print(f"@{bot.username}: " + (f"remote session {bot.session}" if bot.session else "free"))
        return 0
    open_now = open_ids(Layout())
    retired, kept = sessionbots.retire(store, lambda s: s in open_now)
    if retired:
        print("Given up: " + ", ".join(f"@{b.username}" for b in retired) + ". " + sessionbots.deletion_help(retired))
    for bot in kept:
        print(f"@{bot.username}: kept, remote session {bot.session} still talks through it")
    if not retired and not kept:
        print("No session bot.")
    return 0


def grouped_options(args: argparse.Namespace) -> tuple[dict[str, Any], list[str]]:
    """
    The KEY=VALUE items of -b, -w, --egress, --git and --scan (GROUPED_OPTIONS):
    the start options they stand for, under the record's names, and the
    `--set` items of the other keys of each section.

    Raises:
        ValueError: an item that is not KEY=VALUE, or a value of the wrong kind.
    """
    options: dict[str, Any] = {}
    settings: list[str] = []
    for flag, (dest, section, keys) in GROUPED_OPTIONS.items():
        for value in getattr(args, dest, None) or []:
            for item in filter(None, (part.strip() for part in value.split(","))):
                match = ITEM_PATTERN.match(item)
                if match is None:
                    if flag == "--egress" and item in EGRESS_MODES:
                        options["egress"] = item
                        continue
                    modes = f"{', '.join(EGRESS_MODES)} or " if flag == "--egress" else ""
                    raise ValueError(f"{flag} {item!r}: expected {modes}KEY=VALUE ({', '.join(keys)})")
                key, op, raw = match.group(1), match.group(2), match.group(3).strip()
                if key in keys:
                    _set_option(options, settings, flag, key, keys[key], raw)
                elif section:
                    settings.append(f"{section}.{key}{op}{raw}")
                else:
                    raise ValueError(f"{flag} {item!r}: the keys are {', '.join(keys)}")
    return options, settings


def _set_option(options: dict[str, Any], settings: list[str], flag: str, key: str, name: str, raw: str) -> None:
    """One `KEY=VALUE` item of a grouped option, as the start option `name`."""
    where = f"{flag} {key}="
    if name in NUMBER_OPTIONS:
        try:
            options[name] = NUMBER_OPTIONS[name](raw)
        except ValueError:
            raise ValueError(f"{where}{raw!r}: expected a number") from None
    elif name in LIST_OPTIONS:
        if not raw:
            raise ValueError(f"{where}: the value is empty")
        values = options.setdefault(name, [])
        if name != "git_credentials":
            values.append(raw)
        elif raw.lower() != "none":  # token=none: no token at all, which is still a choice
            values.append(raw.lower())
    elif name == "git_identity":
        identity = IDENTITY_PATTERN.match(raw)
        if identity:
            options[name] = {"name": identity.group(1), "email": identity.group(2)}
        elif raw in ("host", "none"):
            options[name] = raw
        else:
            raise ValueError(f"{where}{raw!r}: expected host, none, or 'Name <email>'")
    elif name == "git_ssh_key":  # false leaves the configured key out; anything else is a key file
        try:
            options[name] = _bool(raw)
        except ValueError:
            settings.append(f"git.ssh_key={raw}")
    else:  # egress_packages, git_clone
        try:
            options[name] = _bool(raw)
        except ValueError:
            raise ValueError(f"{where}{raw!r}: expected true or false") from None


def _bool(value: str) -> bool:
    try:
        return parse_bool(value)
    except argparse.ArgumentTypeError as e:
        raise ValueError(str(e)) from None


# `setup` flags that describe a deployment on their own; a setup file says all of it already.
SETUP_PLAN_OPTIONS = (("-p", "permission"), ("-m", "management"), ("-o", "ou"), ("-a", "athena"),
                      ("-t", "trust"), ("--region", "region"), ("-r", "role"), ("--remote", "remote"))


def agent_args(values: Optional[list[str]]) -> Optional[list[str]]:
    """--agent a --agent b, or --agent a,b: the names in order (checked by the config's own parser); None without."""
    return [name.strip() for value in values or [] for name in value.split(",") if name.strip()] or None


def analysis_overrides(report_after: Optional[int], monitor_every: Optional[int]) -> Optional[dict[str, int]]:
    """`--scan after=` and `every=` as the `analysis:` keys they set; None when neither was given."""
    given = {key: value for key, value in (("auto_minutes", report_after),
                                           ("monitor_minutes", monitor_every)) if value is not None}
    return given or None


def budget_overrides(tokens: Optional[float], usd: Optional[float]) -> Optional[dict[str, Any]]:
    """`--budget tokens=` and `aws=` as the `budget:` keys they set (0: none for this session); None without."""
    given = {key: (value or None) for key, value in (("agent_tokens", tokens), ("aws_usd", usd)) if value is not None}
    return given or None


def cmd_setup(args: argparse.Namespace) -> int:
    """Deploy what the flags, or the setup file, describe (see deploy.py)."""
    import boto3

    from .deploy import (SetupError, client_settings_text, deploy, describe_plan, load_setup, org_name,
                         plan_from_flags, write_client_settings)

    print_banner()
    if args.file and str(args.file) == "remote" and not args.file.exists():
        return setup_remote(args)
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
                role=args.role, org=args.org, remote=args.remote,
                ask=None if args.yes else input,  # a profile with no region is asked about, not given one
            )
    except SetupError as e:
        raise ValueError(str(e)) from e
    loaded = Config.load(config_path=args.config)
    if plan.remote and not plan.remote.region and plan.remote.profile == loaded.remote.profile:
        plan.remote.region = loaded.remote.region  # where remote sessions look for the instances' stack
    for note in notes:
        print(note)
    print(("\n" if notes else "") + "\n".join(describe_plan(plan)))
    orgs_dir = loaded.orgs_dir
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


def setup_remote(args: argparse.Namespace) -> int:
    """
    `cactus setup remote`, optional: a role for the remote instances, dedicated
    to cactus, then the cactus roles already deployed (by the remote profile,
    and by each --roles-in profile) updated to trust it, each one confirmed.
    """
    from .deploy import SetupError, find_roles, remote_host_outputs, remote_of, trust_remote
    from .remote import RemoteError, aws_session, setup

    loaded = Config.load(config_path=args.config, org=selected_org(args))
    remote = loaded.remote
    try:
        spec, arn = remote_of(args.remote or args.profile or remote.profile, "--remote")
    except SetupError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    if spec is None:
        print("Error: name the account that runs the instances, and optionally their role: --remote PROFILE[=ROLE] "
              "(default remote.profile)" + (f"; {arn} is a role deployed already" if arn else ""), file=sys.stderr)
        return 1
    profile = spec.profile
    region = args.region or (remote.region if profile == remote.profile else None)
    if args.cleanup:
        return setup_cleanup(profile, region, assume_yes=args.yes)
    if args.prepare:
        return setup_prepare(loaded, args)
    try:
        session = aws_session(profile, region)
        sessions = {profile: session}
        for other in args.roles_in or []:
            sessions.setdefault(other, aws_session(other, None) if other != profile else session)
        found = []
        for name, each in sessions.items():
            roles, notes = find_roles(each, name)
            found += roles
            for note in notes:
                print(f"Note: {note}")
        current = remote_host_outputs(session.client("cloudformation")).get("InstanceRoleArn", "")
    except (RemoteError, SetupError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (ClientError, BotoCoreError) as e:
        print(f"AWS error: {e}", file=sys.stderr)
        return 1

    names = sorted({role.role for role in found} | {args.role or loaded.role_name})
    print(f"Profile {profile} ({session.region_name}): {'update' if current else 'create'} role {spec.role} for the "
          f"remote instances (the role way), dedicated to cactus, that may assume {', '.join(names)} and nothing else.")
    if not args.yes and input("Deploy? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing deployed.")
        return 1
    try:
        outputs = setup(profile, region, names, spec.role)
    except (RemoteError, SetupError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (ClientError, BotoCoreError) as e:
        print(f"AWS error: {e}", file=sys.stderr)
        return 1
    arn = outputs.get("InstanceRoleArn", "")
    print(f"Ready: {outputs.get('InstanceProfileArn')} (used when remote.instance_profile is empty).")

    failed = False
    pending = [role for role in found if role.remote_trust != arn]
    for role in found:
        if role.remote_trust == arn:
            print(f"{role.describe()}: already trusts it.")
    if pending:
        print("\nThe role way: these cactus roles can trust the instances' role, for sessions named session-* that "
              "carry a source identity (the computer's user).")
    for role in pending:
        replaced = f"; it trusts {role.remote_trust} now, which this replaces" if role.remote_trust else ""
        question = f"Update {role.describe()}{replaced}? [y/N] "
        if not args.yes and input(question).strip().lower() not in ("y", "yes"):
            print(f"{role.name}: left as it is.")
            continue
        try:
            trust_remote(sessions[role.profile], role, arn)
        except (SetupError, ClientError, BotoCoreError) as e:
            print(f"Error: {e}", file=sys.stderr)
            failed = True
    print(f"\nRoles deployed elsewhere: cactus setup remote --roles-in <the profile that deployed them>, or, "
          f"when deploying them, cactus setup ... --remote {arn}. Then set remote.credentials: role.")
    return 1 if failed else 0


def setup_prepare(loaded: Config, args: argparse.Namespace) -> int:
    """`cactus setup remote --prepare`: Set up, as the Web UI's window does, asking before anything is made."""
    from .remote import RemoteError, _region_of
    from .remotesetup import Choice, SetupError, describe, prepare

    layout = Layout()
    found = describe(layout, loaded, _region_of(loaded.remote))
    agents = [a.strip() for a in args.image_agents.split(",")] if args.image_agents else found["defaults"]["agents"]
    choice = Choice(network=args.network or "config", keep_nat=args.keep_nat,
                    keep_disk_key=args.keep_disk_key, image=args.image, agents=agents,
                    tools=found["defaults"]["tools"], companion=found["defaults"]["companion"],
                    template=args.image_template)
    network = {"config": f"your subnet {loaded.remote.subnet or '(none set)'}",
               "public": "a VPC of cactus's, public (free)",
               "private": "a VPC of cactus's, private, out through a NAT gateway"}[choice.network]
    print(f"Profile {loaded.remote.profile} ({found['region']}): the security group and the EC2 Instance Connect "
          f"Endpoint (free, kept); {network}.")
    if choice.network == "private":
        print("  NAT gateway: " + ("kept (billed by the hour, and by the GB)" if choice.keep_nat
                                   else "made at each start, deleted once the work is back"))
    print("  Disk key: " + ("kept (about 1 USD a month)" if choice.keep_disk_key else "one per session"))
    if choice.companion:
        print("  The companion's page (remote.mobile_signin): a private S3 bucket behind CloudFront, kept (cents a "
              "month at most)")
    print("  Image: " + (f"built now with the tools images of {', '.join(agents)} (an instance runs for it, "
                         f"about 30 minutes; its snapshot is billed by the GB-month)" if choice.image
                         else "none: each instance installs everything"))
    if not args.yes and input("Set up? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing made.")
        return 1
    try:
        from .config import DEFAULT_CONFIG_PATH
        prepare(layout, loaded, choice, config_path=Path(args.config) if args.config else DEFAULT_CONFIG_PATH)
    except (RemoteError, SetupError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (ClientError, BotoCoreError) as e:
        print(f"AWS error: {e}", file=sys.stderr)
        return 1
    return 0


def setup_cleanup(profile: str, region: Optional[str], assume_yes: bool) -> int:
    """`cactus setup remote --cleanup`: what cactus keeps for remote sessions in that account, removed once asked."""
    from .remote import RemoteError, aws_session, clean_up, leftovers

    layout = Layout()
    try:
        session = aws_session(profile, region)
        found = leftovers(layout, session, profile)
        print(f"Profile {profile} ({session.region_name}): what cactus keeps for remote sessions.")
        if not found:
            print("Nothing.")
            return 0
        for item in found:
            cost = f"; {item.cost}" if item.cost else "; free"
            kept = f"  [kept: {item.why_kept}]" if not item.removable else ""
            print(f"  {item.kind} {item.id}: {item.detail}{cost}{kept}")
        if not any(item.removable for item in found):
            print("Nothing can go now.")
            return 0
        if not assume_yes and input("Remove what can go? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing removed.")
            return 1
        kept = clean_up(layout, session, profile=profile)
    except RemoteError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (ClientError, BotoCoreError) as e:
        print(f"AWS error: {e}", file=sys.stderr)
        return 1
    for item in kept:
        print(f"Kept: {item.kind} {item.id} ({item.why_kept})")
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    from . import updates

    config = Config.load(config_path=args.config)
    if args.check:
        info = updates.check(config, force=True)
        if not info["repository"]:
            print("No release channel: this installation is not a clone of a GitHub repository.")
            return 1
        if info["error"]:
            print(f"Error: {info['error']}", file=sys.stderr)
            return 1
        for release in info["newer"]:
            print(f"Cactus {release['version']}{' (security fix)' if release['security'] else ''}: {release['url']}")
            for line in release["highlights"]:
                print(f"  - {line}")
        print(f"You have {info['current']}: " + ("run `cactus update` to install the latest." if info["newer"]
                                                 else "the latest release."))
        return 0
    updates.check(config, force=True)  # the highlights shown before the question
    try:
        updates.update(config, assume_yes=args.yes)
    except updates.UpdateError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    from .devcontainer import workspace_hash
    from .host import process_alive
    from .remote import OPEN_STATUSES, REMOTE_ID_PATTERN, RemoteError, destroy, fetch, list_states
    from .session import read_active

    layout = Layout()
    remote = None
    if REMOTE_ID_PATTERN.match(args.workspace):
        remote = args.workspace
    else:
        workspace = str(resolve_workspace(args.workspace))
        remote = next((s.id for s in list_states(layout) if s.workspace == workspace and s.status in OPEN_STATUSES
                       and s.instance_id), None)
        active = read_active(layout.active_file(workspace_hash(workspace)))
        if remote is not None and active and str(active.get("pid", "")).isdigit() \
                and process_alive(int(active["pid"])):
            # A local session runs here too: it is the one stopped; the remote one by its id.
            print(f"Remote session {remote} on this workspace is left as it is: cactus stop {remote}")
            remote = None
        if remote is None:
            return 0 if stop_workspace(workspace) else 1
    try:
        if args.discard:
            if not args.yes and input(f"Terminate remote session {remote}'s instance without bringing its work "
                                      f"back? [y/N] ").strip().lower() not in ("y", "yes"):
                return 1
            destroy(layout, remote)
        else:
            fetch(layout, remote, assume_yes=args.yes)
    except RemoteError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (ClientError, BotoCoreError) as e:
        print(f"AWS error: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    from .report import run_report  # boto3 CloudTrail + docker: imported only when needed

    layout = Layout()
    if not args.session_id:
        sessions = list_sessions(layout)
        if not sessions:
            print("No sessions recorded yet.")
            return 1
        print("Recent sessions (cactus scan <session-id>):")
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
    (~/.cactus/active-org). None means the base config alone, which `--org ''`
    asks for whatever Settings selects (the Web UI's "Main config only").
    """
    org = getattr(args, "org", None)
    return read_active_org() if org is None else (org or None)


def wants_no_aws(permissions: list[str], flag: bool = False) -> bool:
    """
    True when this start asks for no AWS access: `-p none` (see NO_AWS_TOKENS),
    or `flag` (the Web UI's `no_aws`). A no-AWS token cannot be mixed with real
    profiles - the two ask for opposite things, and silently picking one would
    be a surprise.
    """
    tokens = [v for v in permissions if v.strip().lower() in NO_AWS_TOKENS]
    others = [v for v in permissions if v.strip().lower() not in NO_AWS_TOKENS]
    if (tokens or flag) and others:
        asked = f"-p {tokens[0]}" if tokens else "no_aws"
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
