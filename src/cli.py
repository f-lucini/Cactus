"""
Command-line interface.

Few commands, and few flags on each. `start` does the everyday work and also
carries a session on (`--continue`: a local one after its usage limit, a
remote one on its instance; now, or `--at` a time). The frequent flags have a
short form, and related settings share one flag of KEY=VALUE items
(`--budget tokens=N,aws=USD`, `--egress allowlist,allow=HOST`, `--ide
kiro,attach=ssh`, `--scan every=MIN`). Each item is one of the session's own
start options (the names the record in meta.json and the Web UI use), or any
other key of that config section, as `--set` would set it.

A command's -h is a short man page: bold headings on a terminal that takes
them, paged (`$PAGER`, else `less`, as git does) when taller than the window,
plain text when piped.
"""

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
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
    session_roles,
)
from .agents import AGENTS, NO_AGENT
from .devcontainer import WorkspaceSafetyError
from .exfiltration import EXFILTRATION_LEVELS
from .host import unsupported_platform
from .launcher import ATTACH_MODES, ATTACH_SSH, EDITORS
from .session import Session, SessionError, list_sessions, option_settings, start_options, stop_workspace

# In the order of the help: the everyday commands first, the one-off setup last.
COMMANDS = ("start", "stop", "status", "shell", "schedule", "scan", "setup", "settings")
# `start` options that consume the next token; the shorthand detection must not take that token for the workspace
START_VALUE_OPTIONS = (
    "--permission", "-p", "--role", "-r", "--ask-access", "-a", "--escalation-guard", "-g", "--budget", "-b",
    "--with", "-w", "--set", "-s", "--config", "-c", "--agent", "--ide", "--egress", "--git", "--scan",
    "--policy-file", "--region", "--org", "--at", "--task", "--template",
)
HELP_OPTIONS = ("--help", "-h")
TOP_USAGE = "cactus <command> [options]\n       cactus [start options] <workspace>"
# command -> (its argument, its line in the help), in the help's order
COMMAND_HELP = {
    "start": ("<workspace>", "start a session; --continue carries one on (usage limit, remote)"),
    "stop": ("<workspace>", "stop a workspace's session; a remote one's work comes back"),
    "status": ("", "the sessions running now, local and remote, and the Cactus version"),
    "shell": ("<workspace> [command]", "a shell, or the agent's CLI, in a running session's container"),
    "schedule": ("[list|run|cancel]", "what is scheduled; run: keep running the schedule and phone commands"),
    "scan": ("[<session id>]", "analyse a finished session's activity; no id: the recent sessions"),
    "setup": ("[<file>|remote|channel]", "deploy the cactus role; remote sessions; Telegram on your phone"),
    "settings": ("[KEY[=VALUE]]", "show or change the configuration (~/.cactus/cactus.yaml)"),
}

# The KEY=VALUE options of `start`: flag -> (its dest, the config section any
# other key is set in, {key: the start option it stands for}).
GROUPED_OPTIONS: dict[str, tuple[str, Optional[str], dict[str, str]]] = {
    "--budget": ("budget", "budget", {"tokens": "token_budget", "aws": "aws_budget"}),
    "--with": ("with_items", None, {"tool": "tools", "ext": "extensions"}),
    "--ide": ("ide", None, {"attach": "attach"}),
    "--egress": ("egress", "egress", {"allow": "egress_allow", "deny": "egress_deny", "undeny": "egress_undeny",
                                      "packages": "egress_packages", "exfiltration": "exfiltration_guard"}),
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
NO_IDE = "none"
# The `start` options that shape a new session: --continue (without --remote) carries one on as it is.
SHAPING_OPTIONS = (("-p", "permission"), ("-r", "role"), ("-n", "no_role"), ("-a", "ask_access"),
                   ("-g", "escalation_guard"), ("-b", "budget"), ("-w", "with_items"), ("-s", "settings"),
                   ("--agent", "agent"), ("--ide", "ide"), ("--egress", "egress"), ("--git", "git"),
                   ("--scan", "scan"), ("--policy-file", "policy_file"), ("--region", "region"),
                   ("--template", "template"), ("--new-folder", "new_folder"))

# Shown by `cactus` alone and --help, `setup`, and a session started from the
# terminal: the moments a person is looking at the screen, not every command.
BANNER = r"""
            ___
           |   |
      _    |   |   _        C A C T U S
     | |   |   |  | |       Coding Agents Cloud
     | |   |   |  | |       Temporary User Sessions
     | |___|   |__| |
      \____|   |___/        AWS credentials for coding agents
           |   |
      ~~~~~|___|~~~~~
"""

# The epilogs are the man page's last sections: a heading in capitals, its lines indented by two.
START_EPILOG = f"""\
PERMISSIONS
  POLICY is readonly, poweruser, viewonly, admin, securityaudit, a managed
  policy name or an ARN, always within the role's own (cactus setup -p).
  Without =POLICY, the configuration's (ReadOnlyAccess by default). Repeat -p
  for several profiles or policies; -p {NO_AWS_TOKENS[0]} starts without any AWS access.
  :ROLE assumes that role instead of {DEFAULT_ROLE_NAME} in this profile (-r: every
  profile). /n at the end uses the profile's own access, with no cactus role
  (-n: every profile). A profile with a role_arn assumes that role from its
  source_profile, with the session policy: no boundary but that role's. With
  :ROLE, that role of the profile's account instead; /n@SOURCE, the host
  profile that assumes it (an SSO profile then stands for its account):
    -p 'acme-*:OrganizationAccountAccessRole=readonly/n@acme-management'
  A profile with no role_arn and no :ROLE (SSO, credential_process) hands
  over its own credentials, with no session policy, permission requests or
  revocation: discouraged, the plan says so. Prefer a deployed cactus role.

CONTINUING A SESSION
  --continue resumes or continues the session <workspace> names, as it is:
    a local session running there      its agent, stopped at its usage limit,
                                       resumed when the limit resets (or --at)
    a remote session (its id, or its   continued on its stopped instance,
    workspace with no local session)   now or --at a time
    with --remote                      the workspace's last local conversation,
                                       carried to a new remote session
  --task gives the agent its instruction. --at without --continue schedules a
  new session. cactus schedule lists both; cactus schedule cancel cancels them.

KEY=VALUE OPTIONS
  -b, -w, --ide, --egress, --git, --scan: items separated by commas, or the
  option repeated. 0 turns a budget or a scan off; -NAME in -w leaves a
  built-in tool or extension out. Any other key of the section is set as with
  -s: --egress analysis=false is -s egress.analysis=false. -s sets any
  configuration key, VALUE in YAML; KEY+=VALUE adds to a list.

NO EDITOR
  --ide none starts the container without an editor, with the agents' CLI,
  and nothing of the editor's is installed or downloaded. From another
  terminal, cactus shell <workspace> opens a shell in it, cactus shell
  <workspace> claude the agent. This terminal stays the host's: cactus asks
  its questions here (lines tagged "cactus (host)").

EXAMPLES
  cactus ~/proj -p dev=poweruser -p prod
  cactus ~/proj -p dev:TeamRole=readonly -p mgmt=readonly/n
  cactus ~/proj --agent codex --egress allowlist,allow=example.com,exfiltration=org
  cactus ~/proj -b tokens=500000,aws=5 --scan after=5,every=15
  cactus ~/proj --ide none
  cactus ~/proj --continue --at 18:30
  cactus ~/proj --remote --task @task.md
  cactus r20261020-071500-abcdef --continue --at +2h

SEE ALSO
  cactus <workspace> is short for cactus start <workspace>. docs/cli.md"""

SETUP_EPILOG = """\
BOUNDARIES
  The POLICY after = becomes the role's own managed policy, the most any
  session in that account can ever do: readonly, poweruser, viewonly, admin,
  a managed policy name, an ARN, or a JSON file. It is never optional.
  Who may assume the role (-t), the region and the organization id are read
  from the deploying profile and shown before anything is deployed.

REMOTE SESSIONS
  cactus setup remote --prepare [--network public|private] [--image]
      what remote sessions need, made once in remote.profile's account
  cactus setup remote --cleanup
      what cactus keeps there, and what no session needs removed
  cactus setup -p my-sandbox=poweruser --remote my-ec2=CactusRemoteHost
      the role way: the instances' role in my-ec2's account, then the role trusting it

TELEGRAM (setup channel)
  (no action)  pair your bot with your chat; --totp: an authenticator app too,
               --totp-starts: its entry for starting instances from the chat
               (channel.commands), --new: a new bot token
  test         send a test message
  companion    host and pair the companion that signs in to AWS from the
               phone (remote.mobile_signin); --new: a new key
  bots         the session bots of remote sessions; --cleanup: give up the
               unused ones, then delete them in @BotFather

EXAMPLES
  cactus setup -p my-sandbox=poweruser
  cactus setup -m org-management -o ou-abcd-dev00000=poweruser \\
               -o ou-abcd-prod0000=readonly -a org-logging=my-org-trail
  cactus setup examples/setup/teams.yaml
  cactus setup channel --totp

SEE ALSO
  Running it again applies the changes. docs/aws-setup.md, docs/remote.md,
  docs/telegram.md"""


def color_on(stream: Any = None) -> bool:
    """A terminal that takes colours (NO_COLOR and TERM=dumb are respected)."""
    stream = stream or sys.stdout
    return stream.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"


def print_banner(stream=None) -> None:
    """The cactus, in green on a terminal that takes colours."""
    stream = stream or sys.stdout
    print(f"\033[32m{BANNER}\033[0m" if color_on(stream) else BANNER, file=stream)


def top_help() -> str:
    """`cactus` alone, or --help: the commands first, each with its argument, then how to read on."""
    width = max(len(f"{name} {arg}") for name, (arg, _) in COMMAND_HELP.items()) + 2
    rows = "\n".join(f"  {f'{name} {arg}':<{width}}{text}" for name, (arg, text) in COMMAND_HELP.items())
    return (f"usage: {TOP_USAGE}\n\n"
            "Run a coding agent (Claude Code, Codex) in a container with temporary, restricted AWS credentials.\n\n"
            f"commands:\n{rows}\n\n"
            "cactus <workspace> is short for cactus start <workspace>.\n"
            "cactus <command> -h: a command's manual. Docs: docs/cli.md")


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
    if args.command not in ("stop", "status", "settings"):  # status lists the remote sessions itself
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
        argv = ["start", *argv] if has_options else argv
    elif argv[index] not in COMMANDS:
        argv = ["start", *argv]
    return argv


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


# --- help: a short man page ----------------------------------------------------


class HelpFormatter(argparse.RawDescriptionHelpFormatter):
    """
    `-p, --permission PROFILE[=POLICY]` instead of argparse's `-p
    PROFILE[=POLICY], --permission PROFILE[=POLICY]`, aliases left out: the
    form an option is listed under in the manual, and in argparse's errors.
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


class ManHelp(argparse.Action):
    """-h, --help: the command's manual (man_page), paged when taller than the terminal."""

    def __init__(self, option_strings: list[str], dest: str = argparse.SUPPRESS, **kwargs: Any) -> None:
        super().__init__(option_strings, dest=dest, default=argparse.SUPPRESS, nargs=0, **kwargs)

    def __call__(self, parser: argparse.ArgumentParser, namespace: Any, values: Any, option_string: Any = None) -> None:
        show_page(man_page(parser, color_on()))
        parser.exit()


def man_page(parser: argparse.ArgumentParser, bold_on: bool = False) -> str:
    """NAME, SYNOPSIS, DESCRIPTION, OPTIONS (each on its line, its text indented below), then the epilog's sections."""
    def bold(text: str) -> str:
        return f"\033[1m{text}\033[0m" if bold_on else text

    width = max(min(shutil.get_terminal_size((100, 24)).columns, 100), 60)
    name = parser.prog.split()[-1]
    lines = [bold("NAME"), f"    cactus {name} - {COMMAND_HELP.get(name, ('', ''))[1]}", "",
             bold("SYNOPSIS"), *(f"    {line.strip()}" for line in (parser.usage or "").splitlines()), ""]
    if parser.description:
        lines += [bold("DESCRIPTION"), *(f"    {line}" if line else "" for line in parser.description.splitlines()), ""]
    formatter = HelpFormatter(parser.prog)
    lines.append(bold("OPTIONS"))
    for action in parser._actions:
        if action.help == argparse.SUPPRESS or isinstance(action, argparse._SubParsersAction):
            continue
        lines.append("    " + bold(formatter._format_action_invocation(action)))
        lines += textwrap.wrap(action.help or "", width - 8, initial_indent=" " * 8, subsequent_indent=" " * 8,
                               break_on_hyphens=False)
    for line in (parser.epilog or "").splitlines():
        if line and not line.startswith(" ") and line == line.upper():
            lines += ["", bold(line)]
        elif line:
            lines.append(f"  {line}")
    return "\n".join(lines) + "\n"


def show_page(text: str) -> None:
    """
    On a terminal, through the pager when taller than the window, as git
    does ($PAGER, else less with LESS=FRX: it quits when the text fits and
    keeps the bold). Piped, or without a pager: printed.
    """
    out = sys.stdout
    if not out.isatty() or text.count("\n") < shutil.get_terminal_size().lines - 1:
        out.write(text)
        return
    pager = shlex.split(os.environ.get("PAGER") or "less")
    if not pager or not shutil.which(pager[0]):
        out.write(text)
        return
    if Path(pager[0]).name != "less":
        text = re.sub(r"\033\[[0-9;]*m", "", text)  # another pager may show the codes as they are
    try:
        subprocess.run(pager, input=text, text=True, env={**os.environ, "LESS": os.environ.get("LESS", "FRX")},
                       check=False)
    except (OSError, KeyboardInterrupt):
        out.write(text)


def _command(sub: Any, name: str, **kwargs: Any) -> argparse.ArgumentParser:
    """A subcommand with the house formatter, abbreviations off (--policy must not mean --policy-file)."""
    return sub.add_parser(name, formatter_class=HelpFormatter, allow_abbrev=False, add_help=False,
                          help=COMMAND_HELP[name][1], **kwargs)


def _help_option(parser: argparse.ArgumentParser) -> None:
    """-h last: the options that matter come first."""
    parser.add_argument("-h", "--help", action=ManHelp, help="this manual")


def _config_option(parser: argparse.ArgumentParser, what: str = "configuration file (default ~/.cactus/cactus.yaml)") -> None:
    parser.add_argument("-c", "--config", type=Path, metavar="PATH", help=what)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cactus", usage=TOP_USAGE, allow_abbrev=False, add_help=False)
    parser.format_help = lambda: top_help() + "\n"  # laid out by hand: the commands first
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")
    parser.add_argument("-h", "--help", action="help", help="show this help")

    start = _command(
        sub, "start",
        usage="cactus start [options] <workspace>\n"
              "       cactus start --continue [--at TIME] [--task TEXT] <workspace | session id | remote id>",
        description="Start a session on <workspace>: its container with the coding agent, and the editor on it.\n"
                    "Each option changes the configuration (cactus settings, the Web UI's Settings) for this\n"
                    "session only. --continue carries a session on instead, --at schedules either.",
        epilog=START_EPILOG,
    )
    start.add_argument("workspace", help="the project directory (asks before creating a missing one); with "
                                         "--continue, a session's or a remote session's id works too")
    start.add_argument("-p", "--permission", action="append", metavar="PROFILE[:ROLE][=POLICY][/n[@SOURCE]]",
                       help="host AWS profile (name or glob), its role and session policy; none: no AWS")
    start.add_argument("-r", "--role", action="append", metavar="ROLE",
                       help=f"IAM role to assume in every profile (default {DEFAULT_ROLE_NAME})")
    start.add_argument("-n", "--no-role", action="store_true",
                       help="no cactus role: each profile assumes the role it switches to (role_arn), with the "
                            "session policy; one with no role_arn (SSO) hands over its own credentials, with no "
                            "session policy, permission requests or revocation (discouraged). /n: one profile")
    start.add_argument("-a", "--ask-access", type=parse_bool, metavar="true|false", default=None,
                       help="the agent may ask you for more AWS access (on by default)")
    start.add_argument("-g", "--escalation-guard", choices=SESSION_ESCALATION_LEVELS, metavar="LEVEL", default=None,
                       help=f"privilege-escalation denies: {', '.join(SESSION_ESCALATION_LEVELS)}")
    start.add_argument("-b", "--budget", action="append", metavar="KEY=VALUE,...",
                       help="tokens=N, aws=USD (estimated), enforce=true|false")
    start.add_argument("-w", "--with", dest="with_items", action="append", metavar="KEY=VALUE,...",
                       help="tool=PACKAGE (tools image), ext=PUBLISHER.NAME (editor)")
    start.add_argument("-s", "--set", dest="settings", action="append", metavar="KEY=VALUE",
                       help="any configuration key, for this session")
    _config_option(start)
    start.add_argument("-y", "--yes", action="store_true", help="do not ask to confirm the policies or a new workspace")
    start.add_argument("--agent", action="append", metavar="NAME[,NAME]", default=None,
                       help=f"{', '.join(sorted(AGENTS))}, or {NO_AGENT}: the editor's own AI")
    start.add_argument("--ide", action="append", metavar="NAME[,attach=WAY]|none",
                       help=f"the editor ({', '.join(EDITORS)}) and how it attaches: ssh (default), or "
                            f"dev-container (VS Code, Cursor: it forwards your SSH agent and credentials into the "
                            f"container); {NO_IDE}: no editor, a shell from another terminal")
    start.add_argument("--egress", action="append", metavar="MODE,KEY=VALUE,...",
                       help=f"{'|'.join(EGRESS_MODES)}, allow|deny|undeny=HOST, packages=BOOL, upstream=URL, "
                            "upstream_credentials=FILE (USER:PASSWORD), "
                            f"exfiltration={'|'.join(EXFILTRATION_LEVELS)} (the exfiltration guard)")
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
    start.add_argument("--remote", action="store_true",
                       help="run on an EC2 instance (remote:), the agent working alone on --task")
    start.add_argument("--continue", dest="continue_session", action="store_true",
                       help="carry the session <workspace> names on: a local one after its usage limit, a remote "
                            "one on its instance; with --remote, the last local conversation on a new instance")
    start.add_argument("--at", metavar="TIME",
                       help="HH:MM, +2h, now, or a date and time: when (default now); without --continue, a new "
                            "session scheduled")
    start.add_argument("--task", metavar="TEXT|@FILE",
                       help="the agent's instruction (@FILE: read from that file): a remote session's first, a "
                            "continued or resumed one's next, a scheduled session's first")
    start.add_argument("--template", metavar="NAME",
                       help="--remote: a template of remote.templates (repositories, tools, image, setup)")
    start.add_argument("--new-folder", action="store_true",
                       help="--remote: <workspace> is a new folder (a bare name: under remote.folders), made here "
                            "only when the work comes back; nothing of this computer's is sent")
    _help_option(start)
    start.set_defaults(func=cmd_start)

    stop = _command(sub, "stop", usage="cactus stop [options] <workspace | remote id>",
                    description="Stop the session running on <workspace>. A remote session (start --remote) is\n"
                                "stopped on its instance, its work and records come back (you are asked before\n"
                                "they touch the folder), and its instance is terminated.",
                    epilog="SEE ALSO\n  docs/remote.md")
    stop.add_argument("workspace", help="the session's workspace directory, or a remote session's id")
    stop.add_argument("--discard", action="store_true",
                      help="a remote session: terminate its instance without bringing anything back")
    stop.add_argument("-y", "--yes", action="store_true", help="a remote session: do not ask")
    _help_option(stop)
    stop.set_defaults(func=cmd_stop)

    status = _command(sub, "status", usage="cactus status",
                      description="The Cactus version, and the sessions running now: local ones (their agent,\n"
                                  "editor and AWS access) and remote ones whose work has not come back. From\n"
                                  "this computer's records: no AWS call, no sign-in needed.",
                      epilog="SEE ALSO\n  cactus scan: the recent sessions, finished ones too. docs/cli.md")
    _help_option(status)
    status.set_defaults(func=cmd_status)

    shell = _command(sub, "shell", usage="cactus shell [options] <workspace> [command ...]",
                     description="Open a shell in the container of the session running on <workspace>, as\n"
                                 "the agent's user, in its folder; with a command, run it there instead (the\n"
                                 "agent's CLI: claude, codex). The session's own terminal stays the host's.",
                     epilog="EXAMPLES\n  cactus shell ~/proj\n  cactus shell ~/proj claude\n\n"
                            "SEE ALSO\n  docs/cli.md#without-an-editor")
    shell.add_argument("workspace", help="the session's workspace directory")
    shell.add_argument("shell_command", nargs=argparse.REMAINDER, metavar="command",
                       help="what to run instead of bash -l")
    _help_option(shell)
    shell.set_defaults(func=cmd_shell)

    schedule = _command(sub, "schedule", usage="cactus schedule [list | run | cancel <job | session id | workspace>]",
                        description="What is scheduled: remote sessions to continue and new sessions to start\n"
                                    "(start --at), and local sessions to resume after their usage limit. `run`\n"
                                    "keeps running the schedule and your cactus chat's commands (channel.commands)\n"
                                    "until Ctrl+C; the Web UI's server (cactus-ui) does the same while it runs. A\n"
                                    "new local session is started only by the Web UI's server, where its\n"
                                    "permission requests are answered.",
                        epilog="SEE ALSO\n  docs/cli.md, docs/remote.md")
    schedule.add_argument("action", nargs="?", default="list", choices=("list", "run", "cancel"), metavar="action",
                          help="list (default), run, or cancel")
    schedule.add_argument("job", nargs="?", metavar="target",
                          help="cancel: a job's id, a remote session's, a local session's (its resume), or a "
                               "workspace")
    _config_option(schedule)
    _help_option(schedule)
    schedule.set_defaults(func=cmd_schedule)

    scan = _command(
        sub, "scan",
        usage="cactus scan [options] [<session id>]",
        description="Collect a finished session's AWS activity (CloudTrail) and chat, check them, and have a\n"
                    "model analyse them in the sandbox: the session's activity report. Without an id, the\n"
                    "recent sessions.",
        epilog="SEE ALSO\n  docs/reports.md",
    )
    scan.add_argument("session_id", nargs="?", metavar="session id", help="the session (omit to list recent sessions)")
    _config_option(scan)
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

    setup = _command(
        sub, "setup",
        usage="cactus setup [options] [<file>]\n"
              "       cactus setup remote [--prepare | --cleanup | --remote PROFILE[=ROLE]] [options]\n"
              "       cactus setup channel [test | companion | bots] [--totp] [--totp-starts] [--new] [--cleanup]",
        description="Deploy the IAM role the agent assumes (templates/cactus-agent-role.yaml): a CloudFormation\n"
                    "stack in one account (-p), or StackSets on organizational units (-m and -o), and\n"
                    "optionally the Athena table over the organization trail (-a). A setup file says the\n"
                    "same and more (several roles, single accounts of an OU, source identity).\n"
                    "\n"
                    "setup remote: what remote sessions need in remote.profile's account.\n"
                    "setup channel: Telegram on your mobile device (channel:): local sessions' notifications,\n"
                    "and for remote sessions the agent's replies, your next instruction, permission requests\n"
                    "and commands.",
        epilog=SETUP_EPILOG,
    )
    setup.add_argument("file", type=Path, nargs="?",
                       help="a setup file (YAML), instead of the options; or remote, or channel")
    setup.add_argument("action", nargs="?", metavar="action",
                       help="setup channel: test, companion or bots (none: pair your bot)")
    setup.add_argument("-p", "--permission", metavar="PROFILE[:ROLE]=POLICY",
                       help="deploy in this profile's account; POLICY is the role's boundary")
    setup.add_argument("-m", "--management", metavar="PROFILE",
                       help="StackSets from the management or delegated admin account")
    setup.add_argument("-o", "--ou", action="append", metavar="OU=POLICY",
                       help="organizational unit (ou-..., or the root r-...) and its boundary")
    setup.add_argument("-a", "--athena", metavar="[PROFILE=]BUCKET",
                       help="the Athena table over the trail's bucket (log archive account)")
    setup.add_argument("-t", "--trust", dest="trust", metavar="PERMISSION_SET|ARN",
                       help="who may assume the role (* matches in an ARN)")
    setup.add_argument("-r", "--role", metavar="NAME",
                       help=f"the role's name (default {DEFAULT_ROLE_NAME}, the config's role_name)")
    setup.add_argument("-y", "--yes", action="store_true", help="do not ask to confirm the plan")
    _config_option(setup)
    setup.add_argument("--region", metavar="REGION", help="the stacks' region (default: the deploying profile's)")
    setup.add_argument("--org", metavar="NAME",
                       help="write the client settings to ~/.cactus/orgs/NAME.yaml")
    setup.add_argument("--profile", metavar="PROFILE", help="the profile that deploys (overrides a setup file's)")
    setup.add_argument("--dry-run", action="store_true", help="show the plan and the client settings, deploy nothing")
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
    setup.add_argument("--roles-in", action="append", metavar="PROFILE",
                       help="setup remote: also update the cactus roles that profile deployed (stacks, StackSets) "
                            "to trust the instances' role; the remote profile's own are always looked for")
    setup.add_argument("--cleanup", action="store_true",
                       help="setup remote: list what cactus keeps for remote sessions in the remote profile's account "
                            "(endpoint, security groups, disk key, leftovers) and remove what no session needs; "
                            "setup channel bots: give up the session bots no session uses")
    setup.add_argument("--add", action="store_true",
                       help="setup channel bots: make one more session bot now (one tap in your cactus chat), so "
                            "remote sessions run at once each have one from the start")
    setup.add_argument("--totp", action="store_true",
                       help="setup channel: an authenticator app too, for the high-risk answers (a new seed)")
    setup.add_argument("--totp-starts", action="store_true",
                       help="setup channel: the authenticator's entry for starting instances from the chat "
                            "(channel.commands), never shared with the instances (a new seed)")
    setup.add_argument("--new", action="store_true",
                       help="setup channel: ask for the bot's token again; companion: a new key (pair it again)")
    _help_option(setup)
    setup.set_defaults(func=cmd_setup)

    settings = _command(
        sub, "settings",
        usage="cactus settings [KEY[=VALUE] ...] [-e] [--org NAME] [-c PATH] [-y]",
        description="The configuration file, as every session starts from it (the Web UI's Settings edit the\n"
                    "same file). No KEY: its path and content. KEY: its value (dotted: egress.mode), or the\n"
                    "default when the file does not set it. KEY=VALUE sets it in the file, KEY+=VALUE adds\n"
                    "to a list, KEY= removes it (the default applies): VALUE is YAML, as with start -s. The\n"
                    "file is checked as a start checks it before it is written.",
        epilog="EXAMPLES\n"
               "  cactus settings agent\n"
               "  cactus settings agent=codex egress.mode=allowlist\n"
               "  cactus settings 'egress.allow+=example.com'\n"
               "  cactus settings --org acme profiles='[acme-dev, acme-prod]'\n"
               "  cactus settings -e\n"
               "\n"
               "SEE ALSO\n"
               "  docs/configuration.md, examples/cactus.yaml",
    )
    settings.add_argument("items", nargs="*", metavar="KEY[=VALUE]", help="a key to show, or to set")
    settings.add_argument("-e", "--edit", action="store_true",
                          help="open the file in $VISUAL or $EDITOR, checked before it is saved")
    settings.add_argument("--org", metavar="NAME", help="that organization's file (~/.cactus/orgs/NAME.yaml)")
    _config_option(settings, "the configuration file (default ~/.cactus/cactus.yaml)")
    settings.add_argument("-y", "--yes", action="store_true", help="do not ask before rewriting a file with comments")
    _help_option(settings)
    settings.set_defaults(func=cmd_settings)

    return parser


def cmd_start(args: argparse.Namespace) -> int:
    if args.continue_session and not args.remote:
        return carry_on(args)
    print_banner()
    grouped, group_settings = grouped_options(args)  # before the workspace: a typo creates no directory
    if args.new_folder or args.template:
        if not args.remote:
            raise ValueError("--new-folder and --template are for --remote sessions")
    scheduled = bool(args.at and args.at.strip().lower() != "now")
    if scheduled and args.continue_session:
        raise ValueError("--remote --continue carries a local conversation on now: a scheduled start has none")
    task = task_text(args.task)
    if not args.remote and task and not scheduled:
        raise ValueError("--task is for --remote sessions, --continue and --at: a local session takes its "
                         "instructions in the editor")
    if args.new_folder:
        workspace = new_folder_arg(args)
    else:
        workspace = resolve_workspace(args.workspace, create=True, assume_yes=args.yes)
    org = selected_org(args)
    no_aws = wants_no_aws(args.permission or [])
    agents = agent_args(args.agent)
    permission_values = [] if no_aws else (args.permission or [])
    profiles, permissions = parse_permission_args(permission_values)
    role_name, roles, no_role = session_roles(args.role or [], permission_values, args.no_role)
    launch_ide = grouped.get("launch_ide", True)
    attach = grouped.get("attach")  # with no editor, the session attaches the SSH way itself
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
            "role_name": role_name, "roles": roles or None, "no_role": no_role,
            "region": args.region,
            "ask_access": args.ask_access, "escalation_guard": args.escalation_guard,
            "exfiltration_guard": grouped.get("exfiltration_guard"),
            "extensions": grouped.get("extensions"), "tools": grouped.get("tools"), "egress": grouped.get("egress"),
            "analysis": analysis_overrides(grouped.get("report_after"), grouped.get("monitor_every")),
            "budget": budget_overrides(grouped.get("token_budget"), grouped.get("aws_budget")),
            "agent": agents, "ide": grouped.get("ide"), "attach": attach,
        },
    )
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
        policy_files=args.policy_file, roles=args.role,
        no_role=True if args.no_role else None,
        region=args.region, ask_access=args.ask_access, escalation_guard=args.escalation_guard,
        exfiltration_guard=grouped.get("exfiltration_guard"),
        extensions=grouped.get("extensions"), tools=grouped.get("tools"), egress=grouped.get("egress"),
        launch_ide=launch_ide, config_path=str(args.config) if args.config else None,
        org=org if org or args.org is None else "",  # "" recorded, so Start again keeps "no organization"
        report_after=grouped.get("report_after"), monitor_every=grouped.get("monitor_every"),
        token_budget=grouped.get("token_budget"), aws_budget=grouped.get("aws_budget"),
        agent=(agents[0] if len(agents) == 1 else agents) if agents else None, ide=grouped.get("ide"),
        attach=grouped.get("attach"), settings=settings, git_credentials=grouped.get("git_credentials"),
    )
    options.update(recorded)  # as the Web UI records them, so its Start again shows them in their fields
    if args.remote:
        # The folder itself: Start again and a schedule's run come back to it, not to remote.folders.
        options.update({"template": args.template, "new_folder": str(workspace) if args.new_folder else None})
        template = config.remote.template_named(args.template)  # ValueError for a name the settings lack
        if not task.strip() and not (template and template.task):
            raise ValueError("--remote needs the agent's first instruction: --task TEXT or --task @FILE")
    if scheduled:
        return schedule_start(args, workspace, options, task, without_role=bool(config.no_role and config.profiles))
    if args.remote:
        return start_remote(args, config, workspace, options, task)
    session = Session(
        config, str(workspace), launch_ide=launch_ide, assume_yes=args.yes, config_path=args.config,
        options=options,
    )
    try:
        session.start()
        if not launch_ide:
            print(container_shell_box(session))
        tag_host_prompts(session)
        session.wait()
    except (ClientError, BotoCoreError) as e:  # e.g. ProfileNotFound, AccessDenied on AssumeRole
        print(f"AWS error: {e}", file=sys.stderr)
        return 1
    finally:
        session.stop()
    return 0


def start_remote(args: argparse.Namespace, config: Config, workspace: Path, options: dict[str, Any],
                 task: str) -> int:
    """`start --remote`: the session on an instance (remote.py); this computer can then be closed."""
    from .remote import RemoteError, launch

    layout = Layout()
    if args.new_folder and args.continue_session:
        raise ValueError("--continue carries a local conversation on: a new folder has none")
    try:
        carry = continue_locally_started(config, layout, workspace) if args.continue_session else None
        launch(config, layout, workspace, task.strip(), options, carry_on=carry,
               confirm_send=lambda plan: confirm_plan(plan.warnings, "Start the instance and send these files?",
                                                      args.yes),
               template=args.template, new_folder=args.new_folder)
    except RemoteError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (ClientError, BotoCoreError) as e:
        print(f"AWS error: {e}", file=sys.stderr)
        return 1
    return 0


def confirm_plan(warnings: list[str], question: str, assume_yes: bool) -> bool:
    """
    A remote start's yes (`-y`: given). With warnings (no cactus role on the
    instance, printed with the plan), the word itself: a reflex `y` is not enough.
    """
    if assume_yes:
        return True
    if warnings:
        return input(f"{question} Without the cactus role: type yes to confirm: ").strip().lower() == "yes"
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def schedule_start(args: argparse.Namespace, workspace: Path, options: dict[str, Any], task: str,
                   without_role: bool = False) -> int:
    """
    `start --at TIME` without --continue: a new session started then, as the
    Web UI's Schedule > New schedules one (schedule.py). Its options are the
    start's record, which is what the Web UI's form sends: they are checked
    again, on the settings of then, when it starts. A remote one without the
    cactus role (`without_role`) is confirmed now: nobody is asked when it starts.
    """
    from .limits import hhmm, parse_when
    from .schedule import add_start_job

    if args.remote and without_role:
        print("WITHOUT THE CACTUS ROLE, on an instance that runs alone (discouraged): each profile's own role, with "
              "no boundary but that role's, its source's credentials on the instance; an SSO profile's own credentials, "
              "with no session policy, requests or revocation.")
        if not confirm_plan(["no cactus role"], "Schedule it?", args.yes):
            print("Not scheduled.")
            return 1
    where = "remote" if args.remote else "local"
    job_options = {**options, "remote": args.remote or None}
    job = add_start_job(Layout(), parse_when(args.at), where, job_options,
                        str(workspace), task, by="cli")
    print(f"A new {where} session on {workspace} starts at {hhmm(job.when)} ({job.id}).")
    if args.remote:
        print("It starts if the Web UI's server (cactus-ui) or `cactus schedule run` is running then; otherwise as "
              "soon as one starts (within a day).")
    else:
        print("It starts if the Web UI's server (cactus-ui) is running then, where its permission requests are "
              "answered; otherwise as soon as it starts (within a day).")
    print(f"cactus schedule cancel {job.id} cancels it.")
    return 0


def task_text(value: Optional[str]) -> str:
    """--task TEXT, or @FILE: that file's text (curl's convention)."""
    if not value:
        return ""
    if not value.startswith("@"):
        return value
    try:
        return Path(value[1:]).expanduser().read_text(encoding="utf-8")
    except OSError as e:
        raise ValueError(f"--task {value}: {e}") from e


def new_folder_arg(args: argparse.Namespace) -> Path:
    """--new-folder: a path that must not exist yet, or a bare name under remote.folders."""
    from .remote import RemoteError, new_folder_target

    try:
        return new_folder_target(Config.load(config_path=args.config, org=selected_org(args)), args.workspace)
    except RemoteError as e:
        raise ValueError(f"--new-folder: {e}") from e


# --- --ide none: the container from another terminal ------------------------------------


def container_shell_box(session: Any) -> str:
    """
    The one command that opens a shell in the session's container from
    another terminal, framed so it stands out from the start's output. The
    session's terminal stays the host's: its questions are answered there.
    """
    from .devcontainer import running_container

    if session.editor.attach != ATTACH_SSH:  # --ide none,attach=dev-container: asked for, so said how
        return (f"No editor, with Dev Containers: the container starts when an editor opens the folder, or with "
                f"devcontainer up --workspace-folder {shlex.quote(str(session.folder))}")
    if not running_container(session.workspace_path):
        return "No editor, and the session's container was not found: cactus stop, then start again."
    workspace = shlex.quote(session.workspace_path)
    lines = ["A shell in the container, from another terminal:",
             f"  cactus shell {workspace}",
             *(f"  cactus shell {workspace} {agent.cli_command}" + ("   (the agent)" if i == 0 else "")
               for i, agent in enumerate(session.agents)),
             "Its prompt says [cactus container]. This terminal is the host's: cactus asks here."]
    width = max(len(line) for line in lines)
    green = "\033[32m" if color_on() else ""
    reset = "\033[0m" if green else ""
    rows = [f"{green}│{reset} {line:<{width}} {green}│{reset}" for line in lines]
    return "\n".join([f"\n{green}┌{'─' * (width + 2)}┐{reset}", *rows, f"{green}└{'─' * (width + 2)}┘{reset}"])


def host_tag() -> str:
    """The prefix of the session's own questions in its terminal: the host, not the container."""
    return "\033[1;33mcactus (host)\033[0m " if color_on() else "cactus (host) "


def tag_host_prompts(session: Any) -> None:
    """
    The questions the running session asks in this terminal (permission
    requests, alerts, budget), tagged as the host's: with a shell in the
    container open next to it, the two must not be mistaken for each other.
    """
    import functools

    def ask(prompt: str) -> str:
        body = prompt.lstrip("\n")
        return input(prompt[:len(prompt) - len(body)] + host_tag() + body)

    for name in ("handle_requests", "handle_alerts"):
        method = getattr(session, name, None)
        if callable(method):
            setattr(session, name, functools.partial(method, prompt_input=ask))


# --- start --continue: a session carried on -----------------------------------------------


def carry_on(args: argparse.Namespace) -> int:
    """
    `start --continue` without --remote: the session <workspace> names, as
    it is (its settings, its policies): a local one running there resumed
    after its usage limit, or a remote one continued on its instance.
    """
    given = [flag for flag, dest in SHAPING_OPTIONS if getattr(args, dest, None) not in (None, False, [])
             or (dest == "ask_access" and args.ask_access is False)]
    if given:
        raise ValueError(f"--continue carries a session on as it started: {', '.join(given)} would start a new one "
                         f"(--continue takes --at, --task, -y, -c and --org)")
    layout = Layout()
    task = task_text(args.task)
    kind, target = continue_target(layout, args.workspace)
    if kind == "remote":
        return continue_remote(args, layout, target, task)
    return resume_local(args, layout, target, task)


def running_sessions(layout: Layout) -> dict[str, str]:
    """The local sessions whose process is alive: session id -> workspace."""
    from .host import process_alive
    from .session import read_active

    found = {}
    for active_file in sorted(layout.workspaces.glob("*/active.json")):
        active = read_active(active_file) or {}
        pid = str(active.get("pid", ""))
        if pid.isdigit() and process_alive(int(pid)) and active.get("session_id"):
            found[str(active["session_id"])] = str(active.get("workspace") or "")
    return found


def continue_target(layout: Layout, value: str) -> tuple[str, str]:
    """
    ("remote", remote id) or ("local", session id): a remote id, a running
    session's id, or a workspace (its running local session first, else its
    remote session with work on an instance).
    """
    from .devcontainer import workspace_hash
    from .remote import OPEN_STATUSES, REMOTE_ID_PATTERN, list_states
    from .session import read_active

    if REMOTE_ID_PATTERN.match(value):
        return "remote", value
    running = running_sessions(layout)
    if value in running:
        return "local", value
    if re.match(r"^[\w-]{1,64}$", value) and (layout.session_dir(value) / "meta.json").is_file():
        raise ValueError(f"session {value} is not running: a local session is resumed while it runs")
    workspace = str(Path(value).expanduser().resolve())
    active = read_active(layout.active_file(workspace_hash(workspace))) or {}
    if str(active.get("session_id") or "") in running:
        return "local", str(active["session_id"])
    remote = next((s.id for s in list_states(layout) if s.workspace == workspace and s.status in OPEN_STATUSES
                   and s.instance_id), None)
    if remote:
        return "remote", remote
    raise ValueError(f"nothing to continue on {workspace}: no local session runs there, and no remote session has "
                     f"its work on an instance. To carry its last conversation to a new remote session: "
                     f"cactus start --remote --continue {shlex.quote(value)}")


def continue_remote(args: argparse.Namespace, layout: Layout, target: str, task: str) -> int:
    """A remote session carried on on its stopped instance: now, or --at a time (a job of the schedule)."""
    from .limits import hhmm, parse_when
    from .remote import RemoteError, continue_session
    from .schedule import add_job, cancel_job, waiting_for

    print_banner()
    if args.at and args.at.strip().lower() != "now":
        job = add_job(layout, target, parse_when(args.at), task, by="cli",
                      config=str(args.config.resolve()) if args.config else None)
        print(f"Remote session {target} continues at {hhmm(job.when)} ({job.id}).")
        print("It runs if the Web UI's server (cactus-ui) or `cactus schedule run` is running then; otherwise as "
              f"soon as one starts (within a day). cactus schedule cancel {job.id} cancels it.")
        return 0
    config = Config.load(config_path=args.config, org=selected_org(args))
    if waiting_for(layout, target):
        print(f"A scheduled continuation of {target} is set too: it is cancelled, since it continues now.")
        cancel_job(layout, target)
    try:
        continue_session(config, layout, target, task,
                         confirm_send=lambda plan: confirm_plan(plan.warnings, "Start the instance and continue it?",
                                                                args.yes))
    except RemoteError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (ClientError, BotoCoreError) as e:
        print(f"AWS error: {e}", file=sys.stderr)
        return 1
    return 0


def resume_local(args: argparse.Namespace, layout: Layout, session_id: str, task: str) -> int:
    """A running local session's agent resumed: when its usage limit resets, or --at a time. Its own process does it."""
    from .limits import LimitHit, hhmm, load_state, parse_when, write_request

    session_dir = layout.session_dir(session_id)
    if args.at:
        at = parse_when(args.at)
    else:
        limit = (load_state(session_dir) or {}).get("limit") or {}
        if not limit:
            raise ValueError(f"the agent of session {session_id} has not reached a usage limit: --at TIME (or now) "
                             f"resumes it anyway")
        resets = datetime.fromisoformat(limit["resets_at"]) if limit.get("resets_at") else None
        at = LimitHit(agent=str(limit.get("agent", "")), resets_at=resets).resume_at()
    write_request(session_dir, "schedule", at, by="cli", message=task)
    print(f"The agent of session {session_id} resumes at {hhmm(at)} (its process applies it within seconds). "
          f"cactus schedule cancel {session_id} cancels it.")
    return 0


def continue_locally_started(config: Config, layout: Layout, workspace: Path) -> Callable[[], Any]:
    """
    --remote --continue: the workspace's last conversation must exist
    (checked now); what `launch` calls once the plan's checks passed and the
    user said yes: the workspace's session stopped if it runs, and that
    conversation read, as it is once the session is over.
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

    def carry() -> Any:
        if layout.active_file(ws_hash).exists():
            print("Stopping the session running on this workspace, so the remote one starts from its files...")
            if not stop_workspace(str(workspace), layout):
                raise RemoteError("the running session did not stop: stop it, then start the remote one")
        return conversation()

    return carry


# --- schedule ----------------------------------------------------------------------------


def cmd_schedule(args: argparse.Namespace) -> int:
    from .limits import hhmm
    from .schedule import Runner, load_jobs

    layout = Layout()
    if args.action == "cancel":
        if not args.job:
            raise ValueError("cancel: a job's id, a remote session's, a local session's, or a workspace")
        return cancel_scheduled(layout, args.job)
    if args.job:
        raise ValueError(f"{args.action} takes no argument")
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
    resumes = local_resumes(layout)
    if not jobs and not resumes:
        print("Nothing scheduled.")
        return 0
    for job in sorted(jobs, key=lambda j: j.at):
        print(f"  {job.id}  {job.status:<9}  {_job_what(job)}  at {hhmm(job.when)}"
              + (f"  ({job.detail})" if job.detail else ""))
    for session_id, workspace, at in resumes:
        print(f"  {session_id}  scheduled  resume {workspace}  at {hhmm(at)}")
    return 0


def local_resumes(layout: Layout) -> list[tuple[str, str, datetime]]:
    """The running local sessions whose agent is set to resume: (session id, workspace, when)."""
    from .limits import load_state

    found = []
    for session_id, workspace in running_sessions(layout).items():
        state = load_state(layout.session_dir(session_id)) or {}
        if state.get("status") == "scheduled" and state.get("at"):
            try:
                found.append((session_id, workspace, datetime.fromisoformat(str(state["at"]))))
            except ValueError:
                continue
    return sorted(found, key=lambda entry: entry[2])


def cancel_scheduled(layout: Layout, target: str) -> int:
    """
    A job (by its id, its remote session's, or its workspace), or the resume
    set on a running local session (by its id or its workspace).
    """
    from .devcontainer import workspace_hash
    from .limits import write_request
    from .remote import OPEN_STATUSES, REMOTE_ID_PATTERN, list_states
    from .schedule import JOB_ID, cancel_job
    from .session import read_active

    job = cancel_job(layout, target)
    running = running_sessions(layout)
    session_id = target if target in running else ""
    if job is None and not session_id and not (JOB_ID.match(target) or REMOTE_ID_PATTERN.match(target)):
        workspace = str(Path(target).expanduser().resolve())
        job = cancel_job(layout, workspace)  # a new session scheduled on it
        remote = next((s.id for s in list_states(layout) if s.workspace == workspace and s.status in OPEN_STATUSES),
                      None)
        job = job or (cancel_job(layout, remote) if remote else None)
        active = read_active(layout.active_file(workspace_hash(workspace))) or {}
        session_id = str(active.get("session_id") or "") if str(active.get("session_id") or "") in running else ""
    if job is not None:
        print(f"Cancelled {job.id} ({_job_what(job)}).")
    if session_id:
        write_request(layout.session_dir(session_id), "cancel", by="cli")
        print(f"Cancelled the resume of session {session_id}, if one was set (its process applies it within "
              f"seconds).")
    if job is None and not session_id:
        print("Nothing scheduled for that.")
        return 1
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


def print_remote_notices() -> None:
    """Remote sessions whose work is still on their instance: said whenever cactus runs, until fetched."""
    try:
        from .remote import pending_notices
        for line in pending_notices(Layout()):
            print(line, file=sys.stderr)
    except Exception:  # nosec B110: a reminder must never stop a command
        pass


# --- setup channel -----------------------------------------------------------------------

CHANNEL_ACTIONS = ("test", "companion", "bots")


def setup_channel(args: argparse.Namespace) -> int:
    """`cactus setup channel [test | companion | bots]`: Telegram on the mobile device (none: pair the bot)."""
    import getpass

    from . import totp
    from .channel import ChannelError, ChannelStore, connect, provider

    if args.action is not None and args.action not in CHANNEL_ACTIONS:
        raise ValueError(f"setup channel {args.action}: the actions are {', '.join(CHANNEL_ACTIONS)} (none: pair)")
    store = ChannelStore(Layout().channel)
    try:
        loaded = Config.load(config_path=args.config)
        service = provider(loaded.channel.type or "telegram")
        if args.action == "companion":
            return companion_pairing(store, service, args.new, loaded)
        if args.action == "bots":
            return session_bots(store, args.cleanup, add=args.add)
        if args.action == "test":
            messenger = connect(service.type, store)
            messenger.send("cactus: a test message from your computer.")
            print(f"Sent to {messenger.pairing.username or messenger.pairing.chat} on {service.title}.")
            return 0
        secret = None
        if args.new or store.secret(service) is None:
            print(service.secret_help[0].upper() + service.secret_help[1:])
            secret = getpass.getpass(f"{service.secret_label} (not shown): ")
        start = service.begin(store, secret)
        print(f"\n{service.title}: {start.instructions} Waiting up to 3 minutes...")
        pairing = service.finish(store, start)
        print(f"Paired with {pairing.username or pairing.user} on {service.title}.")
        for starts in [s for s, wanted in ((False, args.totp), (True, args.totp_starts)) if wanted]:
            seed = totp.new_seed()
            uri = totp.provisioning_uri(seed, (pairing.bot or service.type) + (" starts" if starts else ""))
            print("\nAdd this to your authenticator app" + (" as the entry for starting instances from the chat"
                                                             if starts else "") + " (scan it, or type the key):")
            if shutil.which("qrencode"):  # on stdin: the seed stays out of the process list
                subprocess.run(["qrencode", "-t", "ANSIUTF8"], input=uri.encode(), check=False)
            else:
                print("  (no QR code: install qrencode to scan one, apt install qrencode or brew install qrencode)")
            print(f"  key: {seed}\n  link: {uri}")
            code = input("Then the code it shows, to check: ").strip()
            if totp.verify(seed, code) is None:
                print(f"That code does not match: the authenticator was not saved. Run cactus setup channel "
                      f"{'--totp-starts' if starts else '--totp'} again.", file=sys.stderr)
                return 1
            store.save_totp_seed(seed, starts=starts)
            print("Entry saved: starting an instance from the chat now needs a code from it." if starts else
                  "Authenticator saved: high-risk requests from your mobile device now need a code from it "
                  "(channel.totp; false turns it off).")
        print(f"\nIn the config (cactus settings, or the Web UI's Settings): channel.type: {service.type}.")
        return 0
    except ChannelError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def companion_pairing(store: Any, service: Any, new_key: bool, config: Config) -> int:
    """
    `cactus setup channel companion`: the companion's page hosted in the account of
    remote.profile (made the first time, once asked), then the QR code the
    companion scans, with a key shared with this computer and the Identity
    Center portals of the AWS config, shown on this screen only (it never
    goes through a chat); and the cactus chat's menu button and a Pair
    button, which open the companion.
    """
    import botocore.session

    from .channel import ChannelError
    from .companion import CompanionError, Pairing, open_from_chat, portals
    from .remotesetup import SetupError, hosted_page, prepare_page, record_page
    from .sessionbots import cactus_bot

    pairing = store.pairing(service)
    if pairing is None or not pairing.bot:
        print("Error: pair Telegram first: cactus setup channel", file=sys.stderr)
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


def session_bots(store: Any, remove: bool, add: bool = False) -> int:
    """
    `cactus setup channel bots`: the session bots the cactus bot made;
    --add makes one more now (a tap); --cleanup gives up those no session uses.
    """
    from . import sessionbots
    from .remote import open_ids

    if add:
        bot = sessionbots.add(store, say=print)
        print(f"@{bot.username} is ready: a remote session takes it when the other bots are busy.")
        return 0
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
    The KEY=VALUE items of -b, -w, --ide, --egress, --git and --scan
    (GROUPED_OPTIONS): the start options they stand for, under the record's
    names, and the `--set` items of the other keys of each section. Two take
    a bare item too: --egress its mode, --ide the editor (or none: no editor,
    `launch_ide` false).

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
                    if flag == "--ide" and item in (*EDITORS, NO_IDE):
                        if item == NO_IDE:
                            options["launch_ide"] = False
                        else:
                            options["ide"] = item
                        continue
                    bare = {"--egress": EGRESS_MODES, "--ide": (*EDITORS, NO_IDE)}.get(flag)
                    modes = f"{', '.join(bare)} or " if bare else ""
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
    elif name in ("attach", "exfiltration_guard"):
        choices = ATTACH_MODES if name == "attach" else EXFILTRATION_LEVELS
        if raw not in choices:
            raise ValueError(f"{where}{raw!r}: expected {', '.join(choices)}")
        options[name] = raw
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
    if args.file and str(args.file) == "channel" and not args.file.exists():
        return setup_channel(args)
    if args.action is not None:
        raise ValueError(f"setup {args.file} {args.action}: an action follows `setup channel` only")
    if args.totp or args.totp_starts or args.new or args.add:
        raise ValueError("--totp, --totp-starts, --new and --add are for `setup channel`")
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


def cmd_settings(args: argparse.Namespace) -> int:
    """
    `cactus settings`: the configuration file shown, one key read, keys set,
    or the file edited. Every write is the whole file checked as a start
    checks it (an organization's laid over the main one), then written in
    one go, as the Web UI's Settings write it: a value Cactus would refuse
    never lands in the file.
    """
    from .config import DEFAULT_CONFIG_PATH, SETTING_PATTERN, org_config_path

    main_path = (args.config or DEFAULT_CONFIG_PATH).expanduser()
    path = org_config_path(args.org, Config.load(config_path=args.config).orgs_dir) if args.org else main_path
    if args.edit:
        if args.items:
            raise ValueError("-e edits the whole file: no KEY with it")
        return edit_settings(args, path, main_path)
    if not args.items:
        print(f"# {path}")
        text = _settings_text(path)
        print(text.rstrip("\n") if text.strip() else "# (empty: every key has its default; docs/configuration.md)")
        return 0
    writes = [item for item in args.items if SETTING_PATTERN.match(item)]
    reads = [item for item in args.items if item not in writes]
    if writes and write_settings(args, path, main_path, writes) != 0:
        return 1
    for key in reads:
        print(f"{key}: {setting_value(args, path, main_path, key)}")
    return 0


def _settings_text(path: Path) -> str:
    if path.is_symlink():
        raise ValueError(f"{path} is a symbolic link: cactus reads and writes only a file of its own")
    try:
        return path.read_text(encoding="utf-8") if path.is_file() else ""
    except OSError as e:
        raise ValueError(f"cannot read {path}: {e}") from e


def _settings_data(text: str, path: Path) -> dict[str, Any]:
    import yaml

    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        raise ValueError(f"{path} is not valid YAML: {e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a YAML mapping")
    return data


def check_settings(data: dict[str, Any], org: Optional[str], main_path: Path) -> Config:
    """The file's mapping as a start reads it (an organization's over the main file); ValueError when refused."""
    from .config import KNOWN_KEYS, overlay

    unknown = sorted(set(data) - KNOWN_KEYS)
    if unknown:
        raise ValueError(f"unknown keys: {', '.join(unknown)} (docs/configuration.md lists them)")
    if org and "orgs_dir" in data:
        raise ValueError("orgs_dir belongs in the main config, not in an organization's file")
    base = _settings_data(_settings_text(main_path), main_path) if org else {}
    return Config._from_dict(overlay(base, data) if org else data)


def write_settings(args: argparse.Namespace, path: Path, main_path: Path, items: list[str]) -> int:
    """KEY=VALUE, KEY+=VALUE, KEY= (removed: the default applies), as `start -s` reads them, written to the file."""
    import yaml

    from .config import SETTING_PATTERN, apply_settings

    text = _settings_text(path)
    data = _settings_data(text, path)
    try:
        apply_settings(data, items)
    except ValueError as e:  # said as `start -s` says it: here the item is the command's own
        raise ValueError(str(e).removeprefix("--set ")) from None
    for item in items:  # KEY=: the key leaves the file, rather than staying as null
        match = SETTING_PATTERN.match(item)
        if match and match.group(2) == "=" and not match.group(3).strip():
            *parents, leaf = match.group(1).split(".")
            node: Any = data
            for key in parents:
                node = node.get(key) if isinstance(node, dict) else None
            if isinstance(node, dict):
                node.pop(leaf, None)
    check_settings(data, args.org, main_path)
    if any(line.lstrip().startswith("#") for line in text.splitlines()) and not args.yes:
        try:
            answer = input(f"{path} has comments, which writing it drops (cactus settings -e keeps them). "
                           f"Write it? [y/N] ")
        except EOFError:
            raise ValueError("no terminal to confirm on; pass --yes") from None
        if answer.strip().lower() not in ("y", "yes"):
            print("Nothing written.")
            return 1
    _save_settings(path, yaml.safe_dump(data, default_flow_style=False, sort_keys=False, allow_unicode=True))
    print(f"Written to {path}: {', '.join(items)}")
    return 0


def _save_settings(path: Path, text: str) -> None:
    from .credentials import atomic_write

    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(path, text, 0o600)
    except OSError as e:
        raise ValueError(f"cannot write {path}: {e}") from e


def setting_value(args: argparse.Namespace, path: Path, main_path: Path, key: str) -> str:
    """A key's value: the file's, else the default a start would use, said as such."""
    import dataclasses

    import yaml

    from .config import overlay

    if not re.match(r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)*$", key):
        raise ValueError(f"{key!r}: a key (egress.mode), KEY=VALUE or KEY+=VALUE")
    data = _settings_data(_settings_text(path), path)
    if args.org:
        data = overlay(_settings_data(_settings_text(main_path), main_path), data)

    def plain(value: Any) -> Any:
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            value = dataclasses.asdict(value)
        if isinstance(value, dict):
            return {str(k): plain(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [plain(v) for v in value]
        return str(value) if isinstance(value, Path) else value

    def shown(value: Any) -> str:
        text = yaml.safe_dump(plain(value), default_flow_style=True, sort_keys=False, allow_unicode=True).strip()
        return text[:-4].strip() if text.endswith("\n...") else text

    node: Any = data
    for depth, part in enumerate(key.split(".")):
        if depth == 1 and isinstance(node, str) and key.startswith("egress."):
            node = {"mode": node}  # `egress: allowlist` is short for {mode: allowlist}
        if not isinstance(node, dict) or part not in node:
            break
        node = node[part]
    else:
        return shown(node)
    value: Any = check_settings(data, None, main_path)
    for part in key.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif hasattr(value, part) and not callable(getattr(value, part)):
            value = getattr(value, part)
        else:
            return "not set (its default: docs/configuration.md)"
    return f"{shown(value)}  (default)"


def edit_settings(args: argparse.Namespace, path: Path, main_path: Path) -> int:
    """
    -e: the file in $VISUAL or $EDITOR, as text (its comments kept), on a
    copy: checked when the editor closes, saved only once it passes, as
    visudo does; refused, it is offered again.
    """
    import tempfile

    editor = shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi")
    text = _settings_text(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, draft = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        while True:
            try:
                subprocess.run([*editor, draft], check=False)  # the user's own editor
            except OSError as e:
                raise ValueError(f"cannot run {editor[0]} ($VISUAL, $EDITOR): {e}") from e
            edited = Path(draft).read_text(encoding="utf-8")
            if edited == text:
                print("No change.")
                return 0
            try:
                check_settings(_settings_data(edited, path), args.org, main_path)
            except ValueError as e:
                print(f"Error: {e}", file=sys.stderr)
                if input("Edit it again? [Y/n] ").strip().lower() in ("n", "no"):
                    print("Nothing saved.")
                    return 1
                continue
            _save_settings(path, edited if edited.endswith("\n") else edited + "\n")
            print(f"Saved {path}.")
            return 0
    finally:
        Path(draft).unlink(missing_ok=True)


def shell_command(container: str, folder: Optional[str], command: list[str], terminal: bool) -> list[str]:
    """`docker exec` into the session's container as the agent's user, in its folder."""
    from .sshremote import CONTAINER_USER

    return ["docker", "exec", *(["-it"] if terminal else ["-i"]), "-u", CONTAINER_USER,
            *(["-w", folder] if folder else []), container, *(command or ["bash", "-l"])]


def cmd_shell(args: argparse.Namespace) -> int:
    """`cactus shell`: the running session's container from another terminal (--ide none's way in)."""
    from .devcontainer import container_folder, running_container

    workspace = str(resolve_workspace(args.workspace))
    container = running_container(workspace)
    if not container:
        print(f"Error: no session's container runs on {workspace} (cactus start {shlex.quote(workspace)} "
              f"--ide none starts one)", file=sys.stderr)
        return 1
    command = shell_command(container, container_folder(container), args.shell_command,
                            sys.stdin.isatty() and sys.stdout.isatty())
    try:
        return subprocess.run(command, check=False).returncode
    except KeyboardInterrupt:
        return 130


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


def _when(stamp: str) -> str:
    """An ISO time as `YYYY-MM-DD HH:MM`, or `?`."""
    return stamp[:16].replace("T", " ") if stamp else "?"


def cmd_status(args: argparse.Namespace) -> int:
    """
    `cactus status`: the version, and the sessions running now. Local ones are
    those whose process is alive (active.json); remote ones those whose work has
    not come back. From this computer's records only: no AWS or network call, so
    it answers at once and without a sign-in (a remote instance's own state is in
    the Web UI's Sessions).
    """
    from . import __version__
    from .remote import OPEN_STATUSES, list_states
    from .session import live_sessions, permission_summary
    from .updates import status as update_status

    layout = Layout()
    update = update_status(None, layout)
    newer = f" ({update['latest']} is available: ./install.sh --update)" if update["newer"] else ""
    print(f"Cactus {__version__}{newer}")

    local = live_sessions(layout)
    remote = [s for s in list_states(layout) if s.status in OPEN_STATUSES and s.instance_id]
    if not local and not remote:
        print("No session is running.")
        return 0
    if local:
        print("\nLocal sessions (cactus stop <workspace>):")
        for active, meta in sorted(local, key=lambda item: item[1].start_time if item[1] else ""):
            workspace = str(active.get("workspace") or (meta.workspace_path if meta else "") or "?")
            print(f"  {active.get('session_id', '?')}  started {_when(meta.start_time if meta else '')}  {workspace}")
            if meta:
                what = [", ".join(meta.agents) or "no agent", meta.ide or "no editor"]
                if active.get("api"):
                    what.append("Web UI")
                aws = permission_summary(meta)
                what.append(", ".join(aws) if aws else "no AWS")
                print(f"      {'; '.join(what)}")
    if remote:
        print("\nRemote sessions, work not yet brought back (cactus stop <id>):")
        for state in remote:
            print(f"  {state.id}  started {_when(state.launched_at)}  {state.workspace}"
                  f"{'  (new folder)' if state.new_folder else ''}")
            print(f"      {state.profile}, {state.region}; instance {state.instance_id}")
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    from .report import run_report, scan_config, scan_options  # boto3 CloudTrail + docker: imported only when needed
    from .session import load_metadata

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

    # The session's own configuration and analysis choices, as it started; -c, --org and the options here win.
    # A malformed id reads no record (it names no path) and run_report refuses it.
    meta = load_metadata(layout.session_dir(args.session_id)) if re.fullmatch(r"cactus-[0-9a-f]{16}", args.session_id) else None
    config = scan_config(meta, config_path=args.config, org=args.org)
    scan_options(config, level=args.level, athena=args.athena, engine=args.engine,
                 notify=False if args.no_notify else None)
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
