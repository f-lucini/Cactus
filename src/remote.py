"""
Remote sessions, the computer's side: a session on an EC2 instance, for work
that goes on while the computer is off (`cactus start --remote`).

The instance is the session's host. It runs the same session code as the
computer (remotehost.py), with no editor: the agent's CLI takes the task and
each new input from the channel (Claude Code, Codex, or with Cursor or Kiro
and no agent, their own CLI), and the session's checks, policies, egress
proxy and journal are the ones a local session has. The computer decides
everything before the instance exists (the config, the profiles, the
policies the user confirms) and sends only what this one session needs.

Where it runs: an account of its own (`remote.profile`), best one only the
user can reach, in the subnet the user names, or the network Set up made
(remotesetup.py, which also builds an image with the tools in it, and keeps
what costs only when asked) (`remote.subnet`, with a way
out: the instance gets a private address only, behind a NAT; a public
address only in a public subnet the user allows, `remote.public_subnet`,
never reachable from the internet), with a security group and
the VPC's EC2 Instance Connect Endpoint made at the first start when there
are none, and kept (they cost nothing; `clean_up` removes them, and the
disk key, once no session needs them). No instance role. Its disk is
encrypted with a KMS key only the user may use, the session's own unless one
is kept (`remote.disk_key`, diskkey.py).

How the computer reaches it: SSH with a key made on this computer for this
session, through the VPC's EC2 Instance Connect Endpoint (an IAM-authorized
tunnel to port 22, which the security group opens to the endpoint only).
Systems Manager's agent and EC2 Instance Connect's key lookup are removed
at the first boot, and the computer checks they are gone before it sends
anything: whoever else may use Session Manager, Instance Connect or the
endpoint in that account has no way in without that key. ssh refuses every
forwarding: the instance can never reach back into the computer.

The session's AWS credentials: the user's own temporary credentials of each
session profile (an IAM user's keys are never sent: a session token of
theirs is), sent to the instance's memory, where the session scopes them down
for the container as a local one does on the computer (session.py). They end
with their profile's session (an Identity Center permission set: 1 to 12
hours); the agent then goes on without AWS, or the session ends
(`remote.end_with_credentials`). With `remote.mobile_signin` (off unless
set), before they end the session asks for an IAM Identity Center sign-in on
the user's mobile device, in the Telegram companion (companion.py), and gets
a token of its own, renewed while that sign-in lasts and logged out at its
end. The computer sends, from the cactus bot, a Sign in button with a request
only the paired companion accepts, and the instance the key its reply is
sealed with. The computer's own SSO login never leaves it.

What else it gets: in its home directory (encrypted EBS) the cactus package,
the session's config (dataclasses as JSON, with the computer's file paths
replaced), the inline policy files and the folder's snapshot (shadow.py); in
/run/cactus/<id> (memory only) the git tokens, an editor CLI's API key, the
token and pairing of the session's own bot (sessionbots.py: never the cactus
bot's, which stays here) and the authenticator seed. The agent's login goes
to its home on the volume while the session runs.

When it ends (the agent done with its task and `remote.done_minutes` with no reply, or idle for `remote.idle_minutes`,
`remote.max_hours`, /stop), the instance commits the folder, deletes the secrets and stops
itself; an OS-level shutdown, set again at every boot, stops it at
`max_hours` whatever the session does. A stopped instance costs only its
volume. Back at the computer, `cactus stop <workspace>` (or Bring back in the
Web UI) starts it again if needed, brings the work back (applied to the
folder where it changed nothing of the user's; otherwise to a new folder)
together with the session's records (journal, requests, meta.json: `cactus
scan` works on them), stops it, and terminates it once asked. A session the
computer stops leaves its instance up until the work is back.
"""

import base64
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import time
import types
import typing
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from .config import (
    GIT_IDENTITY_HOST,
    GIT_IDENTITY_SET,
    PROFILE_PATTERN,
    REGION_PATTERN,
    Config,
    Layout,
)
from .companion import b64u
from .credentials import atomic_write
from .escalation import reserve
from .launcher import ATTACH_DEV_CONTAINER

OS_USER = "admin"  # Debian's cloud images
REMOTE_HOME = f"/home/{OS_USER}"
REMOTE_ROOT = f"{REMOTE_HOME}/cactus-remote"
SECRETS_ROOT = "/run/cactus"  # /run is a tmpfs (systemd): memory only
PACKAGE_DIR = "/opt/cactus/lib"
PYTHON = "/opt/cactus/venv/bin/python"
# Debian's cloud images: no Systems Manager agent preinstalled (Ubuntu's has one, which registers at boot,
# before the user data could remove it, wherever the account attaches an instance profile by itself).
AMI_PARAMETER = "/aws/service/debian/release/13/latest/{arch}"
# Debian's public parameters, by remote.templates' `base`.
AMI_PARAMETERS = {"debian-13": AMI_PARAMETER, "debian-12": "/aws/service/debian/release/12/latest/{arch}"}
READY_FILE = "/var/lib/cactus/ready"
FAILED_FILE = "/var/lib/cactus/failed"
REMOTE_ID_PATTERN = re.compile(r"^r\d{8}-\d{6}-[0-9a-f]{6}$")
INSTANCE_ID_PATTERN = re.compile(r"^i-[0-9a-f]{8,17}$")
SNAPSHOT_BRANCH = "snapshot"
RESULT_BRANCH = "result"
# remote.git_history: the folder's branch in the instance's repo.git, and the agent's branches taken back there.
HISTORY_BRANCH = "history"
AGENT_REFS = "refs/agent/"
# The branches of the repositories inside the folder at the end (remotehost.take_nested), one prefix each; going,
# the branch of each of the user's that goes with its history, nested-history-<n> in repo.git.
NESTED_REFS = "refs/nested/"
NESTED_HISTORY_BRANCH = "nested-history-"
BOOT_TIMEOUT = 20 * 60
START_TIMEOUT = 45 * 60  # the tools image is built on the instance the first time
STOP_TIMEOUT = 10 * 60
MAX_RECORD_BYTES = 200 * 1024 * 1024
# The instance's own clock: a margin before the source credentials end, so the
# session stops cleanly instead of failing half-way through a call.
END_MARGIN = timedelta(minutes=5)

# The tag every instance and volume of a remote session carries: what the
# session policy's deny names when the session works in the instances' account.
REMOTE_TAG = "cactus:remote"
# The first of those denies (instance_deny_statements): a name that says what it does, like the guards'.
REMOTE_HOST_SID = reserve("DenyRemoteHost")

STATUS_LAUNCHING = "launching"
STATUS_LAUNCHED = "launched"
STATUS_FETCHED = "fetched"
STATUS_DESTROYED = "destroyed"
STATUS_FAILED = "failed"
OPEN_STATUSES = (STATUS_LAUNCHING, STATUS_LAUNCHED)


class RemoteError(Exception):
    """A remote session cannot be started, reached or brought back; the message says what to do."""


class InstanceUnreachable(RemoteError):
    """The instance cannot be connected to: stopped, or stopping."""


# --- the config as JSON ------------------------------------------------------------


def encode(value: Any) -> Any:
    """A config (nested dataclasses, lists, dicts, paths) as plain JSON values."""
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: encode(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [encode(v) for v in value]
    if isinstance(value, dict):
        return {str(k): encode(v) for k, v in value.items()}
    return value


def decode(kind: Any, value: Any) -> Any:
    """`encode`'s inverse, by the type hints: the instance rebuilds the config the computer resolved."""
    origin = typing.get_origin(kind)
    if origin in (typing.Union, types.UnionType):
        if value is None:
            return None
        options = [a for a in typing.get_args(kind) if a is not type(None)]
        return decode(options[0], value)
    if origin in (list, tuple):
        (item,) = typing.get_args(kind)[:1] or (Any,)
        return [decode(item, v) for v in value]
    if origin is dict:
        _, item = typing.get_args(kind)
        return {k: decode(item, v) for k, v in value.items()}
    if kind is Path:
        return Path(value)
    if is_dataclass(kind):
        hints = typing.get_type_hints(kind)
        given = {f.name: decode(hints[f.name], value[f.name]) for f in fields(kind) if f.init and f.name in value}
        result = kind(**given)
        for f in fields(kind):
            if not f.init and f.name in value:
                object.__setattr__(result, f.name, decode(hints[f.name], value[f.name]))
        return result
    return value


# --- state on the computer -----------------------------------------------------------


@dataclass
class RemoteState:
    """What the computer remembers of a remote session (~/.cactus/remote/<id>/state.json)."""

    id: str
    workspace: str
    ws_hash: str
    profile: str
    region: str
    status: str = STATUS_LAUNCHING
    instance_id: Optional[str] = None
    launched_at: str = ""
    ends_by: str = ""
    snapshot: str = ""
    task: str = ""
    channel: bool = False
    spot_request: Optional[str] = None
    endpoint: Optional[str] = None  # the VPC's EC2 Instance Connect Endpoint
    endpoint_rule: Optional[list[str]] = None  # Resources.endpoint_rule: removed with the instance
    session_key: Optional[str] = None  # a disk key of this session's own: deleted with its instance
    bot_id: Optional[int] = None  # its session bot (sessionbots.py), re-keyed and freed once its work is back
    bot: Optional[str] = None
    # The account that runs its instance: local sessions there get instance_deny_statements too (local_deny).
    instance_account: Optional[str] = None
    nat: bool = False  # it needs the NAT gateway of cactus's private network, made at its start
    user_data: Optional[str] = None  # SHA-256 of the user data it was launched with
    session_id: Optional[str] = None
    fetched_at: Optional[str] = None
    destroyed_at: Optional[str] = None
    notified: bool = False
    error: Optional[str] = None
    # The template it started from (remote.templates), and whether its folder is a new one, which exists on
    # this computer only once the work is back (the snapshot was empty: the instance made the base itself).
    template: Optional[str] = None
    new_folder: bool = False
    base: Optional[str] = None  # the instance's snapshot of a template's repositories, what the result is on
    repos: list[dict[str, Any]] = field(default_factory=list)  # those repositories, at the commits cloned
    # The template's repositories as this computer sent them: the only ones it clones when the work comes back,
    # whatever the instance's state names (it is the instance's writing).
    planned_repos: list[dict[str, Any]] = field(default_factory=list)
    runs: int = 1  # how many times it ran on its instance (continue_session adds one)
    continued_at: Optional[str] = None
    # The options it started with, its whole task included, as the start form sends them: the Web UI's "Edit and
    # start again" opens them. Never sent to the instance.
    start_options: Optional[dict[str, Any]] = None
    # remote.git_history: the folder's branch and its commit when the session started, what the agent's
    # commits come back onto.
    history_branch: Optional[str] = None
    history_base: Optional[str] = None
    # read_only_folders: the names of their copies on the instance (none of this computer's paths), which a
    # continued run keeps mounting.
    read_only: list[str] = field(default_factory=list)
    # The repositories inside the folder when the work came back, the agent's clones and the user's (nested_repos),
    # as checked here: their commits brought at Apply (bring_nested).
    nested: list[dict[str, Any]] = field(default_factory=list)
    # Going: the snapshot holds the files of the repositories inside the folder (`nested_files`), and those on a
    # branch went with its history (`nested_sent`: path, branch, the commit it started from).
    nested_files: bool = False
    nested_sent: list[dict[str, str]] = field(default_factory=list)

    def save(self, layout: Layout) -> None:
        directory = layout.remote_dir(self.id)
        layout.ensure_dirs(layout.remote, directory)
        atomic_write(directory / "state.json", json.dumps(asdict(self), indent=2) + "\n", 0o600)


def new_remote_id() -> str:
    return f"r{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"


def load_state(layout: Layout, remote_id: str) -> RemoteState:
    if not REMOTE_ID_PATTERN.match(remote_id):
        raise RemoteError(f"{remote_id!r} is not a remote session id (cactus stop <workspace>)")
    path = layout.remote_dir(remote_id) / "state.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise RemoteError(f"no remote session {remote_id} on this computer (cactus stop <workspace>)") from e
    known = {f.name for f in fields(RemoteState)}
    return RemoteState(**{k: v for k, v in data.items() if k in known})


def list_states(layout: Layout) -> list[RemoteState]:
    if not layout.remote.is_dir():
        return []
    states = []
    for directory in sorted(layout.remote.iterdir(), reverse=True):
        if REMOTE_ID_PATTERN.match(directory.name):
            try:
                states.append(load_state(layout, directory.name))
            except RemoteError:
                continue
    return states


def pending_notices(layout: Layout) -> list[str]:
    """One line per remote session whose work has not been brought back yet."""
    return [f"Remote session {s.id} ({Path(s.workspace).name}, started {s.launched_at[:16].replace('T', ' ')}) "
            f"has not been brought back: cactus stop {s.workspace}"
            for s in list_states(layout) if s.status in OPEN_STATUSES and s.instance_id]


def publish_notices(layout: Layout) -> int:
    """
    The same, once per remote session, as a notification for the Web UI and
    VS Code (notify.py): the user is back at the computer when its server
    starts. Returns how many were published.
    """
    from .notify import Notification, publish

    published = 0
    for state in list_states(layout):
        if state.status not in OPEN_STATUSES or not state.instance_id or state.notified:
            continue
        if publish(Notification(session_id=state.id, severity="medium", kind="remote",
                                title=f"Remote session {state.id} has work to bring back",
                                reasons=[f"Started {state.launched_at[:16].replace('T', ' ')} on its instance "
                                         f"{state.instance_id}.", f"Run: cactus stop {state.workspace}, or Bring back in Sessions"],
                                workspace=state.workspace), layout.notifications):
            state.notified = True
            state.save(layout)
            published += 1
    return published


# --- AWS --------------------------------------------------------------------------


def aws_session(profile: str, region: Optional[str]) -> Any:
    from .ssologin import profile_session
    session = profile_session(profile, region)
    if not session.region_name:
        raise RemoteError(f"profile {profile!r} has no region: set remote.region")
    return session


def check_subnet(ec2: Any, subnet: str, public_allowed: bool = False,
                 way_out_later: bool = False) -> tuple[str, bool]:
    """
    A subnet of the user's for the instance: it must exist and have a way
    out. Private by default (its way out a NAT: no inbound route at all). A
    public one (its default route to an internet gateway) only with
    `remote.public_subnet`: the instance then needs a public address to get
    out, and its security group is what keeps the internet out, with the
    instance's own firewall behind it (`bootstrap_script`). Returns its VPC
    and whether it is public. `way_out_later`: cactus's private network,
    whose NAT gateway is made at the start (remotesetup.py).
    """
    found = ec2.describe_subnets(SubnetIds=[subnet]).get("Subnets", [])
    if not found:
        raise RemoteError(f"no subnet {subnet} in this region")
    vpc = found[0]["VpcId"]
    tables = ec2.describe_route_tables(Filters=[{"Name": "association.subnet-id", "Values": [subnet]}]).get(
        "RouteTables", []) or ec2.describe_route_tables(Filters=[{"Name": "vpc-id", "Values": [vpc]},
                                                                {"Name": "association.main", "Values": ["true"]}]
                                                       ).get("RouteTables", [])
    routes = [r for t in tables for r in t.get("Routes", []) if r.get("DestinationCidrBlock") == "0.0.0.0/0"]
    public = any(str(r.get("GatewayId", "")).startswith("igw-") for r in routes)
    if public and not public_allowed:
        raise RemoteError(f"{subnet} is a public subnet (its default route goes to an internet gateway): by default "
                          f"the instance gets a private address only, so it needs a private subnet with a NAT "
                          f"gateway. Name one, or set remote.public_subnet to give the instance a public address "
                          f"(still closed to the internet: see Remote sessions, the subnet).")
    if not routes and not way_out_later:
        raise RemoteError(f"{subnet} has no way out to the internet (no default route): the agent needs its model, "
                          f"the packages and AWS. Give it a NAT gateway, or name another subnet.")
    return vpc, public


SG_TAG = "cactus:remote-sg"
ENDPOINT_SG_TAG = "cactus:remote-eice-sg"
ENDPOINT_TIMEOUT = 15 * 60


@dataclass
class Resources:
    """What an instance is launched with: the subnet, the security group, the VPC's endpoint."""

    subnet: str
    vpc: str
    security_group: str
    endpoint: str
    # A public subnet only: the instance gets a public address, and its firewall lets in SSH from this
    # range alone (the endpoint's subnet), whatever its security group comes to allow.
    ssh_from: Optional[str] = None
    # The rule added to a group of the user's endpoint for this session: [that group, the instances' group].
    endpoint_rule: Optional[list[str]] = None


def _tagged_group(ec2: Any, vpc: str, tag: str) -> Optional[str]:
    found = ec2.describe_security_groups(Filters=[{"Name": "vpc-id", "Values": [vpc]},
                                                 {"Name": "tag-key", "Values": [tag]}]).get("SecurityGroups", [])
    return found[0]["GroupId"] if found else None


# What EC2 takes in a security group's description.
GROUP_DESCRIPTION = re.compile(r"^[a-zA-Z0-9. _\-:/()#,@\[\]+=&;{}!$*]{0,255}$")


def _new_group(ec2: Any, vpc: str, name: str, description: str, tag: str) -> str:
    """A security group with no rule at all (its default way out removed)."""
    group = ec2.create_security_group(
        GroupName=name, VpcId=vpc, Description=description,
        TagSpecifications=[{"ResourceType": "security-group", "Tags": [
            {"Key": tag, "Value": "1"}, {"Key": REMOTE_TAG, "Value": "security-group"},
            {"Key": "Name", "Value": name}]}],
    )["GroupId"]
    ec2.revoke_security_group_egress(GroupId=group, IpPermissions=[
        {"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}])
    return group


def security_group_for(ec2: Any, vpc: str) -> str:
    """
    cactus's security group for the instances in the VPC, made the first
    time: out on HTTPS and HTTP (the package archive) only; in, SSH from the
    VPC's EC2 Instance Connect Endpoint only (`allow_endpoint`). Kept.
    """
    group = _tagged_group(ec2, vpc, SG_TAG)
    if group:
        return group
    group = _new_group(ec2, vpc, f"cactus-remote-{vpc}", "cactus remote host - in: SSH from the EC2 Instance Connect "
                       "Endpoint of the VPC only; out: HTTPS and HTTP (the Debian archive)", SG_TAG)
    ec2.authorize_security_group_egress(GroupId=group, IpPermissions=[
        {"IpProtocol": "tcp", "FromPort": port, "ToPort": port, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}
        for port in (443, 80)])
    return group


def _ssh_from(groups: list[str]) -> dict[str, Any]:
    return {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "UserIdGroupPairs": [{"GroupId": g} for g in groups]}


def allow_endpoint(ec2: Any, group: str, endpoint_groups: list[str], ours: bool) -> None:
    """
    The instances' way in: SSH from the endpoint's security groups, and
    nothing else. Added to cactus's own group; a group of the user's must
    have it already (and only it).
    """
    described = ec2.describe_security_groups(GroupIds=[group])["SecurityGroups"][0]
    rules = described.get("IpPermissions") or []
    allowed = {pair.get("GroupId") for rule in rules if rule.get("IpProtocol") == "tcp"
               and rule.get("FromPort") == 22 and rule.get("ToPort") == 22
               for pair in rule.get("UserIdGroupPairs") or []}
    other = [rule for rule in rules if not (rule.get("IpProtocol") == "tcp" and rule.get("FromPort") == 22
                                            and rule.get("ToPort") == 22 and not rule.get("IpRanges")
                                            and not rule.get("Ipv6Ranges") and not rule.get("PrefixListIds")
                                            and {p.get("GroupId") for p in rule.get("UserIdGroupPairs") or []}
                                            <= set(endpoint_groups))]
    if other:
        raise RemoteError(f"{group} lets in more than SSH from the VPC's EC2 Instance Connect Endpoint "
                          f"({', '.join(endpoint_groups)}): a remote instance takes nothing else in; "
                          f"leave remote.security_group empty to have cactus make one")
    missing = [g for g in endpoint_groups if g not in allowed]
    if missing and ours:
        ec2.authorize_security_group_ingress(GroupId=group, IpPermissions=[_ssh_from(missing)])
    elif missing:
        raise RemoteError(f"{group} needs one inbound rule: TCP 22 from {', '.join(missing)} (the VPC's EC2 "
                          f"Instance Connect Endpoint), and nothing else")


def _allow_out(ec2: Any, endpoint_group: str, instance_group: str) -> None:
    """The endpoint's group: out to the instances' group on SSH (once)."""
    from botocore.exceptions import ClientError

    try:
        ec2.authorize_security_group_egress(GroupId=endpoint_group, IpPermissions=[_ssh_from([instance_group])])
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "InvalidPermission.Duplicate":
            raise


def _lets_out_ssh(ec2: Any, groups: list[str], instance_group: str, subnet: str) -> bool:
    """
    Whether one of the endpoint's security groups already lets SSH out to the
    instances: to their group, or to a range that holds their whole subnet.
    """
    import ipaddress

    if not groups:
        return False
    cidr = ipaddress.ip_network(ec2.describe_subnets(SubnetIds=[subnet])["Subnets"][0]["CidrBlock"])
    for described in ec2.describe_security_groups(GroupIds=groups).get("SecurityGroups", []):
        for rule in described.get("IpPermissionsEgress") or []:
            protocol = str(rule.get("IpProtocol"))
            if not (protocol == "-1" or (protocol == "tcp" and rule.get("FromPort", 0) <= 22 <= rule.get("ToPort", 0))):
                continue
            if any(pair.get("GroupId") == instance_group for pair in rule.get("UserIdGroupPairs") or []):
                return True
            for found in rule.get("IpRanges") or []:
                try:
                    if cidr.subnet_of(ipaddress.ip_network(found.get("CidrIp", ""))):
                        return True
                except ValueError:
                    continue
    return False


def instance_connect_endpoint(ec2: Any, vpc: str, subnet: str, instance_group: str, say: Callable[[str], None],
                              sleep: Callable[[float], None] = time.sleep) -> tuple[str, list[str], str, Optional[str]]:
    """
    The VPC's EC2 Instance Connect Endpoint (one per VPC, no charge): the one
    it has, else one made in the session's subnet, kept for later sessions,
    whose security group lets out only SSH to the instances' group. An
    endpoint of the user's whose groups do not let SSH out to the instances
    gets that one rule, for this session only: the group it was added to is
    returned last (else None), and `remove_endpoint_rule` takes it away when
    no session needs it any more. Returns its id, its security groups, its
    subnet and that group.
    """
    endpoints = [e for e in ec2.describe_instance_connect_endpoints(
        Filters=[{"Name": "vpc-id", "Values": [vpc]}]).get("InstanceConnectEndpoints", [])
        if e.get("State") in ("create-in-progress", "create-complete")]
    ours = _tagged_group(ec2, vpc, ENDPOINT_SG_TAG)
    added: Optional[str] = None
    if endpoints:
        endpoint = endpoints[0]
        groups = list(endpoint.get("SecurityGroupIds") or [])
        say(f"  Using the EC2 Instance Connect Endpoint of {vpc} ({endpoint['InstanceConnectEndpointId']}).")
        if ours in groups:
            _allow_out(ec2, ours, instance_group)  # the instances' group may be another of the user's
        elif groups and not _lets_out_ssh(ec2, groups, instance_group, subnet):
            added = groups[0]
            say(f"  Its security group {added} does not let SSH out to the instances: a rule is added for this "
                f"session, and removed when its instance is terminated.")
            _allow_out(ec2, added, instance_group)
    else:
        group = ours or _new_group(
            ec2, vpc, f"cactus-remote-eice-{vpc}", "cactus remote host - EC2 Instance Connect Endpoint - out: SSH to "
            "the cactus instances only", ENDPOINT_SG_TAG)
        _allow_out(ec2, group, instance_group)
        say(f"  Making the EC2 Instance Connect Endpoint of {vpc}: a few minutes, this once. It costs nothing, so it "
            f"is kept for the next sessions (Clean up in Settings › Remote removes it)...")
        endpoint = ec2.create_instance_connect_endpoint(
            SubnetId=subnet, SecurityGroupIds=[group], PreserveClientIp=False,
            TagSpecifications=[{"ResourceType": "instance-connect-endpoint", "Tags": [
                {"Key": REMOTE_TAG, "Value": "endpoint"}, {"Key": "Name", "Value": "cactus-remote"}]}],
        )["InstanceConnectEndpoint"]
    endpoint_id = endpoint["InstanceConnectEndpointId"]

    def ready() -> bool:
        nonlocal endpoint
        endpoint = ec2.describe_instance_connect_endpoints(
            InstanceConnectEndpointIds=[endpoint_id])["InstanceConnectEndpoints"][0]
        if endpoint.get("State") == "create-failed":
            raise RemoteError(f"{endpoint_id} could not be made: {endpoint.get('StateMessage', '')}")
        return endpoint.get("State") == "create-complete"

    try:
        wait_for(ready, ENDPOINT_TIMEOUT, f"the EC2 Instance Connect Endpoint {endpoint_id}", sleep, every=15)
    except BaseException:
        if added:  # nobody knows of it yet: it would stay in the user's group for good
            _take_back_rule(ec2, [added, instance_group], say)
        raise
    return endpoint_id, list(endpoint.get("SecurityGroupIds") or []), str(endpoint.get("SubnetId") or subnet), added


def remove_endpoint_rule(ec2: Any, rule: Optional[list[str]]) -> None:
    """The SSH rule `instance_connect_endpoint` added to a group of the user's endpoint, [its group, the instances']."""
    from botocore.exceptions import ClientError

    if not rule or len(rule) != 2:
        return
    try:
        ec2.revoke_security_group_egress(GroupId=rule[0], IpPermissions=[_ssh_from([rule[1]])])
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") not in ("InvalidPermission.NotFound", "InvalidGroup.NotFound"):
            raise


def _take_back_rule(ec2: Any, rule: list[str], say: Callable[[str], None]) -> None:
    """The rule a start added, removed as that start fails: the failure is what is said, not this."""
    try:
        remove_endpoint_rule(ec2, rule)
    except Exception as e:  # botocore's errors: the start's own error goes on
        say(f"  The SSH rule added to {rule[0]} (out to {rule[1]}) could not be removed ({type(e).__name__}): "
            f"remove it in the EC2 console.")


def resources(session: Any, config: Config, say: Callable[[str], None] = print,
              network: Optional[dict[str, Any]] = None) -> Resources:
    """
    The subnet (the config's: it must have a way out to the internet; a
    public one only when the config allows it), the
    security group (the config's, else made now) and the VPC's EC2 Instance
    Connect Endpoint (made now when it has none). The instance gets no role.
    With no remote.subnet, `network` is the one Set up made (remotesetup.py).
    """
    remote = config.remote
    ec2 = session.client("ec2")
    subnet = remote.subnet or (network or {}).get("subnet")
    if not subnet:
        raise RemoteError("set remote.subnet (a subnet with a way out to the internet), or make a network of "
                          "cactus's: Set up in Settings › Remote, or cactus setup remote --prepare")
    vpc, public = check_subnet(ec2, subnet, remote.public_subnet or bool(network),
                               way_out_later=bool(network) and network.get("kind") == "private")
    group = remote.security_group or security_group_for(ec2, vpc)
    endpoint, endpoint_groups, endpoint_subnet, added = instance_connect_endpoint(ec2, vpc, subnet, group, say)
    ssh_from = None
    try:
        allow_endpoint(ec2, group, endpoint_groups, ours=not remote.security_group)
        if public:
            # The endpoint reaches the instance from its own private address (PreserveClientIp off): its subnet's
            # range.
            ssh_from = ec2.describe_subnets(SubnetIds=[endpoint_subnet])["Subnets"][0]["CidrBlock"]
            say(f"  {subnet} is public: the instance gets a public address, closed to the internet by its security "
                f"group and by its own firewall (SSH from {ssh_from} only).")
    except BaseException:
        if added:  # not in any state yet: the start that added it takes it away
            _take_back_rule(ec2, [added, group], say)
        raise
    return Resources(subnet=subnet, vpc=vpc, security_group=group, endpoint=endpoint,
                     ssh_from=ssh_from, endpoint_rule=[added, group] if added else None)


def bootstrap_script(max_minutes: int, voice: bool = False, public_key: str = "", ssh_from: Optional[str] = None,
                     for_image: bool = False) -> str:
    """
    The instance's user data: first its only way in (this session's key, no
    Systems Manager agent, no EC2 Instance Connect key lookup), then the
    packages, the memory-only directory, the hard time limit (and the voice
    model). It holds a public key only: user data is readable by whoever
    may describe the instance. `ssh_from` (a public subnet only): the range
    the instance's firewall takes SSH from, at every boot, so that a security
    group someone opens later still does not let the internet reach sshd.
    On cactus's image (remotesetup.py) the installs are done already and
    skipped; `for_image`: the builder of that image, whose later boots (the
    sessions' instances) must still run their own user data.
    """
    from .remotesetup import IMAGE_MARKER

    from .sshremote import DEVCONTAINER_CLI
    from .transcribe import bootstrap_lines

    voice_lines = "\n".join(["# Voice messages, transcribed here (transcribe.py).", *bootstrap_lines()]) + "\n" \
        if voice else ""
    if ssh_from and not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}/\d{1,2}", ssh_from):
        raise RemoteError(f"not an IPv4 range: {ssh_from!r}")
    # A public address: SSH from the endpoint's subnet only, whatever the security group comes to allow.
    cloud_init_off = "" if for_image else _NO_MORE_CLOUD_INIT
    firewall = (f"iptables -C INPUT -p tcp --dport 22 ! -s {ssh_from} -j DROP 2>/dev/null "
                f"|| iptables -I INPUT -p tcp --dport 22 ! -s {ssh_from} -j DROP\n") if ssh_from else ""

    return f"""#!/bin/bash
# cactus remote host (remote.py): what the session needs, once, at the first boot.
set -eu
# A failure is said at once to the computer, which waits for {READY_FILE}.
trap 'mkdir -p /var/lib/cactus; touch {FAILED_FILE}' ERR
# The session's time limit, first, whatever fails after it or the session itself does; kept at every
# boot (a spot instance AWS starts again, a fetch), with ten minutes at least.
echo $(( $(date +%s) + {max_minutes} * 60 )) > /etc/cactus-deadline
shutdown -h +{max_minutes} "cactus: the remote session's time limit"
# First, the only way in: SSH with this session's key. Debian's image has no Systems Manager agent and no
# EC2 Instance Connect key lookup; whatever another image (or the account) put there goes, so nobody else
# in the account can run a command or push a key here. The computer checks it before it sends anything.
systemctl disable --now snap.amazon-ssm-agent.amazon-ssm-agent.service amazon-ssm-agent.service 2>/dev/null || true
# snapd (where there is one) seeds itself at the first boot, and apt may be busy then: waited for, not skipped.
if command -v snap >/dev/null; then
  snap wait system seed.loaded
  if snap list amazon-ssm-agent >/dev/null 2>&1; then snap remove --purge amazon-ssm-agent; fi
fi
for package in amazon-ssm-agent ec2-instance-connect; do
  if dpkg -s "$package" >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=900 purge -y -q "$package"
  fi
done
install -d -o {OS_USER} -g {OS_USER} -m 0700 /home/{OS_USER}/.ssh
echo {shlex.quote(public_key)} > /home/{OS_USER}/.ssh/authorized_keys
chown {OS_USER}:{OS_USER} /home/{OS_USER}/.ssh/authorized_keys && chmod 0600 /home/{OS_USER}/.ssh/authorized_keys
cat > /etc/ssh/sshd_config.d/00-cactus.conf <<'SSHD'
AuthorizedKeysCommand none
AuthorizedKeysFile .ssh/authorized_keys
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers {OS_USER}
AllowAgentForwarding no
AllowTcpForwarding no
X11Forwarding no
PermitTunnel no
SSHD
systemctl daemon-reload
systemctl restart ssh.service 2>/dev/null || systemctl restart ssh.socket 2>/dev/null || true
# Not one step further while another way in remains (the computer checks again before it sends anything).
if systemctl cat ssh.service | grep -qi authorizedkeyscommand || pgrep -x amazon-ssm-agen >/dev/null \
    || {{ command -v snap >/dev/null && snap list amazon-ssm-agent >/dev/null 2>&1; }}; then
  echo "cactus: another way in is still there" >&2; false
fi
# The memory-only directory for the session's secrets, made again at every boot.
install -d -o {OS_USER} -g {OS_USER} -m 0700 {SECRETS_ROOT}
echo "d {SECRETS_ROOT} 0700 {OS_USER} {OS_USER} -" > /etc/tmpfiles.d/cactus.conf
export DEBIAN_FRONTEND=noninteractive
# cactus's image (Set up) has them: its instances skip the installs.
if [ ! -f {IMAGE_MARKER} ]; then
apt-get update -q
apt-get install -y -q docker.io git python3-venv nodejs npm
npm install -g --no-fund --no-audit {DEVCONTAINER_CLI}
python3 -m venv /opt/cactus/venv
/opt/cactus/venv/bin/pip install -q 'boto3>=1.28.0' 'pyyaml>=6.0' 'cryptography>=42'
fi
usermod -aG docker {OS_USER}
systemctl enable --now docker
install -d -o {OS_USER} -g {OS_USER} -m 0700 {PACKAGE_DIR} {REMOTE_ROOT}
# At every boot: the containers never reach the instance's metadata service, and the time limit holds.
cat > /usr/local/sbin/cactus-boot <<'BOOT'
#!/bin/bash
iptables -C DOCKER-USER -d 169.254.169.254 -j DROP 2>/dev/null || iptables -I DOCKER-USER -d 169.254.169.254 -j DROP
{firewall}left=$(( ($(cat /etc/cactus-deadline) - $(date +%s)) / 60 ))
if [ "$left" -lt 10 ]; then left=10; fi
shutdown -h +"$left" "cactus: the remote session's time limit"
BOOT
chmod 0755 /usr/local/sbin/cactus-boot
cat > /etc/systemd/system/cactus-boot.service <<'UNIT'
[Unit]
Description=cactus remote host: the containers' metadata block and the time limit
After=docker.service
Requires=docker.service
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/cactus-boot
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable cactus-boot.service
/usr/local/sbin/cactus-boot
{voice_lines}{cloud_init_off}mkdir -p /var/lib/cactus
touch {READY_FILE}
"""


_NO_MORE_CLOUD_INIT = """# Later boots run no cloud-init: user data someone put on the stopped instance never runs
# (the computer also checks it is the one it launched with before it starts the instance again).
touch /etc/cloud/cloud-init.disabled
"""


def instance_architecture(ec2: Any, instance_type: str) -> str:
    info = ec2.describe_instance_types(InstanceTypes=[instance_type])["InstanceTypes"][0]
    architectures = info["ProcessorInfo"]["SupportedArchitectures"]
    if "x86_64" in architectures:
        return "amd64"
    if "arm64" in architectures:
        return "arm64"
    raise RemoteError(f"{instance_type}: neither x86_64 nor arm64")


def user_data_of(config: Config, public_key: str, ssh_from: Optional[str] = None) -> str:
    return bootstrap_script(config.remote.max_hours * 60, voice=config.channel.enabled and config.channel.voice,
                            public_key=public_key, ssh_from=ssh_from)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_user_data(ec2: Any, state: "RemoteState") -> None:
    """
    The instance's user data is still the one it was launched with: anyone
    allowed EC2 in the account can stop the instance and change it, and the
    owner's own start would then run it (cloud-init, disabled after the
    first boot, is the other guard).
    """
    if not state.user_data or not state.instance_id:
        return
    value = ec2.describe_instance_attribute(InstanceId=state.instance_id, Attribute="userData").get(
        "UserData", {}).get("Value", "")
    try:
        found = hashlib.sha256(base64.b64decode(value)).hexdigest()
    except ValueError:
        found = ""
    if found != state.user_data:
        raise RemoteError(f"the user data of {state.instance_id} was changed since it was launched: it is not "
                          f"started, and nothing is read from it. Terminate it: cactus stop --discard {state.id}")


def launch_instance(session: Any, config: Config, found: Resources, remote_id: str, ws_hash: str,
                    public_key: str, disk_key: Optional[str] = None, public_address: bool = False,
                    image: Optional[str] = None) -> str:
    """
    RunInstances: Debian 13, a private address only (a public one in a
    public subnet the user allows), IMDSv2 out of the
    containers' reach, the volume encrypted (with `disk_key`, the user's own,
    when there is one), this session's public key in the user data, no
    instance role. Spot by default, as a persistent
    request whose interruption stops the instance instead of terminating it:
    its disk and the work on it stay, and only EC2 starts it again, once it
    has the capacity (a fetch cannot until then; one the session or a fetch
    stopped from inside, it can).
    `public_address` is for tests only, never set by a user's start.
    `image`: cactus's own (Set up), else Debian's latest.
    """
    remote = config.remote
    ec2 = session.client("ec2")
    if image is None:
        arch = instance_architecture(ec2, remote.instance_type)
        image = debian_image(session, DEFAULT_BASE, arch)
    root_device = ec2.describe_images(ImageIds=[image])["Images"][0].get("RootDeviceName", "/dev/sda1")
    tags = [{"Key": "Name", "Value": f"cactus-{remote_id}"}, {"Key": REMOTE_TAG, "Value": remote_id},
            {"Key": "cactus:workspace", "Value": ws_hash}]
    spot = {"InstanceMarketOptions": {"MarketType": "spot", "SpotOptions": {
        "SpotInstanceType": "persistent", "InstanceInterruptionBehavior": "stop"}}} if remote.spot else {}
    response = ec2.run_instances(
        ImageId=image, InstanceType=remote.instance_type, MinCount=1, MaxCount=1,
        UserData=user_data_of(config, public_key, found.ssh_from),
        MetadataOptions={"HttpTokens": "required", "HttpPutResponseHopLimit": 1, "HttpEndpoint": "enabled"},
        BlockDeviceMappings=[{"DeviceName": root_device, "Ebs": {
            "VolumeSize": remote.volume_gb, "VolumeType": "gp3", "Encrypted": True, "DeleteOnTermination": True,
            **({"KmsKeyId": disk_key} if disk_key else {})}}],
        InstanceInitiatedShutdownBehavior="stop",
        # The way out is the subnet's NAT (or, in a public subnet, its own public address), the way in SSH from
        # the VPC's EC2 Instance Connect Endpoint. No IPv6 address: nothing the firewall would have to cover.
        NetworkInterfaces=[{"DeviceIndex": 0, "SubnetId": found.subnet, "Groups": [found.security_group],
                            "AssociatePublicIpAddress": public_address or bool(found.ssh_from),
                            "Ipv6AddressCount": 0}],
        TagSpecifications=[{"ResourceType": kind, "Tags": tags} for kind in ("instance", "volume", "network-interface")],
        **spot,
    )
    return response["Instances"][0]["InstanceId"]


DEFAULT_BASE = "debian-13"


def debian_image(session: Any, base: str, arch: str) -> str:
    """Debian's latest image of a release, from Debian's public parameter (never looked up by name)."""
    return session.client("ssm").get_parameter(Name=AMI_PARAMETERS[base].format(arch=arch))["Parameter"]["Value"]


def base_image(session: Any, record: dict[str, Any], arch: str, template: Any,
               say: Callable[[str], None]) -> Optional[str]:
    """
    What the instance starts from: the image Set up built (for the template,
    when it names one it was built for), else the template's `base`: an image
    of the instances' account's own, checked to be its own (an image someone
    shares or makes public is never used, whatever its id), or a Debian
    release. None: Debian 13, the default.
    """
    from .remotesetup import usable_image

    ec2 = session.client("ec2")
    built = usable_image(ec2, record, arch, say, template=template.name if template else None)
    if built or template is None:
        return built
    if template.base == DEFAULT_BASE:  # Set up's general image, when it built none for this template
        return usable_image(ec2, record, arch, say)
    if template.base in AMI_PARAMETERS:
        return debian_image(session, template.base, arch)
    found = ec2.describe_images(ImageIds=[template.base], Owners=["self"]).get("Images", [])
    if not found or found[0].get("State") != "available":
        raise RemoteError(f"remote.templates.{template.name}.base: {template.base} is not an available image of this "
                          f"account's own (an image shared with it, or public, is not used)")
    if found[0].get("Architecture", "").replace("x86_64", "amd64") != arch:
        raise RemoteError(f"{template.base} is for {found[0].get('Architecture')}, the instance type for {arch}")
    say(f"  Image: {template.base}, this account's own ({found[0].get('Name', '')[:60]}); the first boot removes any "
        f"other way in and the computer checks it, as on Debian's")
    return template.base


def spot_request_of(ec2: Any, instance_id: str) -> Optional[str]:
    from botocore.exceptions import ClientError

    try:
        reservations = ec2.describe_instances(InstanceIds=[instance_id]).get("Reservations", [])
    except ClientError:
        return None
    return next((i.get("SpotInstanceRequestId") for r in reservations for i in r.get("Instances", [])
                 if i.get("SpotInstanceRequestId")), None)


def cancel_spot_request(ec2: Any, state: "RemoteState") -> None:
    """
    A persistent spot request starts a new instance when its own is
    terminated: cancelled on every way out, whatever the instance's state.
    Only a request already gone is let be: any other failure stops the
    termination that would follow, rather than leave a request that brings
    an instance back.
    """
    from botocore.exceptions import ClientError

    request = state.spot_request or (spot_request_of(ec2, state.instance_id) if state.instance_id else None)
    if request:
        try:
            ec2.cancel_spot_instance_requests(SpotInstanceRequestIds=[request])
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "InvalidSpotInstanceRequestID.NotFound":
                raise


def describe_instance(ec2: Any, instance_id: str) -> Optional[dict[str, Any]]:
    """The instance as EC2 describes it, or None once it is gone (terminated long enough to be forgotten)."""
    from botocore.exceptions import ClientError

    try:
        reservations = ec2.describe_instances(InstanceIds=[instance_id]).get("Reservations", [])
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "InvalidInstanceID.NotFound":
            return None
        raise
    return reservations[0]["Instances"][0] if reservations else None


def instance_state(ec2: Any, instance_id: str) -> str:
    """Its state's name; "terminated" when EC2 no longer knows it."""
    found = describe_instance(ec2, instance_id)
    return found["State"]["Name"] if found else "terminated"


def starting_state(ec2: Any, instance_id: str) -> str:
    """
    `instance_state` while it starts: just after RunInstances, EC2 may not
    know the new instance yet (its API is eventually consistent), which is
    not a termination.
    """
    found = describe_instance(ec2, instance_id)
    return found["State"]["Name"] if found else "pending"


def wait_for(check: Callable[[], bool], timeout: float, what: str, sleep: Callable[[float], None] = time.sleep,
             every: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        sleep(every)
    raise RemoteError(f"{what}: still not done after {int(timeout // 60)} minutes")


# --- SSH through the VPC's EC2 Instance Connect Endpoint -----------------------------------

ENDPOINT_ID_PATTERN = re.compile(r"^eice-[0-9a-f]{8,17}$")
MIN_AWS_CLI = (2, 12)  # `aws ec2-instance-connect open-tunnel`


def check_tools(run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> None:
    missing = [tool for tool in ("ssh", "ssh-keygen", "git", "aws") if not shutil.which(tool)]
    if missing:
        raise RemoteError(f"remote sessions need {', '.join(missing)} on this computer")
    version = run(["aws", "--version"], capture_output=True, text=True, check=False)
    found = re.search(r"aws-cli/(\d+)\.(\d+)", (version.stdout or "") + (version.stderr or ""))
    if not found or tuple(int(n) for n in found.groups()) < MIN_AWS_CLI:
        raise RemoteError("remote sessions need the AWS CLI v2, 2.12 or later (its ec2-instance-connect open-tunnel)")


def session_key(directory: Path, run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> str:
    """This session's SSH key, made on this computer before the instance exists; returns its public half."""
    folder = directory / "ssh"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = folder / "key"
    if not key.exists():
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "cactus-remote", "-f", str(key)],
            check=True, capture_output=True)
    return key.with_suffix(".pub").read_text(encoding="utf-8").strip()


class Connection:
    """
    ssh and git to the instance: a tunnel through the VPC's EC2 Instance
    Connect Endpoint (authorized by IAM, as the profile), then this
    session's key, which only this computer has.
    """

    def __init__(self, directory: Path, instance_id: str, profile: str, region: str, session: Any,
                 endpoint: str, run: Callable[..., subprocess.CompletedProcess] = subprocess.run):
        if not INSTANCE_ID_PATTERN.match(instance_id) or not PROFILE_PATTERN.match(profile) \
                or not REGION_PATTERN.match(region) or not ENDPOINT_ID_PATTERN.match(endpoint):
            raise RemoteError("invalid instance id, profile, region or endpoint")
        self.dir = directory / "ssh"
        self.instance_id, self.profile, self.region, self.endpoint = instance_id, profile, region, endpoint
        self._session = session
        self._run = run
        self.key = self.dir / "key"
        self._seen_running = 0.0

    def prepare(self) -> None:
        if not self.key.exists():
            raise RemoteError(f"this session's SSH key is missing ({self.key}): the instance cannot be reached")
        proxy = (f"aws ec2-instance-connect open-tunnel --instance-id %h --instance-connect-endpoint-id "
                 f"{self.endpoint} --remote-port %p --profile {self.profile} --region {self.region}")
        atomic_write(self.config_file, "\n".join([
            f"Host {self.instance_id}",
            f"  User {OS_USER}",
            f"  IdentityFile {self.key}",
            "  IdentitiesOnly yes",
            "  IdentityAgent none",
            f"  ProxyCommand {proxy}",
            f"  UserKnownHostsFile {self.dir / 'known_hosts'}",
            "  StrictHostKeyChecking accept-new",
            "  ForwardAgent no",
            "  ForwardX11 no",
            "  ClearAllForwardings yes",
            "  PermitLocalCommand no",
            "  ServerAliveInterval 30",
            "  ConnectTimeout 60",
            "",
        ]), 0o600)

    @property
    def config_file(self) -> Path:
        return self.dir / "config"

    def _check_running(self) -> None:
        """A stopped instance cannot be reached: said at once, rather than after ssh's timeout."""
        if time.monotonic() - self._seen_running < 60:
            return
        try:
            current = instance_state(self._session.client("ec2"), self.instance_id)
        except Exception as e:  # botocore's errors: the instance, or the account, cannot be read
            raise InstanceUnreachable(f"{self.instance_id} cannot be reached ({type(e).__name__})") from e
        if current != "running":
            raise InstanceUnreachable(f"{self.instance_id} cannot be reached: it is {current}")
        self._seen_running = time.monotonic()

    def forget_running(self) -> None:
        """The next command asks EC2 again whether the instance runs (it may be going down)."""
        self._seen_running = 0.0

    def ssh(self, command: str, stdin: Optional[bytes] = None, timeout: float = 600,
            check: bool = True) -> subprocess.CompletedProcess:
        self._check_running()
        result = self._run(["ssh", "-F", str(self.config_file), self.instance_id, command], input=stdin,
                           capture_output=True, timeout=timeout)
        if check and result.returncode != 0:
            detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()[-600:]
            raise RemoteError(f"on the instance: {command.split()[0]} failed: {detail}")
        return result

    def git_env(self) -> dict[str, str]:
        self._check_running()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env["GIT_SSH_COMMAND"] = f"ssh -F {shlex.quote(str(self.config_file))}"
        return env

    def url(self, path: str) -> str:
        return f"{self.instance_id}:{path}"


def tar_directory(directory: Path, skip: Callable[[Path], bool] = lambda p: False) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for path in sorted(directory.rglob("*")):
            if skip(path) or path.is_symlink():
                continue
            info = tar.gettarinfo(str(path), arcname=str(path.relative_to(directory)))
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mode = 0o700 if path.is_dir() else 0o600
            if path.is_file():
                with open(path, "rb") as f:
                    tar.addfile(info, f)
            elif path.is_dir():
                tar.addfile(info)
    return buffer.getvalue()


def package_tarball() -> bytes:
    """This cactus, as installed here: the instance runs the same code."""
    package = Path(__file__).resolve().parent
    return tar_directory(package, skip=lambda p: "__pycache__" in p.parts or p.suffix == ".pyc"
                         or "node_modules" in p.parts)


def upload(connection: Connection, data: bytes, target: str) -> None:
    """A gzip tar into `target` on the instance, private to its user."""
    quoted = shlex.quote(target)
    connection.ssh(f"umask 077 && mkdir -p {quoted} && tar --no-same-owner -xzf - -C {quoted}", stdin=data)


def extract_records(data: bytes, destination: Path, top: str) -> int:
    """
    The session's records from the instance, into the computer's session
    directory: regular files and directories under `top` only, no links, no
    absolute or parent paths, a size cap. Unpacked into a new directory, then
    put in place, so nothing already there (a link a container left in an old
    session) is written through. Returns the number of files.
    """
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    fresh = Path(tempfile.mkdtemp(prefix=".cactus-records-", dir=str(destination)))
    try:
        count, total = 0, 0
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            for member in tar:
                name = member.name
                parts = Path(name).parts
                if name.startswith("/") or ".." in parts or not parts or parts[0] != top:
                    continue
                target = fresh.joinpath(*parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True, mode=0o700)
                    continue
                if not member.isfile():
                    continue
                total += member.size
                if total > MAX_RECORD_BYTES:
                    raise RemoteError("the session's records are larger than expected; not brought back")
                source = tar.extractfile(member)
                if source is None:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                _write_bytes(target, source.read())
                count += 1
        unpacked, final = fresh / top, destination / top
        if unpacked.is_dir():
            if final.is_symlink() or final.is_file():
                final.unlink()
            elif final.exists():
                shutil.rmtree(final)  # an earlier copy of the same session's records (rmtree follows no link)
            os.rename(unpacked, final)
        return count
    finally:
        shutil.rmtree(fresh, ignore_errors=True)


def report_when_back(layout: Layout, session_id: str) -> Optional[str]:
    """
    The automatic report of a remote session (analysis.auto_minutes), which
    the instance never runs (remote_config turns it off there): once
    its records are here, the scan is scheduled as at a local session's end,
    waiting only what is left of those minutes since the session ended. What
    to tell the user, or None when it is off (or a report exists already).
    """
    from .report import scan_config
    from .session import load_metadata, schedule_report

    session_dir = layout.sessions / session_id
    if (session_dir / "report.md").exists():
        return None
    try:
        meta = load_metadata(session_dir)
        if meta is None:
            return None
        chosen = (meta.start_options or {}).get("report_after")  # --scan after=, the start form's choice
        minutes = int(chosen) if isinstance(chosen, (int, float)) else scan_config(meta).analysis.auto_minutes
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if not minutes or minutes <= 0:
        return None
    try:
        ended = datetime.fromisoformat(str(meta.end_time))
        waited = (datetime.now(timezone.utc) - ended.astimezone(timezone.utc)).total_seconds() / 60
    except (TypeError, ValueError):
        waited = 0
    return schedule_report(session_dir, session_id, max(0, int(minutes - waited + 0.999)))


MAX_META_BYTES = 4 * 1024 * 1024


def localise_record(meta_path: Path, workspace: str) -> None:
    """
    A brought-back record names the folder as the instance had it
    (/home/admin/cactus-remote/<id>/work/<name>): it is this computer's folder
    that the work came back to, and where the user looks for the session's
    report, so the record says that one. Anything unreadable is left as it is.
    """
    try:
        if meta_path.is_symlink() or not meta_path.is_file() or meta_path.stat().st_size > MAX_META_BYTES:
            return
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(data, dict) and workspace and data.get("workspace_path") != workspace:
        data["workspace_path"] = workspace
        atomic_write(meta_path, json.dumps(data, indent=2) + "\n", 0o600)


def _write_bytes(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".cactus-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# --- what the instance gets ----------------------------------------------------------------


def instance_deny_statements() -> list[dict[str, Any]]:
    """
    For the profiles of a session that works in the account that runs the
    remote instances (on the instance, and in a local session too): the agent
    may not act on a remote session's host or what serves it. Nothing there
    lets it in (no Systems Manager agent, SSH with the computer's key only,
    the disk on the user's key), but its session could otherwise stop or
    terminate an instance, open its security group, delete the endpoint the
    computer comes back through, push an SSH key to an instance (EC2 Instance
    Connect, its serial console too), schedule the deletion of the user's disk
    key, or change the companion's page (the CloudFront distribution, its
    bucket, its stack), which the user's mobile device trusts with the
    pairing. So every EC2, EC2 Instance Connect, KMS and CloudFront action on
    whatever carries the `cactus:remote` tag is denied, the tags of cactus
    (cactus:remote*) cannot be added or removed, and the companion's bucket
    and stack are out of reach (the bucket's name is CloudFormation's: the
    stack's name, then the resource's; `*` takes in its objects too). They go
    in the guard layer (policies.guard_layers), with the other denies.
    """
    from .deploy import COMPANION_STACK

    return [
        {"Sid": REMOTE_HOST_SID, "Effect": "Deny",
         "Action": ["ec2:*", "ec2-instance-connect:*", "kms:*", "cloudfront:*"], "Resource": "*",
         "Condition": {"Null": {f"aws:ResourceTag/{REMOTE_TAG}": "false"}}},
        # No Sids on the others: the session's denies share three layers, and the first names these.
        {"Effect": "Deny", "Action": ["ec2:CreateTags", "ec2:DeleteTags"], "Resource": "*",
         "Condition": {"ForAnyValue:StringLike": {"aws:TagKeys": f"{REMOTE_TAG}*"}}},
        {"Effect": "Deny", "Action": ["s3:*", "cloudformation:*"],
         "Resource": [f"arn:*:s3:::{COMPANION_STACK}-*", f"arn:*:cloudformation:*:*:stack/{COMPANION_STACK}/*"]},
    ]


def local_deny(layout: Layout, config: Config) -> dict[str, list[dict[str, Any]]]:
    """
    `instance_deny_statements` for a local session, by account: the accounts
    this computer knows run remote instances or host the companion's page
    (the remote sessions' states, Set up's record, the companion's address,
    the disk keys it made), with no AWS call. A local session there gets the same denies as one on
    an instance: the agent there could otherwise reach a remote session's
    host, or the page the mobile device trusts.
    """
    from .remotesetup import hosted_page, record_file

    accounts = [state.instance_account for state in list_states(layout) if state.instance_account]
    try:
        records = json.loads(record_file(layout).read_text(encoding="utf-8")) \
            if not record_file(layout).is_symlink() else {}
    except (OSError, ValueError):
        records = {}
    for record in (records.values() if isinstance(records, dict) else []):
        if isinstance(record, dict):
            accounts.append(str(record.get("account", "")))
    accounts.append(str((hosted_page(layout) or {}).get("account", "")))
    # The disk keys this computer made ("<account>/<region>/<alias>"): every account it ever started an
    # instance in, states from before they recorded their account included.
    from .diskkey import _remembered
    accounts += [where.split("/", 1)[0] for where in _remembered(layout.remote / "disk-keys.json")]
    return {account: instance_deny_statements() for account in dict.fromkeys(accounts)
            if re.fullmatch(r"\d{12}", str(account))}


def export_credentials(profile: str, hours: int, session_factory: Optional[Callable[..., Any]] = None) -> dict[str, Any]:
    """
    Temporary credentials of a profile, as credential_process prints them.
    A profile with long-term keys (an IAM user) is never sent as such: a
    session token of those keys goes instead, for the session's hours.
    """
    if session_factory is None:
        from .ssologin import profile_session
        session = profile_session(profile)
    else:
        session = session_factory(profile_name=profile)
    credentials = session.get_credentials()
    if credentials is None:
        raise RemoteError(f"profile {profile!r} has no credentials (aws sso login?)")
    frozen = credentials.get_frozen_credentials()
    if not frozen.token:
        token = session.client("sts").get_session_token(DurationSeconds=min(max(hours * 3600 + 1800, 900), 129600))
        issued = token["Credentials"]
        return {"Version": 1, "AccessKeyId": issued["AccessKeyId"], "SecretAccessKey": issued["SecretAccessKey"],
                "SessionToken": issued["SessionToken"], "Expiration": issued["Expiration"].isoformat()}
    expiry = getattr(credentials, "_expiry_time", None)
    if not isinstance(expiry, datetime):
        expiry = datetime.now(timezone.utc) + timedelta(hours=1)  # unknown: the shortest temporary credentials
    return {"Version": 1, "AccessKeyId": frozen.access_key, "SecretAccessKey": frozen.secret_key,
            "SessionToken": frozen.token, "Expiration": expiry.isoformat()}


def profile_identities(profiles: list[str],
                       session_factory: Optional[Callable[..., Any]] = None) -> dict[str, tuple[str, str]]:
    """
    (account, caller ARN) of each session profile, one GetCallerIdentity each:
    which share the instance's account.
    """
    if session_factory is None:
        from .ssologin import profile_session

        def session_factory(profile_name: str) -> Any:
            return profile_session(profile_name)
    found = {}
    for profile in profiles:
        identity = session_factory(profile_name=profile).client("sts").get_caller_identity()
        found[profile] = (identity["Account"], identity["Arn"])
    return found


@dataclass
class Bundle:
    """What one remote session sends: public files (home directory) and secret ones (memory only)."""

    public: Path
    secret: Path
    data: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    source_expiry: Optional[datetime] = None


def read_only_root(remote_id: str) -> str:
    """Where the instance keeps the copies of read_only_folders: beside the folder, never brought back."""
    return f"{REMOTE_ROOT}/{remote_id}/read-only"


# The name of a read-only folder's copy on the instance (devcontainer.read_only_mounts makes it): one path part.
READ_ONLY_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,254}$")


def remote_config(config: Config, profiles: list[str], bundle: Bundle, remote_id: str,
                  read_only: Sequence[str] = (), prefix: str = "") -> Config:
    """
    The session's config as the instance uses it: the profiles already
    expanded, the computer's file paths replaced by the copies sent, and what
    belongs to the computer (the editor, the automatic scan, the Athena
    reporting, the clone mode, the analysis on Bedrock) left out.
    `read_only`: the names of the read-only folders' copies sent (none of this
    computer's paths go). `prefix`: put before the names of the files sent,
    so a running session's change (remotelive.py) never overwrites the start's.
    """
    from copy import deepcopy

    from .gitaccess import host_identity

    remote = deepcopy(config)
    remote.profiles = list(profiles)
    remote.egress.exfiltration_guard = config.exfiltration_guard  # resolved here, as this computer showed it
    remote.agent_cli = True  # the agent runs from its CLI
    remote.ide = "vscode"
    # No editor on the instance: its host starts the container itself
    # (remotehost.py) and needs no SSH entry nor an editor's server.
    remote.attach = ATTACH_DEV_CONTAINER
    remote.extensions = []
    remote.channel.notify = False  # the instance talks to the channel itself
    remote.git.clone = False
    remote.git.host_config = []
    if remote.git.identity == GIT_IDENTITY_HOST:
        name, email = host_identity()
        remote.git.identity, remote.git.name, remote.git.email = GIT_IDENTITY_SET, name, email
    remote.analysis.auto_minutes = 0  # the scan runs here, once the records are back
    if remote.analysis.bedrock and remote.analysis.monitor_minutes:
        bundle.notes.append("live monitoring on Bedrock needs analysis.profile on the instance: off remotely")
        remote.analysis.monitor_minutes = 0
    remote.budget.pricing_profile = None
    # The container's canaries go along (the instance plants and watches them); this computer's token never does.
    remote.canaries.host = type(remote.canaries.host)()
    remote.logging_account = type(remote.logging_account)()
    remote.orgs_dir = Path(REMOTE_HOME) / ".cactus" / "orgs"
    remote.read_only_folders = [f"{read_only_root(remote_id)}/{name}" for name in read_only]
    if config.git.host_config:
        bundle.notes.append("git.host_config is not carried to the instance")
    if config.dockerfile:
        # Built on this computer only: what it runs as root at the build stays on the machine it was written on.
        bundle.notes.append(f"dockerfile {config.dockerfile} is not built on the instance: its tools image alone")
        remote.dockerfile = None
    remote.cleanup.auto = False  # the instance goes with the session; its prepared image must not

    files_dir = f"{REMOTE_ROOT}/{remote_id}/files"
    secrets_dir = f"{SECRETS_ROOT}/{remote_id}"
    counter = iter(range(1, 10_000))

    def ship(path: Path, secret: bool) -> Path:
        source = Path(path).expanduser()
        if not source.is_file():
            raise RemoteError(f"{source}: not found; it is needed on the instance")
        name = f"{prefix}{next(counter):03d}-{source.name}"
        target_dir = bundle.secret / "files" if secret else bundle.public / "files"
        target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copyfile(source, target_dir / name)
        return Path(f"{secrets_dir}/files/{name}" if secret else f"{files_dir}/{name}")

    policies = remote.policies
    if policies.default and policies.default.inline_file:
        policies.default.inline_file = ship(policies.default.inline_file, secret=False)
    for rule in policies.rules:
        if rule.spec.inline_file:
            rule.spec.inline_file = ship(rule.spec.inline_file, secret=False)
    policies.inline_overrides = {k: ship(v, secret=False) for k, v in policies.inline_overrides.items()}
    # A named ceiling is looked up there, as policies are; a file goes with the session (each, per profile).
    def shipped_ceiling(ref: Optional[str]) -> Optional[str]:
        return str(ship(Path(ref), secret=False)) if ref and ref.endswith(".json") else ref

    if isinstance(remote.ceiling, dict):
        remote.ceiling = {pattern: shipped_ceiling(ref) for pattern, ref in remote.ceiling.items()}
    else:
        remote.ceiling = shipped_ceiling(remote.ceiling)
    for credential in remote.git.credentials:
        if credential.from_host:
            # Asked of this computer's git now, and sent like a token file: the instance never asks anyone.
            from .gitaccess import GitAccessError, resolve_token
            try:
                credential.username, token = resolve_token(credential)
            except GitAccessError as e:
                raise RemoteError(str(e)) from e
            name = f"{prefix}{next(counter):03d}-{credential.host}.token"
            target_dir = bundle.secret / "files"
            target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            atomic_write(target_dir / name, token + "\n", 0o600)
            credential.token_file, credential.from_host = Path(f"{secrets_dir}/files/{name}"), False
            continue
        credential.token_file = ship(credential.token_file, secret=True)
    if remote.git.ssh_key:
        remote.git.ssh_key = ship(remote.git.ssh_key, secret=True)
    if remote.egress.upstream_credentials:
        remote.egress.upstream_credentials = ship(remote.egress.upstream_credentials, secret=True)
    return remote


def long_term_profiles(profiles: Sequence[str], session_factory: Optional[Callable[..., Any]] = None) -> list[str]:
    """The profiles that resolve to an IAM user's long-term keys: the instance gets a session token of them."""
    from .credentials import has_long_term_keys
    from .ssologin import profile_session

    make = session_factory or profile_session
    return [p for p in profiles if has_long_term_keys(make(p))]


def resolve_named_here(sent: Config, config: Config, profiles: Sequence[str], accounts: dict[str, str],
                       bundle: "Bundle", remote_id: str,
                       session_factory: Optional[Callable[..., Any]] = None) -> None:
    """
    An IAM user's profile goes to the instance as a session token, which,
    obtained without MFA, cannot call IAM: the instance could not read its
    named policies. They are read here, with the keys, and sent as the
    statements they hold, in an inline file of that profile's own, first in
    the rules the instance reads (with the inline file it had, if any, and
    `readonly` kept as a name). What the session layer holds is the same.
    """
    from .config import PolicyRule, PolicySpec
    from .policies import (PolicyError, _statements, is_readonly, load_inline_file, managed_statements,
                           resolve_managed, select_spec)
    from .ssologin import profile_session

    make = session_factory or profile_session
    for profile in profiles:
        spec = select_spec(profile, config.policies)  # this computer's paths
        named = [ref for ref in spec.managed if not is_readonly(ref)]
        if not named:
            continue
        try:
            iam = make(profile).client("iam")
            statements = managed_statements(resolve_managed(named, accounts[profile], iam), iam)
            if spec.inline_file:
                statements += _statements(load_inline_file(Path(spec.inline_file).expanduser()))
        except PolicyError as e:
            raise RemoteError(f"profile {profile!r}: {e}") from e
        name = f"named-{profile}.json"
        target_dir = bundle.public / "files"
        target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(target_dir / name, json.dumps({"Version": "2012-10-17", "Statement": statements}) + "\n", 0o600)
        on_instance = Path(f"{REMOTE_ROOT}/{remote_id}/files/{name}")
        kept = [ref for ref in spec.managed if is_readonly(ref)]  # Cactus's own (readonly, viewonly), kept by name
        sent.policies.rules.insert(0, PolicyRule(match=[profile], spec=PolicySpec(managed=kept, inline_file=on_instance)))
        # A --policy-file override would replace that file on the instance: this profile's comes first.
        sent.policies.inline_overrides = {profile: on_instance, **sent.policies.inline_overrides}
        bundle.notes.append(f"{profile}: an IAM user's session token cannot read IAM on the instance; its named "
                            f"policies ({', '.join(named)}) were read here and go as their statements")


def prepare_bundle(config: Config, layout: Layout, workspace: Path, ws_hash: str, remote_id: str, task: str,
                   options: dict[str, Any], profiles: list[str], staging: Path,
                   full_config: Optional[dict[str, Any]] = None, instance_account: Optional[str] = None,
                   identities: Optional[dict[str, tuple[str, str]]] = None,
                   handoff: Optional["Handoff"] = None, channel_lease: Any = None, aws: Any = None,
                   say: Callable[[str], None] = print,
                   template: Any = None, new_folder: bool = False,
                   read_only: Sequence[str] = ()) -> Bundle:
    """
    Everything the instance gets, in two staging directories. `channel_lease`:
    the session's own bot (sessionbots.Lease), whose files are all of the
    channel the instance gets, with the authenticator's seed. `aws`: the
    session of remote.profile, where the companion's page is hosted.
    `read_only`: the names of the read-only folders' copies, pushed to the
    instance's read-only.git as ro-0, ro-1... in this order.
    """
    from .agents import AUTH_LOGIN
    from .channel import TOTP_SEED_FILE, ChannelStore
    from .login import has_login, refresh_shared_login

    bundle = Bundle(public=staging / "public", secret=staging / "secret")
    for directory in (bundle.public, bundle.secret):
        directory.mkdir(parents=True, mode=0o700)
    remote = config.remote
    secrets_dir = f"{SECRETS_ROOT}/{remote_id}"

    # Each session profile goes as its own temporary credentials: the instance's session scopes them down.
    exported = list(dict.fromkeys(profiles))
    if config.auth.bedrock and config.auth.agent_profile:
        exported.append(config.auth.agent_profile)
    aws_dir = bundle.secret / "aws"
    aws_dir.mkdir(mode=0o700)
    expiries: list[datetime] = []
    regions: dict[str, Optional[str]] = {}
    import boto3
    for profile in exported:
        credentials = export_credentials(profile, remote.max_hours)
        atomic_write(aws_dir / f"{profile}.json", json.dumps(credentials) + "\n", 0o600)
        expiries.append(datetime.fromisoformat(credentials["Expiration"]))
    for profile in dict.fromkeys([*profiles, *exported]):
        regions[profile] = boto3.Session(profile_name=profile).region_name or config.region
    bundle.source_expiry = min(expiries) if expiries else None

    if full_config is None:
        import botocore.session
        full_config = botocore.session.get_session().full_config

    if config.channel.enabled:
        if channel_lease is None:
            raise RemoteError("the channel is on but the session has no bot of its own")
        seed = ChannelStore(layout.channel).totp_seed_file()
        if config.channel.totp and seed is None:
            raise RemoteError("channel.totp is on but no authenticator was set up: cactus setup channel --totp")
        target = bundle.secret / "channel"
        target.mkdir(mode=0o700)
        for name, content in channel_lease.files.items():
            _write_bytes(target / name, content)
        if seed is not None:
            shutil.copyfile(seed, target / TOTP_SEED_FILE)

    agent_name = remote_agent(config)
    native = NATIVE_CLIS.get(agent_name)
    if native:
        key = layout.base / native.key_file
        if not key.is_file() or key.is_symlink():
            raise RemoteError(f"{native.title} needs its API key in {key}")
        _write_bytes(bundle.secret / "agent-key", key.read_bytes()[:4096].strip())
    logins = bundle.secret / "logins"
    if config.auth.mode == AUTH_LOGIN:
        for agent in config.agent_records:
            source = layout.agent_auth(agent) / agent.login_file
            # The newest login there is (a workspace's copy, the agent's own on this computer), as a
            # local session adopts it: the shared copy may be one whose token was refreshed elsewhere.
            layout.ensure_dirs(layout.agent_auth(agent))
            try:
                refresh_shared_login(source, layout.workspaces, agent, host=config.auth.share_host_login)
            except OSError as e:
                bundle.notes.append(f"{agent.title}'s login could not be brought up to date ({e})")
            if not has_login(source, agent):
                raise RemoteError(f"{agent.title} has no login on this computer yet: sign in once in a local session")
            (logins / agent.auth_dir).mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(source, logins / agent.auth_dir / agent.login_file)

    saved: dict[str, Any] = {"policies": {}, "egress": None}
    for profile in profiles:
        path = layout.workspace_policy_file(ws_hash, profile)
        if path.is_file() and not path.is_symlink():
            saved["policies"][profile] = path.read_text(encoding="utf-8")
    egress_file = layout.workspace_egress_file(ws_hash)
    if egress_file.is_file() and not egress_file.is_symlink():
        saved["egress"] = egress_file.read_text(encoding="utf-8")

    identities = identities or {}
    started = datetime.now(timezone.utc)
    ends_by = started + timedelta(hours=remote.max_hours)
    signin = None
    if profiles and mobile_signin_on(config, layout):
        signs_in = list(profiles)
        missing = [p for p in signs_in if p not in identities]
        known = {**identities, **(profile_identities(missing) if missing else {})}
        signin, key = mobile_signin_request(config, layout, signs_in, full_config, known, ends_by,
                                            channel_lease.bot.username, session=aws, say=say)
        _write_bytes(bundle.secret / "signin-key", b64u(key).encode())
    guarded = sorted(p for p, (account, _arn) in identities.items() if account == instance_account)
    if guarded:
        bundle.notes.append(f"{', '.join(guarded)}: in the account that runs the instance; the session's denies "
                            f"cover every way into the instance (by its tag {REMOTE_TAG}) and the companion's page")
    session_config = remote_config(config, profiles, bundle, remote_id, read_only)
    iam_users = long_term_profiles(profiles)
    if iam_users:
        missing = [p for p in iam_users if p not in identities]
        known = {**identities, **(profile_identities(missing) if missing else {})}
        resolve_named_here(session_config, config, iam_users, {p: known[p][0] for p in iam_users}, bundle, remote_id)
    bundle.data = {
        "version": 1,
        "id": remote_id,
        "root": f"{REMOTE_ROOT}/{remote_id}",
        "secrets": secrets_dir,
        "workspace_name": workspace.name,
        "agent": agent_name,
        "task": task,
        "config": encode(session_config),
        # As the Web UI's start takes them (`remote` a flag), so Start again of its record starts a remote session.
        "options": {**options, "remote": True, "remote_id": remote_id},
        "profiles": list(dict.fromkeys([*profiles, *exported])),
        # The mobile device's sign-in: where its Sign in button is, its request, and what the sign-in must give.
        "signin": signin,
        "regions": regions,
        "saved": saved,
        "ends_by": ends_by.isoformat(),
        # The checks on permission requests, as here: analysis.auto_minutes turns them on.
        "checks": config.analysis.auto,
        # The account that runs the instance: its profiles get instance_deny_statements.
        "instance_account": instance_account,
        # A local session's conversation, carried on: the agent's transcript and its id.
        "handoff": ({"agent": handoff.agent, "thread_id": handoff.thread_id,
                     "files": [rel for rel, _ in handoff.files]} if handoff else None),
        "idle_minutes": remote.idle_minutes,
        "done_minutes": remote.done_minutes,
        "agent_permissions": agent_permissions_of(config),
        # The times said on the mobile device are the user's own.
        "timezone": local_zone(),
        # remote.templates: its repositories (cloned on the instance into a new folder), setup and instructions.
        "template": ({"name": template.name, "repos": [asdict(r) for r in template.repos] if new_folder else [],
                      "instructions": template.instructions} if template else None),
        "setup": template.setup if template else None,
        "read_only": list(read_only),
    }
    if handoff:
        for rel, content in handoff.files:
            target = bundle.public / "handoff" / rel
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            _write_bytes(target, content)
    atomic_write(bundle.public / "bundle.json", json.dumps(bundle.data, indent=2) + "\n", 0o600)
    return bundle


def local_zone() -> str:
    """
    This computer's time zone, for the times the instance writes to the
    mobile device: its IANA name (TZ, else /etc/localtime's target, on Linux,
    WSL and macOS alike), else its current UTC offset.
    """
    name = os.environ.get("TZ", "").lstrip(":")
    if not re.fullmatch(r"[A-Za-z0-9_+-]{1,32}(/[A-Za-z0-9_+-]{1,32}){0,2}", name):
        try:
            name = os.path.realpath("/etc/localtime").split("/zoneinfo/", 1)[1]
        except (IndexError, OSError):
            name = ""
    if re.fullmatch(r"[A-Za-z0-9_+-]{1,32}(/[A-Za-z0-9_+-]{1,32}){0,2}", name) and name not in ("localtime", "UTC"):
        return name
    offset = datetime.now().astimezone().utcoffset() or timedelta(0)
    minutes = int(offset.total_seconds() // 60)
    return f"{'+' if minutes >= 0 else '-'}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def agent_permissions_of(config: Config) -> str:
    """
    `remote.agent_permissions`, or its default: `ask` with a channel, which
    has someone to ask, `edits` without. `ask` needs the agent's hooks, which
    the editors' own CLIs do not run headless, and a channel. Codex has no
    `edits`: run headless, it either asks nobody and runs everything, or
    has its calls asked about by cactus (`ask`), so it is refused rather
    than run as `all` under another name.
    """
    chosen = config.remote.agent_permissions
    agent = remote_agent(config)
    native = agent in NATIVE_CLIS
    if chosen == "ask" and (native or not config.channel.enabled):
        raise RemoteError("remote.agent_permissions: ask asks on your mobile device: it needs the channel "
                          "(channel.type), and Claude Code or Codex as the agent")
    permissions = chosen or ("ask" if config.channel.enabled and not native else "edits")
    if permissions == "edits" and agent == "codex":
        raise RemoteError("remote.agent_permissions: edits cannot hold Codex to file edits in a remote session: "
                          "choose ask (each other tool call asked on your mobile device, with the channel set up) "
                          "or all (every tool call runs without asking)")
    return permissions


def mobile_signin_on(config: Config, layout: Layout) -> bool:
    """
    `remote.mobile_signin`: off unless set, the safer default: a session
    that ends with the credentials it was given carries no token that
    reaches every account of the user's Identity Center. Set, it needs
    Telegram and the companion, hosted and paired.
    """
    from .companion import Pairing
    from .remotesetup import hosted_page

    remote = config.remote
    if not remote.mobile_signin or config.no_aws:
        return False
    if not (config.channel.enabled and hosted_page(layout) and Pairing.load(layout.channel) is not None):
        raise RemoteError("remote.mobile_signin needs the companion: pair it (Settings › Mobile, or cactus setup "
                          "channel companion), which also hosts its page")
    return True


def mobile_signin_request(config: Config, layout: Layout, profiles: list[str], full_config: dict[str, Any],
                          identities: dict[str, tuple[str, str]], ends_by: datetime,
                          session_bot: str, session: Any = None,
                          say: Callable[[str], None] = print) -> tuple[dict[str, Any], bytes]:
    """
    `remote.mobile_signin`: the session's request to the companion (only the
    paired companion accepts it, until the session's end; the reply goes to
    `session_bot`'s chat) and the key its reply is sealed with, which only
    this instance gets. Every profile signs in with the same IAM Identity
    Center, one the companion was paired for. The companion's page is checked
    to be this release's first: its Sign in button is sent once the session runs.
    """
    from .channel import ChannelError, ChannelStore, provider
    from .companion import Pairing, request_payload, session_key, sso_of

    from .remotesetup import SetupError, companion_page

    pairing = Pairing.load(layout.channel)
    if pairing is None:
        raise RemoteError("the companion is not paired: Settings › Mobile, or cactus setup channel companion")
    try:
        page_url = companion_page(layout, config, say, session=session)  # this release's page, sent again if not
        cactus = ChannelStore(layout.channel).pairing(provider(config.channel.type))
    except (SetupError, ChannelError) as e:
        raise RemoteError(str(e)) from e
    signs_in: dict[str, dict[str, str]] = {}
    for profile in profiles:
        found = sso_of(full_config, profile)
        if found is None:
            raise RemoteError(f"profile {profile} does not sign in with IAM Identity Center: a sign-in from the "
                              f"mobile device cannot renew its credentials")
        signs_in[profile] = found
    used = {(s["start_url"], s["region"]) for s in signs_in.values()}
    if len(used) != 1:
        raise RemoteError(f"a sign-in from the mobile device covers one IAM Identity Center; these profiles use "
                          f"{len(used)}")
    portal = used.pop()
    if portal not in pairing.portals:
        raise RemoteError(f"the companion was paired before {portal[0]} was in your AWS config: pair it again "
                          f"(cactus setup channel companion)")
    nonce = secrets.token_bytes(16)
    payload = request_payload(pairing.key, nonce, ends_by, pairing.portals.index(portal), session_bot)
    data = {"request": payload, "page": page_url, "chat_bot": cactus.bot if cactus else "",
            "nonce": b64u(nonce),
            "start_url": portal[0], "region": portal[1],
            "profiles": {p: {"account": s["account"], "role": s["role"]} for p, s in signs_in.items()},
            "identities": {p: arn for p, (_a, arn) in identities.items() if p in signs_in}}
    return data, session_key(pairing.key, nonce)


def lease_bot(config: Config, layout: Layout, state: "RemoteState", say: Callable[[str], None]) -> Any:
    """
    The session's own bot (sessionbots.py), with the channel on: its token is
    the only one of the channel's the instance gets. Recorded in the state, so
    the bot is freed and re-keyed when the work is back (`release_bot`).
    """
    from .channel import ChannelError, ChannelStore, provider

    if not config.channel.enabled:
        return None
    store = ChannelStore(layout.channel)
    try:
        service = provider(config.channel.type)
        if not store.paired(service):
            raise RemoteError(f"channel.type is {service.type} but it is not paired: cactus setup channel")
        if service.lease is None:
            raise RemoteError(f"{service.title} has no conversation of its own for a remote session")
        found = service.lease(store, state.id, Path(state.workspace).name,
                              busy=lambda other: other in bot_holders(layout), say=say)
    except ChannelError as e:
        raise RemoteError(str(e)) from e
    state.bot_id, state.bot = found.bot.id, found.bot.username
    state.save(layout)
    say(f"  Its chat: @{found.bot.username}, a bot of its own, with a token new for this session.")
    return found


def open_ids(layout: Layout) -> set[str]:
    """The remote sessions of this computer that may still be running."""
    return {s.id for s in list_states(layout) if s.status in OPEN_STATUSES}


def bot_holders(layout: Layout) -> set[str]:
    """
    The sessions that may hold a session bot now (sessionbots.py): the remote
    ones that may still run, and the local ones running here (channel.notify).
    """
    from .session import live_sessions

    local = {a.get("session_id") for a, _meta in live_sessions(layout)}
    return open_ids(layout) | {s for s in local if isinstance(s, str)}


def release_bot(layout: Layout, state: "RemoteState", say: Callable[[str], None]) -> None:
    """The session's bot back in the pool, its token replaced: the instance's copy stops working."""
    from .channel import ChannelError, ChannelStore, provider

    if state.bot_id is None:
        return
    try:
        service = provider("telegram")
        rotated = bool(service.release and service.release(ChannelStore(layout.channel), state.bot_id, state.id))
    except ChannelError:
        rotated = False
    if not rotated:
        say(f"@{state.bot}: its token could not be replaced now; it is, before the bot's next session.")
    state.bot_id = None
    state.save(layout)


def send_signin_button(layout: Layout, signin: dict[str, Any], remote_id: str, workspace: str,
                       say: Callable[[str], None]) -> None:
    """The session's Sign in button, in the cactus chat: only the cactus bot opens the companion."""
    from .channel import ChannelError, ChannelStore
    from .companion import send_signin_button as send
    from .sessionbots import cactus_bot

    try:
        api, pairing = cactus_bot(ChannelStore(layout.channel))
        send(api, pairing.chat, signin["page"], signin["request"], remote_id, workspace)
    except ChannelError as e:
        say(f"  Note: the Sign in button could not be sent ({e}): when the session asks, its chat gives the "
            f"request as a code to paste in the companion.")
        return
    say(f"  Its Sign in button is in your cactus chat (@{signin.get('chat_bot', '')}), for when it asks.")


# --- start, fetch, destroy -------------------------------------------------------------

Say = Callable[[str], None]


def confirm(question: str, prompt_input: Callable[[str], str], default: bool) -> bool:
    try:
        answer = prompt_input(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    except EOFError:
        return default
    return default if not answer else answer in ("y", "yes")


def describe_folder(snapshot: Any) -> list[str]:
    from .shadow import MAX_NESTED_DEPTH, SEND_MAX_NESTED_REPOS

    lines =[f"{snapshot.files} files, {snapshot.total_bytes / 1024 / 1024:.1f} MB"]
    if snapshot.secrets:
        lines.append(f"Left out, they look like secrets: {', '.join(snapshot.secrets[:12])}"
                     + (f" and {len(snapshot.secrets) - 12} more" if len(snapshot.secrets) > 12 else ""))
    if snapshot.too_large:
        lines.append(f"Left out, over 50 MB: {', '.join(snapshot.too_large[:8])}")
    went = [p for p in snapshot.nested_repos if p not in snapshot.nested_left]
    if went:
        lines.append(f"Repositories inside it, their files included: {', '.join(went[:8])}"
                     + (f" and {len(went) - 8} more" if len(went) > 8 else ""))
    if snapshot.nested_left:
        why = (f" (over {MAX_NESTED_DEPTH} levels deep, or past the first {SEND_MAX_NESTED_REPOS})" if went else "")
        lines.append(f"Left out, repositories of their own{why}: {', '.join(snapshot.nested_left[:8])}"
                     + (f" and {len(snapshot.nested_left) - 8} more" if len(snapshot.nested_left) > 8 else ""))
    return lines


@dataclass
class Handoff:
    """
    A local session's conversation, continued on the instance: the agent's
    transcript (its path in the agent's home, the same inside both containers,
    which open the folder at /workspaces/<name>) and the id to resume it by.
    """

    agent: str
    thread_id: str
    files: list[tuple[str, bytes]]  # (path under the agent's home, its content)


MAX_HANDOFF_BYTES = 100 * 1024 * 1024


def _regular_files(directory: Path, depth: int) -> list[tuple[Path, float]]:
    """
    Regular files under `directory`, `depth` levels at most, never through a
    symbolic link: the agent's home is the container's, and a link there could
    point at anything of the computer's.
    """
    found: list[tuple[Path, float]] = []
    try:
        if directory.is_symlink() or not directory.is_dir():
            return found
        entries = list(os.scandir(directory))
    except OSError:
        return found
    for entry in entries:
        if entry.is_symlink():
            continue
        if entry.is_file(follow_symlinks=False):
            found.append((Path(entry.path), entry.stat(follow_symlinks=False).st_mtime))
        elif depth > 0 and entry.is_dir(follow_symlinks=False):
            found += _regular_files(Path(entry.path), depth - 1)
    return found


def _read_nofollow(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        if os.fstat(fd).st_size > MAX_HANDOFF_BYTES:
            raise RemoteError("the agent's conversation is too large to carry on")
        with os.fdopen(fd, "rb") as f:
            fd = -1
            return f.read(MAX_HANDOFF_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)


def find_handoff(layout: Layout, ws_hash: str, agent: Any) -> Optional[Handoff]:
    """The newest conversation of the agent on this workspace, if it has one, read without following links."""
    home = layout.agent_data_dir(ws_hash, agent)
    if agent.name == "claude-code":
        found = [(p, t) for p, t in _regular_files(home / "projects", 1) if p.suffix == ".jsonl"
                 and p.parent.parent == home / "projects"]
    else:
        found = [(p, t) for p, t in _regular_files(home / "sessions", 4)
                 if p.name.startswith("rollout-") and p.suffix == ".jsonl"]
    if not found:
        return None
    newest = max(found, key=lambda item: item[1])[0]
    thread = newest.stem if agent.name == "claude-code" else newest.stem[-36:]
    if not re.match(r"^[0-9a-f-]{36}$", thread):
        return None
    return Handoff(agent=agent.name, thread_id=thread,
                   files=[(newest.relative_to(home).as_posix(), _read_nofollow(newest))])


REMOTE_AGENTS = ("claude-code", "codex")


@dataclass(frozen=True)
class NativeCli:
    """An editor's own AI as a CLI, for a remote session whose editor brings its AI (Cursor, Kiro)."""

    name: str  # the `models:` key and the editor's
    title: str
    key_file: str  # in ~/.cactus: the API key, the only way these CLIs sign in with no browser
    key_env: str
    install: str  # the vendor's install script, run in the container (its egress proxy applies)
    hosts: tuple[str, ...]  # added to an egress allowlist: the install, the CLI's service


NATIVE_CLIS = {
    "kiro": NativeCli("kiro", "Kiro CLI", "kiro-api-key", "KIRO_API_KEY", "curl -fsSL https://cli.kiro.dev/install | bash",
                      ("cli.kiro.dev", "prod.download.cli.kiro.dev", "runtime.*.kiro.dev",
                       "prod.us-east-1.auth.desktop.kiro.dev")),
    "cursor": NativeCli("cursor", "Cursor CLI", "cursor-api-key", "CURSOR_API_KEY",
                        "curl -fsS https://cursor.com/install | bash",
                        ("cursor.com", "downloads.cursor.com", "*.cursor.sh", "*.cursorapi.com")),
}


def remote_agent(config: Config) -> str:
    """
    What a remote session runs, from its CLI. The session's agent (Claude
    Code or Codex) when it has one; with an editor that brings its own AI
    (Cursor, Kiro) and no agent, that AI's own CLI; otherwise the configured
    `agent:`. The config is set to it, with no editor.
    """
    chosen = getattr(config, "remote_native", None)  # already worked out for this start
    if chosen:
        return chosen
    if not config.agents and config.ide in NATIVE_CLIS:
        native = config.ide
        config.ide = "vscode"
        config.remote_native = native  # type: ignore[attr-defined]  (not a setting: this start's choice)
        if config.allowed_tools is not None:
            raise RemoteError(f"allowed_tools needs Claude Code or Codex remotely: {NATIVE_CLIS[native].title}'s "
                              f"tool calls are not seen by the host")
        if config.egress.mode == "allowlist":
            config.egress.allow = list(dict.fromkeys(config.egress.allow + list(NATIVE_CLIS[native].hosts)))
        return native
    agents = config.agents or config.config_agents[:1]
    if len(agents) != 1 or agents[0] not in REMOTE_AGENTS:
        raise RemoteError("a remote session runs one agent from its CLI: Claude Code or Codex (--agent), or with "
                          "Cursor or Kiro and no agent, their own CLI")
    config.agents, config.ide = list(agents), "vscode"
    return agents[0]


@dataclass
class Plan:
    """What a remote start will do, worked out before anything leaves: shown to the user, who confirms it."""

    remote_id: str
    workspace: Path
    ws_hash: str
    profiles: list[str]
    lines: list[str]
    folder: list[str]
    git: bool
    snapshot: Any = None
    agent: str = ""
    history: Any = None  # shadow.FolderBranch: the branch that goes with its history (remote.git_history)
    # The repositories inside the folder that go with their branch's history: (path, shadow.FolderBranch).
    nested_history: list[tuple[str, Any]] = field(default_factory=list)
    # read_only_folders: (the folder here, its copy's name on the instance), sent as files and never brought back.
    read_only: list[tuple[Path, str]] = field(default_factory=list)


def instance_address(remote: Any) -> str:
    """
    What the plan says of the instance's address: private behind a NAT, or,
    where `remote.public_subnet` allows it, public when the subnet is (one
    look at its routes, as the start makes).
    """
    if not remote.public_subnet or not remote.subnet:
        return "private address only"
    try:
        _vpc, public = check_subnet(aws_session(remote.profile, remote.region).client("ec2"), remote.subnet, True)
    except Exception:  # botocore's errors, a login expired: the start checks it again
        return "a public address if its subnet is public (remote.public_subnet), closed to the internet"
    return ("a public address (a public subnet), closed to the internet: SSH from the endpoint only" if public
            else "private address only")


def _region_of(remote: Any) -> str:
    """The instances' region, from the config or the profile's own (nothing asked of AWS)."""
    if remote.region:
        return remote.region
    import boto3
    try:
        return boto3.Session(profile_name=remote.profile).region_name or ""
    except Exception:  # botocore's ProfileNotFound: the start says it
        return ""


def network_line(remote: Any, record: dict[str, Any]) -> str:
    """Where the instance goes and how it gets out, as the settings and Set up's record say."""
    from .remotesetup import cactus_network

    network = cactus_network(remote, record)
    if network is None and remote.subnet:
        return f"Network: your subnet {remote.subnet}, {instance_address(remote)}"
    if network is None:
        raise RemoteError("no subnet for the instances: set remote.subnet, or make a network of cactus's with Set up "
                          "(Settings › Remote, or cactus setup remote --prepare)")
    if network.get("kind") == "public":
        return (f"Network: cactus's public network ({network['subnet']}), a public address while the instance runs, "
                f"closed to the internet: SSH from the endpoint only")
    return (f"Network: cactus's private network ({network['subnet']}), a private address only, out through a NAT "
            f"gateway " + ("that is kept (billed by the hour)" if network.get("nat_kept") else
                           "made now and deleted once the work is back (billed by the hour meanwhile)"))


def image_line(config: Config, record: dict[str, Any], agent: str, template: Any = None) -> str:
    """What the instance starts from: cactus's image (the template's own, if Set up built one), or its base."""
    from .devcontainer import dockerfile_digest

    image = (record.get("images") or {}).get(template.name) if template else None
    if template and not image and template.base != DEFAULT_BASE:
        return (f"Image: {template.base}" + (", the account's own" if template.base.startswith("ami-") else "")
                + "; Docker, the tools and the tools image are installed at the start (some minutes)")
    image = image or record.get("image")
    if not image:
        return ("Image: Debian's latest; Docker, the tools and the tools image are installed at the start (some "
                "minutes; Set up can build an image that has them)")
    holds = [s[0] if s else "editor" for s in image.get("sets", [])]
    which = agent if agent in REMOTE_AGENTS else "editor"
    stale = image.get("dockerfile") != dockerfile_digest() or which not in holds or \
        sorted(image.get("tools") or []) != sorted(config.tools or [])
    return (f"Image: cactus's {image['id']} (built {str(image.get('built_at', ''))[:10]})"
            + ("; its tools image is not this session's (another agent, other tools or an older cactus): built at the "
               "start, some minutes (Set up builds the image again)" if stale else ", the tools image ready"))


def disk_line(remote: Any, record: dict[str, Any]) -> str:
    if remote.disk_key == "account":
        return "the account's EBS key (anyone allowed EBS there can read it)"
    if remote.disk_key != "cactus":
        return f"the KMS key {remote.disk_key}"
    if record.get("disk_key"):
        return "your own KMS key, kept, which only you may use"
    return ("a KMS key of this session's own, which only you may use, deleted with its instance (unless a kept one "
            "of yours exists: then that one)")


def plan_lines(config: Config, layout: Layout, agent_title: str, permissions: str, mobile: bool,
               native: bool, existing: bool = False, template: Any = None) -> list[str]:
    """What a start would do, from the settings as they are (and Set up's record), never from the defaults."""
    from .remotesetup import load_record

    remote, channel = config.remote, config.channel
    region = _region_of(remote)
    record = load_record(layout, remote.profile or "", region) if region else {}
    agent = remote_agent(config)
    # Scoped down, or (`role_name`, `roles`) a cactus role assumed with them, on the instance.
    roles = sorted({r["role"] if isinstance(r, dict) else str(r) for p in config.profiles if (r := config.role_for(p))})
    how = f"assumed as {', '.join(roles)}" if roles else "scoped down"
    store_has_seed = False
    if channel.enabled:
        from .channel import ChannelStore
        store_has_seed = ChannelStore(layout.channel).totp_seed() is not None
    approvals = "need an authenticator code" if channel.totp_on(store_has_seed) else "cannot be approved from it"
    ends = ("the session ends with them" if remote.end_with_credentials
            else "then the agent goes on without AWS")
    bedrock_profile = bool(config.auth.bedrock and config.auth.agent_profile)
    lines = [f"Instances: profile {remote.profile}{f' ({region})' if region else ''}, {remote.instance_type} "
             f"{'spot' if remote.spot else 'on demand'}, {remote.volume_gb} GB disk, at most {remote.max_hours} h, "
             f"stops {remote.idle_minutes} min after a turn with no reply ({remote.done_minutes} min once the "
             f"task is done)",
             "Network: the instance's own, as at its start" if existing else network_line(remote, record),
             image_line(config, record, agent, template),
             "Reached: SSH with a key only this computer has, through the VPC's EC2 Instance Connect Endpoint; no "
             "Systems Manager agent, no other key; disk: " + disk_line(remote, record),
             f"Agent: {agent_title} ("
             + {"all": "every tool without asking",
                "ask": "file edits without asking; any other tool call asked on your mobile device",
                "edits": "file edits without asking"}[permissions]
             + ", inside the container)" + (", experimental: its tool calls are not recorded" if native else ""),
             "Channel: " + (f"{channel.type}, a bot of the session's own; agent's replies "
                            f"{'on' if channel.agent_replies else 'off'}; high-risk "
                            f"requests {approvals}; voice {'on' if channel.voice else 'off'}" if channel.enabled
                            else "none: the agent works alone, and its requests are refused"),
             "Network out of the container: " + (f"allowlist ({len(config.egress.allow)} hosts of yours, and the "
                                                  f"built-in ones)" if config.egress.mode == "allowlist" else "open")
             + f"; exfiltration guard {config.exfiltration_guard}",
             "AWS credentials: " + ("yours, temporary, " + how + " on the instance for the agent; before they end, "
                                    "a sign-in on your mobile device renews them"
                                    if mobile else f"yours, temporary, {how} on the instance for the agent, "
                                                   f"until your profiles' sessions end: {ends}")
             + (f"; the agent's model (Bedrock): your temporary credentials of {config.auth.agent_profile}, until "
                f"that profile's session ends (the agent then has no model"
                + (", and the session ends" if remote.end_with_credentials else "") + ")" if bedrock_profile else ""),
             "Who else could read it while it runs ("
             + ("your temporary credentials, then your sign-in, good for every account of your Identity Center"
                if mobile else "your temporary credentials, not scoped down")
             + f", your folder, the agent's login): only who can change the instance or its key in the account of "
             f"{remote.profile} (stopping it clears its memory); best an account only you can reach"]
    return lines


def apply_template(config: Config, name: Optional[str]) -> Any:
    """
    The template a start names (or remote.template), laid over this start's
    config: its tools added, its instance's size and market. None without one.
    """
    try:
        template = config.remote.template_named(name)
    except ValueError as e:
        raise RemoteError(str(e)) from e
    if template is None:
        return None
    config.tools = sorted(dict.fromkeys([*config.tools, *template.tools]))
    if template.instance_type:
        config.remote.instance_type = template.instance_type
    if template.volume_gb:
        config.remote.volume_gb = template.volume_gb
    if template.spot is not None:
        config.remote.spot = template.spot
    return template


def new_folder_path(config: Config, name: str) -> Path:
    """
    Where a session on a new folder comes back: `remote.folders`/NAME, which
    must not exist yet (nothing of this computer's goes; the work comes
    back there).
    """
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name or ""):
        raise RemoteError("a new folder's name: letters, digits, '.', '_' and '-', up to 64 characters")
    folder = Path(os.path.expanduser(config.remote.folders)).resolve() / name
    if folder.exists():
        raise RemoteError(f"{folder} exists already: a new folder needs a name of its own")
    return folder


def new_folder_target(config: Config, value: str) -> Path:
    """
    A new folder, from `--new-folder` or the Web UI: a bare name under
    `remote.folders`, or a path that must not exist yet (the user's choice of
    where the work comes back).
    """
    if "/" not in value and not value.startswith("~"):
        return new_folder_path(config, value)
    folder = Path(os.path.expanduser(value)).resolve()
    if folder.exists():
        raise RemoteError(f"{folder} exists already: a new folder must not")
    return folder


def template_lines(template: Any) -> list[str]:
    if template is None:
        return []
    lines = [f"Template: {template.name}" + (f" ({template.description})" if template.description else "")
             + (f", image {template.base}" if template.base != "debian-13" else "")]
    for repo in template.repos:
        lines.append(f"  Cloned on the instance into {'the folder' if repo.path == '.' else repo.path + '/'} "
                     f"(a new folder only): {repo.url}" + (f" ({repo.branch})" if repo.branch else ""))
    if template.setup:
        lines.append(f"  Setup, in the container before the first turn: {template.setup[:200]}")
    return lines


def plan(config: Config, layout: Layout, workspace: Path, template: Any = None, new_folder: bool = False,
         options: Optional[dict[str, Any]] = None) -> Plan:
    """
    The checks a remote start makes, and what it would send (the folder's
    files, minus what is left out). `options`: the start's.
    """
    from .devcontainer import workspace_hash
    from .policies import PolicyError, expand_profiles
    from .shadow import SEND_MAX_NESTED_REPOS, WARN_TOTAL_BYTES, ShadowRepo, is_git_repository

    remote = config.remote
    if not remote.enabled:
        raise RemoteError("remote sessions need remote.profile: the profile of the account that runs the instances")
    agent = remote_agent(config)
    native = NATIVE_CLIS.get(agent)
    if native and not (layout.base / native.key_file).is_file():
        raise RemoteError(f"{native.title} signs in with an API key in a remote session: put yours in "
                          f"{layout.base / native.key_file} (0600)")
    profiles: list[str] = []
    if not config.no_aws:
        import boto3
        try:
            profiles = expand_profiles(config.profiles, list(boto3.session.Session().available_profiles))
        except PolicyError as e:
            raise RemoteError(str(e)) from e
    mobile = mobile_signin_on(config, layout)
    permissions = agent_permissions_of(config)
    check_tools()
    ws_hash = workspace_hash(str(workspace))
    lines = plan_lines(config, layout, native.title if native else config.agents[0], permissions, mobile, bool(native),
                       template=template)
    lines += template_lines(template)
    lines += profile_lines(config, profiles)
    shadow = ShadowRepo(layout.shadow_repo(ws_hash), workspace)
    if not new_folder or config.read_only_folders:
        shadow.ensure()
    read_only, read_only_lines = read_only_plan(config, layout, workspace, shadow)
    extra = dict(read_only=read_only)
    if new_folder:
        repos = template.repos if template else []
        folder = [f"A new folder: none of this computer's files go for it. The work comes back to {workspace} when "
                  f"you bring it back" + (", over fresh clones of the template's repositories" if repos else "") + "."]
        return Plan(remote_id=new_remote_id(), workspace=workspace, ws_hash=ws_hash, profiles=profiles, lines=lines,
                    folder=folder + read_only_lines, git=False, snapshot=None, agent=agent, **extra)
    # The repositories inside the folder go too, their files and, on a branch, its history: as a local session
    # sees them, and their commits come back as the folder's own do.
    _tree, snapshot = shadow._tree_of_folder(workspace, nested=True, max_repos=SEND_MAX_NESTED_REPOS)
    folder = describe_folder(snapshot)
    if snapshot.total_bytes > WARN_TOTAL_BYTES:
        folder.append("That is a lot to send; a .gitignore in the folder leaves out what the agent does not need.")
    git = is_git_repository(workspace)
    history = history_plan(remote, shadow, workspace, folder) if git else None
    nested = nested_history_plan(remote, shadow, workspace, snapshot, folder)
    return Plan(remote_id=new_remote_id(), workspace=workspace, ws_hash=ws_hash, profiles=profiles, lines=lines,
                folder=folder + read_only_lines, git=git, snapshot=snapshot, agent=agent, history=history,
                nested_history=nested, **extra)


def read_only_plan(config: Config, layout: Layout, workspace: Path,
                   shadow: Any) -> tuple[list[tuple[Path, str]], list[str]]:
    """
    read_only_folders in a remote session: each checked as a local session
    checks it, then described as it would go. They go as the workspace does
    (a snapshot, .gitignore applied, what looks like a secret left out), to a
    repository of their own on the instance that nothing is ever brought back
    from, and the container mounts their copies read-only.
    """
    from .devcontainer import WorkspaceSafetyError, read_only_mounts
    from .shadow import WARN_TOTAL_BYTES

    try:
        mounts = read_only_mounts(config.read_only_folders, workspace, Path.home(), layout.base)
    except WorkspaceSafetyError as e:
        raise RemoteError(str(e)) from e
    found: list[tuple[Path, str]] = []
    lines: list[str] = []
    for folder, target in mounts:
        name = target.rsplit("/", 1)[-1]
        if not READ_ONLY_NAME.match(name):
            raise RemoteError(f"read_only_folders: {folder}: its name cannot be a folder's on the instance")
        _tree, snapshot = shadow._tree_of_folder(folder)
        described = describe_folder(snapshot)
        lines.append(f"Read-only for the agent at {target}, as it is now, never brought back: {folder}, "
                     f"{described[0]}")
        lines += [f"  {line}" for line in described[1:]]
        if snapshot.total_bytes > WARN_TOTAL_BYTES:
            lines.append("  That is a lot to send; a .gitignore in it leaves out what the agent does not need.")
        found.append((folder, name))
    return found, lines


def history_plan(remote: Any, shadow: Any, workspace: Path, folder: list[str]) -> Any:
    """
    What the plan says of the folder's git history, and the branch that goes
    with it (remote.git_history), or None. Its secret-looking files are named:
    the snapshot leaves them out of the files, but a history carries every
    file ever committed.
    """
    from .shadow import ShadowError, folder_branch

    if not remote.git_history:
        folder.append("Git history: stays here (remote.git_history: false), and the agent works on the files; the "
                      "work comes back uncommitted.")
        return None
    branch, why = folder_branch(workspace)
    if branch is None:
        folder.append(f"Git history: not sent ({why}): the files only, and the work comes back uncommitted.")
        return None
    try:
        shadow.take_history(workspace, branch.branch, "refs/cactus/plan/history")
        secrets = shadow.history_secrets("refs/cactus/plan/history")
    except ShadowError as e:
        folder.append(f"Git history: not sent (git could not read it: {e}): the files only.")
        return None
    remotes = f", with its remotes {', '.join(branch.remotes)}" if branch.remotes else ""
    folder.append(f"Git history: {branch.branch} at {branch.head[:7]} goes with its history{remotes}; the agent "
                  f"commits there, and its commits come back onto {branch.branch} when you apply the work.")
    if secrets:
        folder.append("  WARNING: its history holds files that look like secrets, which go with it whatever the "
                      f"snapshot leaves out: {', '.join(secrets[:10])}{' ...' if len(secrets) > 10 else ''}. "
                      "To send the files only: Git history: Files only (-s remote.git_history=false).")
    return branch


def nested_history_plan(remote: Any, shadow: Any, workspace: Path, snapshot: Any,
                        folder: list[str]) -> list[tuple[str, Any]]:
    """
    The repositories inside the folder whose files go, each with its branch's history (remote.git_history), as
    the folder's own goes: (path, its FolderBranch). The plan names each, and warns of the secret-looking files
    in its history. One not on a branch, or that git cannot read, goes as files.
    """
    from .shadow import ShadowError, folder_branch

    went = [p for p in snapshot.nested_repos if p not in snapshot.nested_left]
    if not went or not remote.git_history:
        return []
    found: list[tuple[str, Any]] = []
    for index, path in enumerate(went):
        branch, why = folder_branch(workspace / path)
        if branch is None:
            folder.append(f"Repository {path}: its files only ({why}).")
            continue
        ref = f"refs/cactus/plan/nested/{index}"
        try:
            shadow.take_history(workspace / path, branch.branch, ref)
            secrets = shadow.history_secrets(ref)
        except ShadowError as e:
            folder.append(f"Repository {path}: its files only (git could not read its history: {e}).")
            continue
        folder.append(f"Repository {path}: {branch.branch} at {branch.head[:7]} goes with its history; its commits "
                      f"come back onto it when you apply the work.")
        if secrets:
            folder.append(f"  WARNING: the history of {path} holds files that look like secrets, which go with it: "
                          f"{', '.join(secrets[:10])}{' ...' if len(secrets) > 10 else ''}. To send the files only: "
                          f"Git history: Files only (-s remote.git_history=false).")
        found.append((path, branch))
    return found


def profile_lines(config: Config, profiles: list[str]) -> list[str]:
    """One line per session profile: its session policy."""
    from .policies import select_spec

    lines = []
    for profile in profiles:
        spec = select_spec(profile, config.policies)
        inline = f", inline {spec.inline_file}" if spec.inline_file else ""
        lines.append(f"Profile {profile}: {', '.join(spec.managed) or 'no named policy'}{inline}")
    return lines


def launch(config: Config, layout: Layout, workspace: Path, task: str, options: dict[str, Any],
           confirm_send: Callable[[Plan], bool], say: Say = print, handoff: Optional[Handoff] = None,
           remote_id: Optional[str] = None, public_address: bool = False,
           carry_on: Optional[Callable[[], Handoff]] = None, template: Optional[str] = None,
           new_folder: bool = False) -> RemoteState:
    """
    `cactus start --remote`, and the Web UI's: everything up to a running
    session on the instance. `confirm_send` sees the plan before anything
    leaves; `handoff` continues a local session's conversation there, or
    `carry_on` gives it once the user confirmed (it stops the local session
    first: never before the plan's checks and the user's yes).
    """
    from .shadow import SEND_MAX_NESTED_REPOS, ShadowRepo

    remote = config.remote
    chosen = apply_template(config, template)
    if new_folder and handoff is not None:
        raise RemoteError("a session on a new folder carries on no local conversation")
    the_plan = plan(config, layout, workspace, chosen, new_folder, options)
    if remote_id:
        the_plan.remote_id = remote_id
    remote_id, ws_hash, profiles = the_plan.remote_id, the_plan.ws_hash, the_plan.profiles
    recorded = {**options, "remote": True, "task": task.strip() or None, "template": template}
    if not task.strip() and chosen is not None and chosen.task:
        task = chosen.task
    if not task.strip():
        raise RemoteError("a remote session needs the agent's first instruction (task)")
    say(f"Remote session {remote_id}: {workspace}" + (" (a new folder)" if new_folder else ""))
    for line in the_plan.lines:
        say(f"  {line}")
    empty_dir = Path(tempfile.mkdtemp(prefix="cactus-new-folder-")) if new_folder else None
    shadow = ShadowRepo(layout.shadow_repo(ws_hash), empty_dir or workspace)
    if not new_folder:
        say(("The folder goes as it is now, uncommitted changes included, through a shadow repository "
             f"({shadow.git_dir}); your repository is not touched.") if the_plan.git else
            ("Remote sessions move files with git, and this folder is not a git repository: cactus keeps a shadow "
             f"repository for it in {shadow.git_dir}, and the folder itself gets no .git."))
    for line in the_plan.folder:
        say(f"  {line}")
    if handoff:
        say(f"  The agent's conversation goes too: it carries on from where it was ({handoff.thread_id}).")
    elif carry_on:
        say("  The agent's conversation goes too: the session on this workspace is stopped first, and it carries "
            "on from where it was.")
    if not confirm_send(the_plan):
        raise RemoteError("aborted by the user")
    if carry_on:
        handoff = carry_on()
    reap_launches(layout, say)  # a start killed before: what it held (its bot first) is free again
    try:
        if new_folder:
            snapshot = shadow.empty_snapshot(f"refs/cactus/snapshot/{remote_id}",
                                             f"cactus: {remote_id}, a new folder")
        else:
            snapshot = shadow.snapshot(f"refs/cactus/snapshot/{remote_id}",
                                       f"cactus: {remote_id}, the folder at the start", nested=True,
                                       max_repos=SEND_MAX_NESTED_REPOS)
        history = the_plan.history
        if history is not None:
            # Taken again now, with the files: the branch the instance gets is the one the snapshot is on.
            shadow.take_history(workspace, history.branch, f"refs/cactus/history-sent/{remote_id}")
            history.head = shadow.git("rev-parse", f"refs/cactus/history-sent/{remote_id}").decode().strip()
        nested_sent: list[dict[str, Any]] = []
        for index, (path, branch) in enumerate(the_plan.nested_history):
            ref = f"refs/cactus/nested-sent/{remote_id}/{index}"
            shadow.take_history(workspace / path, branch.branch, ref)
            nested_sent.append({"path": path, "branch": branch.branch, "index": index, "remotes": branch.remotes,
                                "base": shadow.git("rev-parse", ref).decode().strip()})
        for index, (folder, name) in enumerate(the_plan.read_only):
            shadow.snapshot(f"refs/cactus/read-only/{remote_id}/{index}", f"cactus: {remote_id}, {name}, read-only",
                            worktree=folder)
    except BaseException:
        if empty_dir:
            shutil.rmtree(empty_dir, ignore_errors=True)
        raise

    state = RemoteState(id=remote_id, workspace=str(workspace), ws_hash=ws_hash, profile=remote.profile,
                        region="", snapshot=snapshot.commit, task=task[:200], channel=config.channel.enabled,
                        template=chosen.name if chosen else None, new_folder=new_folder,
                        planned_repos=[asdict(r) for r in chosen.repos] if chosen and new_folder else [],
                        start_options=recorded,
                        history_branch=history.branch if history else None,
                        history_base=history.head if history else None,
                        read_only=[name for _folder, name in the_plan.read_only],
                        nested_files=not new_folder,
                        nested_sent=[{"path": n["path"], "branch": n["branch"], "base": n["base"]}
                                     for n in nested_sent])
    launcher = hold_launch(layout, remote_id)  # before its state exists: no one takes the start for a dead one
    state.save(layout)
    staging = Path(tempfile.mkdtemp(prefix="cactus-remote-"))
    sent = False  # whether anything of the user's reached the instance
    try:
        from .remotesetup import cactus_network, load_record, nat_up

        session = aws_session(remote.profile, remote.region)
        state.region = session.region_name
        ec2 = session.client("ec2")
        record = load_record(layout, remote.profile, state.region)
        network = cactus_network(remote, record)
        found = resources(session, config, say, network=network)
        state.endpoint, state.endpoint_rule = found.endpoint, shared_endpoint_rule(layout, state, found)
        state.save(layout)
        if network and network.get("kind") == "private":
            state.nat = True
            state.save(layout)
            nat_up(ec2, network, say, keep=bool(network.get("nat_kept")))
        from .diskkey import DiskKeyError, disk_key
        try:
            key, own_key = disk_key(session, remote.disk_key, say, record=layout.remote / "disk-keys.json",
                                    remote_id=remote_id, spot=remote.spot)
        except DiskKeyError as e:
            raise RemoteError(str(e)) from e
        if own_key:
            state.session_key = key
            state.save(layout)
        image = base_image(session, record, instance_architecture(ec2, remote.instance_type), chosen, say)
        public_key = session_key(layout.remote_dir(remote_id))
        state.user_data = digest(user_data_of(config, public_key, found.ssh_from))
        instance_account = session.client("sts").get_caller_identity()["Account"]
        state.instance_account = instance_account
        state.save(layout)
        identities = profile_identities(profiles)
        channel_lease = lease_bot(config, layout, state, say)
        bundle = prepare_bundle(config, layout, workspace, ws_hash, remote_id, task, options, profiles, staging,
                                instance_account=instance_account, identities=identities, handoff=handoff,
                                channel_lease=channel_lease, aws=session, say=say,
                                template=chosen, new_folder=new_folder, read_only=state.read_only)
        if history is not None:
            bundle.data["history"] = {"branch": history.branch, "head": history.head, "remotes": history.remotes}
        if nested_sent:
            bundle.data["nested_history"] = [{k: n[k] for k in ("path", "branch", "index", "remotes")}
                                             for n in nested_sent]
        # The repositories whose files went: the instance's result keeps them whatever else the agent makes.
        nested_paths = [p for p in snapshot.nested_repos if p not in snapshot.nested_left] if not new_folder else []
        if nested_paths:
            bundle.data["nested_paths"] = nested_paths
        if history is not None or nested_sent or nested_paths:
            atomic_write(bundle.public / "bundle.json", json.dumps(bundle.data, indent=2) + "\n", 0o600)
        for note in bundle.notes:
            say(f"  Note: {note}")
        if bundle.source_expiry:
            left = bundle.source_expiry - datetime.now(timezone.utc)
            say(f"  The session's credentials last until {bundle.source_expiry.astimezone():%H:%M}"
                f" ({max(0, int(left.total_seconds() // 60))} min): the session ends then"
                + ("." if config.remote.end_with_credentials else ", or the agent goes on without AWS."))
        state.ends_by = bundle.data["ends_by"]
        state.save(layout)
        say(f"Starting the instance ({remote.instance_type}{', spot' if remote.spot else ''})...")
        state.instance_id = launch_instance(session, config, found, remote_id, ws_hash, public_key, key,
                                            public_address=public_address, image=image)
        state.launched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        state.save(layout)
        say(f"  {state.instance_id}: waiting for it to boot...")
        state.spot_request = spot_request_of(ec2, state.instance_id) if remote.spot else None
        state.save(layout)
        wait_for(lambda: starting_state(ec2, state.instance_id) == "running", BOOT_TIMEOUT, "the instance's start")
        connection = Connection(layout.remote_dir(remote_id), state.instance_id, state.profile, state.region, session,
                                found.endpoint)
        connection.prepare()
        say(f"  Started from cactus's image {image}: setting it up..." if image else
            "  Installing what the session needs (Docker, git, the Dev Containers CLI)...")
        wait_for(lambda: instance_ready(connection), BOOT_TIMEOUT,
                 "the instance's setup (its /var/log/cloud-init-output.log says why)")
        open_ways = other_ways_in(connection)
        if open_ways:
            raise RemoteError(f"the instance still has another way in ({', '.join(open_ways)}): nothing was sent")
        say("  Only this computer's key opens it (no Systems Manager agent, no Instance Connect key lookup).")
        say("  Sending cactus, the session and the folder...")
        sent = True
        upload(connection, package_tarball(), f"{PACKAGE_DIR}/cactus")
        upload(connection, tar_directory(bundle.public), f"{REMOTE_ROOT}/{remote_id}")
        upload(connection, tar_directory(bundle.secret), f"{SECRETS_ROOT}/{remote_id}")
        repo = f"{REMOTE_ROOT}/{remote_id}/repo.git"
        connection.ssh(f"git init -q --bare {shlex.quote(repo)}")
        pushed = [f"refs/cactus/snapshot/{remote_id}:refs/heads/{SNAPSHOT_BRANCH}"]
        if history is not None:
            pushed.append(f"refs/cactus/history-sent/{remote_id}:refs/heads/{HISTORY_BRANCH}")
        pushed += [f"refs/cactus/nested-sent/{remote_id}/{n['index']}:refs/heads/{NESTED_HISTORY_BRANCH}{n['index']}"
                   for n in nested_sent]
        shadow.git("push", "-q", connection.url(repo), *pushed, extra_env=connection.git_env())
        if state.read_only:
            # A repository of their own: what comes back is taken from repo.git only.
            read_only_repo = f"{REMOTE_ROOT}/{remote_id}/read-only.git"
            connection.ssh(f"git init -q --bare {shlex.quote(read_only_repo)}")
            shadow.git("push", "-q", connection.url(read_only_repo),
                       *[f"refs/cactus/read-only/{remote_id}/{i}:refs/heads/ro-{i}"
                         for i in range(len(state.read_only))], extra_env=connection.git_env())
        root = f"{REMOTE_ROOT}/{remote_id}"
        log = f"{root}/host.log"
        connection.ssh(
            f"sudo -n systemd-run --unit cactus-{remote_id} --uid={OS_USER} --gid={OS_USER} "
            f"--setenv=HOME={REMOTE_HOME} --setenv=PYTHONPATH={PACKAGE_DIR} "
            f"--property=WorkingDirectory={REMOTE_HOME} --property=StandardOutput=append:{log} "
            f"--property=StandardError=append:{log} {PYTHON} -m cactus.remotehost run {root}/bundle.json")
        state.status = STATUS_LAUNCHED
        state.save(layout)
        say("  The session is starting on the instance (the first time, it builds the tools image).")
        try:
            status = wait_remote_status(connection, remote_id, ("running", "ended", "failed"), START_TIMEOUT)
        except InstanceUnreachable:
            # It failed and stopped itself between two looks: what it said is on its disk.
            status = {"status": "failed", "error": f"the instance stopped; bring the session back to read why "
                                                    f"(cactus stop {workspace})"}
        if status.get("status") == "failed":
            raise RemoteError(f"the session did not start on the instance: {status.get('error', 'see host.log')}")
        if bundle.data.get("signin"):
            send_signin_button(layout, bundle.data["signin"], remote_id, workspace.name, say)
        say(f"Remote session {remote_id} is running. You can close this computer"
            + (f": the agent's replies come in your chat with @{state.bot}, and you answer there."
               if config.channel.enabled else "; the agent works alone (no channel), and its requests are refused."))
        say(f"Back here: cactus stop {workspace}")
        return state
    except BaseException as e:
        interrupted = isinstance(e, KeyboardInterrupt)
        state.error = "interrupted on the computer" if interrupted else str(e)[:500]
        if state.instance_id is None:
            state.status = STATUS_FAILED
            release_bot(layout, state, say)
            try:
                release_endpoint_rule(layout, state)
                release_session_resources(layout, state, say=say, retire_key=True)
            except Exception as cleanup_error:  # botocore's errors: Clean up removes it later
                say(f"What this start made stays for now ({type(cleanup_error).__name__}): Clean up removes it.")
        state.save(layout)
        if state.instance_id and not sent:
            # Nothing of the user's reached it (its user data holds a public key only): it goes now, with what
            # was made for it, rather than wait for its time limit.
            try:
                destroy(layout, remote_id, say=say)
            except Exception as cleanup_error:  # botocore's errors
                say(f"The instance {state.instance_id} is left as it is ({type(cleanup_error).__name__}), with "
                    f"nothing of yours on it: cactus stop --discard {remote_id}")
        elif state.instance_id:
            what = "goes on by itself" if interrupted and state.status == STATUS_LAUNCHED else "is left as it is"
            say(f"The instance {state.instance_id} {what}: cactus stop {workspace} "
                f"(or cactus stop --discard {remote_id})")
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        if empty_dir:  # the new folder's stand-in: git ran in it until the snapshot was pushed
            shutil.rmtree(empty_dir, ignore_errors=True)
        if state.read_only:  # the read-only folders' snapshots, pushed or not: nothing comes back onto them
            try:
                shadow.drop_refs(f"refs/cactus/read-only/{remote_id}/")
            except Exception:  # ShadowError: refs of the user's own files, in their own ~/.cactus  # nosec B110
                pass
        launcher.close()


CONTINUE_TASK = ("Carry on with the task where you left off. If it is already done, say so briefly and summarise "
                 "what you changed.")


def continue_plan(config: Config, layout: Layout, state: RemoteState) -> Plan:
    """
    What continuing a session on its instance would do: the start's own
    checks and plan, without the folder (it is on the instance already).
    """
    from .policies import PolicyError, expand_profiles

    if state.status != STATUS_LAUNCHED or not state.instance_id:
        raise RemoteError(f"remote session {state.id} can be continued only while its work is on its instance "
                          f"(not brought back, not terminated)")
    remote = config.remote
    if (remote.profile, _region_of(remote) or state.region) != (state.profile, state.region):
        # Its instance lives where it was started: the settings now name another account or region.
        remote.profile, remote.region = state.profile, state.region
    agent = remote_agent(config)
    profiles: list[str] = []
    if not config.no_aws:
        import boto3
        try:
            profiles = expand_profiles(config.profiles, list(boto3.session.Session().available_profiles))
        except PolicyError as e:
            raise RemoteError(str(e)) from e
    mobile = mobile_signin_on(config, layout)
    permissions = agent_permissions_of(config)
    check_tools()
    native = NATIVE_CLIS.get(agent)
    lines = plan_lines(config, layout, native.title if native else config.agents[0], permissions, mobile, bool(native),
                       existing=True)
    lines = [f"Continues on its instance {state.instance_id} (run {state.runs + 1}), its folder and the agent's "
             f"conversation as the last run left them"] + lines[1:2] + lines[4:]
    lines += profile_lines(config, profiles)
    return Plan(remote_id=state.id, workspace=Path(state.workspace), ws_hash=state.ws_hash, profiles=profiles,
                lines=lines, folder=[], git=False, agent=agent)


def continue_session(config: Config, layout: Layout, remote_id: str, task: str = "",
                     confirm_send: Callable[[Plan], bool] = lambda _plan: True, say: Say = print) -> RemoteState:
    """
    A remote session whose run ended (idle, its time limit, its agent's
    usage limit, /stop) carried on where its work is: its instance started
    again, checked as a Bring back checks it (the user data it was launched
    with, no other way in), then given what a start gives, new: the
    credentials, its bot's token, the logins, a time limit of its own, and
    its run started on the same folder, resuming the agent's conversation.
    What comes back later is the work of every run.
    """
    say = plain(say)
    state = load_state(layout, remote_id)
    the_plan = continue_plan(config, layout, state)
    say(f"Remote session {remote_id}: continuing ({state.workspace})")
    for line in the_plan.lines:
        say(f"  {line}")
    if not confirm_send(the_plan):
        raise RemoteError("aborted by the user")
    try:
        launcher = hold_launch(layout, remote_id)
    except BlockingIOError as e:
        raise RemoteError(f"remote session {remote_id} is being started or continued already") from e
    staging = Path(tempfile.mkdtemp(prefix="cactus-remote-"))
    connection: Optional[Connection] = None
    sent = False  # the host's run started: from then on its own end stops the instance
    try:
        session = aws_session(state.profile, state.region)
        ec2 = session.client("ec2")

        def before_start() -> None:
            from .remotesetup import cactus_network, load_record, nat_up
            network = cactus_network(config.remote, load_record(layout, state.profile, state.region))
            if network and network.get("kind") == "private" and not state.nat:
                state.nat = True
                state.save(layout)
                nat_up(ec2, network, say, keep=bool(network.get("nat_kept")))

        def hold(link: Connection, _status: dict[str, Any], alive: bool) -> None:
            if not alive:
                # Its own time limit at once, as a start sets it (kept at every boot: cactus-boot reads the file):
                # a deadline left from the run before (or the minute a run's end gives it) would stop it in the
                # middle of what follows.
                minutes = config.remote.max_hours * 60
                deadline = int((datetime.now(timezone.utc) + timedelta(minutes=minutes)).timestamp())
                link.ssh(set_deadline_command(deadline, minutes))

        connection = connect_to(layout, state, session)
        status, ended, alive = reach_instance(ec2, connection, state, "nothing is sent", hold, say,
                                              spot_hint="continue it then", before_start=before_start,
                                              terminated=lambda: destroy(layout, remote_id, session, say=say))
        if alive:
            raise RemoteError("the session is still running on its instance: answer it in its chat")
        if not ended:
            say("The session's process stopped before its end: finishing it first...")
            connection.ssh(f"PYTHONPATH={PACKAGE_DIR} {PYTHON} -m cactus.remotehost finalize "
                           f"{REMOTE_ROOT}/{remote_id}/bundle.json", check=False, timeout=STOP_TIMEOUT)
            status = remote_status(connection, remote_id)
        # The login the run before kept for this computer, taken back before this run gets this computer's.
        from .remotelive import take_back_logins
        take_back_logins(layout, remote_id, connection, state, say)
        limit = status.get("limit") if isinstance(status.get("limit"), dict) else None
        if not task.strip():
            task = (config.resume.message or CONTINUE_TASK) if limit else CONTINUE_TASK
        runs = [r for r in (status.get("runs") or [status.get("session_id")]) if isinstance(r, str)][:50]
        thread_id = status.get("thread_id") if isinstance(status.get("thread_id"), str) else None
        instance_account = state.instance_account or session.client("sts").get_caller_identity()["Account"]
        identities = profile_identities(the_plan.profiles)
        channel_lease = lease_bot(config, layout, state, say)
        template = None
        if state.template:
            try:
                template = config.remote.template_named(state.template)
            except ValueError:
                say(f"  Note: the template {state.template} is no longer in the settings: its instructions are not "
                    f"given again")
        bundle = prepare_bundle(config, layout, Path(state.workspace), state.ws_hash, remote_id, task.strip(),
                                {"remote": True, "remote_id": remote_id}, the_plan.profiles, staging,
                                instance_account=instance_account, identities=identities,
                                channel_lease=channel_lease, aws=session, say=say,
                                template=template, read_only=state.read_only)
        bundle.data.update({"continued": True, "thread_id": thread_id, "runs": runs, "setup": None})
        atomic_write(bundle.public / "bundle.json", json.dumps(bundle.data, indent=2) + "\n", 0o600)
        for note in bundle.notes:
            say(f"  Note: {note}")
        say("  Sending the session (new credentials, its bot's new token, the logins)...")
        upload(connection, package_tarball(), f"{PACKAGE_DIR}/cactus")
        upload(connection, tar_directory(bundle.public), f"{REMOTE_ROOT}/{remote_id}")
        connection.ssh(f"rm -rf {SECRETS_ROOT}/{remote_id}")
        upload(connection, tar_directory(bundle.secret), f"{SECRETS_ROOT}/{remote_id}")
        root = f"{REMOTE_ROOT}/{remote_id}"
        log = f"{root}/host.log"
        unit = f"cactus-{remote_id}-{state.runs + 1}"
        connection.ssh(
            f"sudo -n systemd-run --unit {unit} --uid={OS_USER} --gid={OS_USER} "
            f"--setenv=HOME={REMOTE_HOME} --setenv=PYTHONPATH={PACKAGE_DIR} "
            f"--property=WorkingDirectory={REMOTE_HOME} --property=StandardOutput=append:{log} "
            f"--property=StandardError=append:{log} {PYTHON} -m cactus.remotehost run {root}/bundle.json")
        sent = True
        state.runs += 1
        state.continued_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        state.ends_by = bundle.data["ends_by"]
        state.notified = False
        state.save(layout)
        status = {}

        def started() -> bool:
            nonlocal status
            status = remote_status(connection, remote_id)
            return status.get("status") == "failed" or (status.get("status") == "running"
                                                         and status.get("session_id") not in runs)

        wait_for(started, START_TIMEOUT, "the session on the instance", every=15)
        if status.get("status") == "failed":
            raise RemoteError(f"the session did not start again on the instance: {status.get('error', 'see host.log')}")
        if bundle.data.get("signin"):
            send_signin_button(layout, bundle.data["signin"], remote_id, Path(state.workspace).name, say)
        say(f"Remote session {remote_id} is running again"
            + (f": its chat is @{state.bot}." if state.bot else "."))
        return state
    except BaseException:
        if connection is not None and not sent:
            # Started for a run that did not begin: it stops again rather than wait for its time limit.
            try:
                connection.ssh("sudo -n shutdown -h +1 \"cactus: the continuation did not start\"", check=False,
                               timeout=60)
                say(f"{state.instance_id} stops again in a minute; its work stays on it.")
            except Exception:  # an SSH failure: its time limit stops it
                say(f"{state.instance_id} stops by itself at its time limit.")
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        launcher.close()


LAUNCH_LOCK = "launch.lock"


def hold_launch(layout: Layout, remote_id: str) -> Any:
    """
    The start's lock on its session, held while it runs (closed, or its
    process gone, it is free): a state still launching whose lock is free
    belongs to a start that was killed, or a computer that went off.
    """
    import fcntl

    directory = layout.remote_dir(remote_id)
    layout.ensure_dirs(layout.remote, directory)
    handle = open(directory / LAUNCH_LOCK, "a")  # noqa: SIM115 (closed when the start ends)
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return handle


def launcher_gone(layout: Layout, state: RemoteState) -> bool:
    """Whether `state` is still launching but no start on this computer runs it any more."""
    import fcntl

    if state.status != STATUS_LAUNCHING:
        return False
    path = layout.remote_dir(state.id) / LAUNCH_LOCK
    try:
        if path.is_symlink():
            return False
        with open(path, "a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False  # its start holds it
            return True
    except OSError:
        return False


def reap_launches(layout: Layout, say: Say = print) -> None:
    """
    The starts that died on this computer (killed, the computer off): one
    with no instance yet is failed, and what it held released (its bot, the
    endpoint's rule, its disk key, the NAT gateway), as its own failure
    would have; one with an instance is left for the user to bring back or
    terminate, as said.
    """
    for state in list_states(layout):
        if not launcher_gone(layout, state):
            continue
        if state.instance_id:
            if not state.error:
                state.error = "the start stopped on this computer: bring it back, or terminate its instance"
                state.save(layout)
            continue
        state.status = STATUS_FAILED
        state.error = state.error or "the start stopped on this computer before its instance existed"
        release_bot(layout, state, say)
        try:
            release_endpoint_rule(layout, state)
            release_session_resources(layout, state, say=say, retire_key=True)
        except Exception as e:  # botocore's errors: Clean up removes it later
            say(f"What the start of {state.id} made stays for now ({type(e).__name__}): Clean up removes it.")
        state.save(layout)


def other_ways_in(connection: Connection) -> list[str]:
    """
    What would let someone else in, checked before anything is sent: a
    Systems Manager agent still running or installed, an AuthorizedKeysCommand
    (EC2 Instance Connect's key lookup), another authorized key.
    """
    out = connection.ssh(WAYS_IN_SCRIPT, check=False).stdout.decode("utf-8", errors="replace").split()
    if "checked" not in out:
        return ["the check did not run"]
    return [word for word in out if word != "checked"]


# other_ways_in's check, as one shell command: each way in found is printed as a word, then "checked".
# Process names (comm, 15 characters), not command lines: this script's own text names the agent.
WAYS_IN_SCRIPT = (
    "ps -eo comm= | grep -Eq '^(amazon-ssm-agen|ssm-agent-worke|ssm-session-wor)' && echo agent-running; "
    "{ command -v amazon-ssm-agent || ls /snap/amazon-ssm-agent; } >/dev/null 2>&1 && echo agent-installed; "
    "sudo -n sshd -T 2>/dev/null | grep -i '^authorizedkeyscommand ' | grep -qvi ' none$' "
    "&& echo authorized-keys-command; "
    "systemctl cat ssh.service 2>/dev/null | grep -qi authorizedkeyscommand && echo ssh-unit-keys-command; "
    f"test \"$(wc -l < /home/{OS_USER}/.ssh/authorized_keys)\" = 1 || echo other-keys; "
    "sudo -n find /root/.ssh -name 'authorized_keys*' -size +0 2>/dev/null | grep -q . && echo root-keys; "
    "echo checked")


def set_deadline_command(deadline: int, minutes: int) -> str:
    """The instance's time limit set again (/etc/cactus-deadline, which cactus-boot reads at every boot) and armed."""
    return (f"echo {int(deadline)} | sudo -n tee /etc/cactus-deadline >/dev/null && "
            f"sudo -n shutdown -h +{int(minutes)} \"cactus: the remote session's time limit\"")


def host_alive(connection: Connection, remote_id: str) -> bool:
    """Whether a run of the session's host is active on the instance (each run is a unit: cactus-<id>[-<n>])."""
    result = connection.ssh(f"systemctl list-units --state=active --no-legend --plain 'cactus-{remote_id}*' "
                            f"| grep -q .", check=False)
    return result.returncode == 0


def instance_ready(connection: Connection) -> bool:
    """The first boot's setup done; a RemoteError with the end of its log when it failed."""
    result = connection.ssh(f"test -f {READY_FILE} && echo ready || (test -f {FAILED_FILE} && "
                            f"sudo -n tail -n 15 /var/log/cloud-init-output.log && echo failed)", check=False)
    out = result.stdout.decode("utf-8", errors="replace").strip()
    if out.endswith("failed"):
        raise RemoteError("the instance's setup failed:\n" + out[:-len("failed")].rstrip()[-1500:])
    return out.endswith("ready")


def remote_status(connection: Connection, remote_id: str) -> dict[str, Any]:
    result = connection.ssh(f"head -c 100000 {REMOTE_ROOT}/{remote_id}/state.json", check=False, timeout=120)
    try:
        data = json.loads(result.stdout.decode("utf-8", errors="replace")[:100_000]) if result.returncode == 0 else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def wait_remote_status(connection: Connection, remote_id: str, statuses: tuple[str, ...], timeout: float,
                       sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    found: dict[str, Any] = {}

    def done() -> bool:
        nonlocal found
        found = remote_status(connection, remote_id)
        return found.get("status") in statuses

    wait_for(done, timeout, "the session on the instance", sleep, every=15)
    return found


def connect_to(layout: Layout, state: RemoteState, session: Any) -> Connection:
    """The SSH link to a session's instance (nothing reached yet)."""
    if not state.endpoint:
        raise RemoteError(f"remote session {state.id} has no EC2 Instance Connect Endpoint in its state")
    connection = Connection(layout.remote_dir(state.id), state.instance_id or "", state.profile, state.region,
                            session, state.endpoint)
    connection.prepare()
    return connection


# The instance's states in which it is going down: what a run's end does to it a minute after the end.
_GOING_DOWN = ("stopping", "stopped")


def reach_instance(ec2: Any, connection: Connection, state: RemoteState, refusal: str,
                   hold: Callable[[Connection, dict[str, Any], bool], None], say: Say, spot_hint: str,
                   before_start: Optional[Callable[[], None]] = None,
                   terminated: Optional[Callable[[], None]] = None) -> tuple[dict[str, Any], bool, bool]:
    """
    A session's instance running and reached, as Bring back and Continue
    need it: started again if it stopped (checked first: the user data it
    was launched with), no other way in, the session's state read on it, then
    `hold(connection, status, alive)`, which keeps it up for what follows (or
    refuses). Returns that state, whether the session ended, and whether a
    run of it is still alive.

    A run's end stops the instance a minute later (remotehost's shutdown), so
    a Bring back or a Continue right after it (a session ended from the
    phone) can find it running and lose it on the way: an SSH that fails, a
    check that did not run. When the instance turns out to be going down, it
    waits for the stop and starts it again, once, rather than fail on a click
    the user then repeats.
    """
    for attempt in (1, 2):
        current = instance_state(ec2, state.instance_id)
        if current in ("terminated", "shutting-down"):
            if terminated:
                terminated()
            raise RemoteError(f"{state.instance_id} was terminated: its work is gone")
        if current in _GOING_DOWN:
            if current == "stopping":
                say(f"{state.instance_id} is stopping (its run has just ended): waiting for it to stop...")
            wait_for(lambda: instance_state(ec2, state.instance_id) == "stopped", STOP_TIMEOUT, "the instance's stop")
            reason = ((describe_instance(ec2, state.instance_id) or {}).get("StateReason") or {}).get("Code")
            if reason == "Server.SpotInstanceShutdown":
                # Only EC2 starts an interrupted spot instance again, once it has the capacity.
                raise RemoteError(f"{state.instance_id} was stopped by EC2 (a spot interruption): EC2 starts it "
                                  f"again when capacity returns. {spot_hint}")
            check_user_data(ec2, state)
            if before_start:
                before_start()
            say(f"Starting {state.instance_id} again (it stopped when the session's run ended)...")
            ec2.start_instances(InstanceIds=[state.instance_id])
        else:
            check_user_data(ec2, state)
        wait_for(lambda: instance_state(ec2, state.instance_id) == "running", BOOT_TIMEOUT, "the instance's start")
        try:
            wait_for(lambda: connection.ssh("true", check=False, timeout=120).returncode == 0, BOOT_TIMEOUT,
                     "SSH to the instance")
            open_ways = other_ways_in(connection)
            if open_ways:
                raise RemoteError(f"the instance has another way in now ({', '.join(open_ways)}): someone may have "
                                  f"changed it, so {refusal}. Terminate it: cactus stop --discard {state.id}")
            status = remote_status(connection, state.id)
            ended = status.get("status") in ("ended", "failed")
            alive = not ended and host_alive(connection, state.id)
            hold(connection, status, alive)
            # What was read counts only if the instance was still up after `hold`: a read that failed on an
            # instance going down looks like a session whose process died.
            connection.forget_running()
            if connection.ssh("true", check=False, timeout=120).returncode != 0:
                raise InstanceUnreachable(f"{state.instance_id} stopped answering")
            return status, ended, alive
        except StillRunning:
            raise
        except RemoteError:
            if attempt == 2 or instance_state(ec2, state.instance_id) not in _GOING_DOWN:
                raise
            say(f"{state.instance_id} began to stop while it was being reached (its run had just ended): it is "
                f"started again once it has stopped.")
            connection.forget_running()
    raise AssertionError("unreachable")  # pragma: no cover


class StillRunning(RemoteError):
    """The session is still running on the instance and was not asked to stop."""


@dataclass
class Retrieved:
    """What came back from the instance, before anything touches the folder."""

    status: str
    reason: str
    ref: Optional[str] = None
    changes: list[tuple[str, str]] = field(default_factory=list)
    stat: str = ""
    symlinks: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)
    session_id: Optional[str] = None
    log_tail: str = ""
    # remote.git_history: the agent's branches that moved, {name: commit}, brought into the folder at Apply.
    commits: dict[str, str] = field(default_factory=dict)


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def plain(say: Say) -> Say:
    """
    What is said on this computer's terminal, without control characters:
    much of it comes from the instance (a reason, a log, file names the agent
    chose), and an escape sequence there could reach the terminal.
    """
    return lambda text: say(_CONTROL.sub("", text))


def retrieve(layout: Layout, remote_id: str, stop_running: bool, say: Say = print) -> Retrieved:
    """
    The instance started again if it stopped, the session stopped if asked
    (StillRunning otherwise), its records copied into this computer's
    sessions, and its result fetched into the shadow repository. The folder
    is not touched: `apply_result` does that. Never while a continuation of
    it runs (they hold the same lock).
    """
    try:
        guard = hold_launch(layout, remote_id)
    except BlockingIOError as e:
        raise RemoteError(f"remote session {remote_id} is being started or continued: bring it back once that is "
                          f"done") from e
    try:
        return _retrieve(layout, remote_id, stop_running, say)
    finally:
        guard.close()


def _retrieve(layout: Layout, remote_id: str, stop_running: bool, say: Say = print) -> Retrieved:
    from .shadow import ShadowRepo

    say = plain(say)
    state = load_state(layout, remote_id)
    if state.status == STATUS_DESTROYED or not state.instance_id:
        raise RemoteError(f"remote session {remote_id} has no instance any more")
    check_tools()
    session = aws_session(state.profile, state.region)
    ec2 = session.client("ec2")

    def hold(link: Connection, status: dict[str, Any], alive: bool) -> None:
        if alive and not stop_running:
            # Left as it is: a fetch's time limit now would stop the running session within the hour.
            raise StillRunning(f"the session is still {status.get('status', 'starting')} on the instance")
        # Also replaces the minute a run's end gives the instance before it stops.
        link.ssh("sudo -n shutdown -h +60 'cactus: fetch time limit'", check=False)

    connection = connect_to(layout, state, session)
    # What it held goes with it when it was terminated: its spot request, the endpoint's rule, its disk key, its
    # bot, the NAT.
    status, ended, alive = reach_instance(
        ec2, connection, state, "nothing is read from it", hold, say,
        spot_hint=f"Bring it back then, or terminate it and lose its work (cactus stop --discard {remote_id}).",
        terminated=lambda: destroy(layout, remote_id, session, say=say))
    if not ended:
        if not alive:
            # Its process is gone (a reboot, a spot interruption, a crash): its end is made now.
            say("The session's process stopped before its end: finishing it...")
            connection.ssh(f"PYTHONPATH={PACKAGE_DIR} {PYTHON} -m cactus.remotehost finalize "
                           f"{REMOTE_ROOT}/{remote_id}/bundle.json", check=False, timeout=STOP_TIMEOUT)
            status = remote_status(connection, remote_id)
        else:
            say("Stopping the session on the instance (it stays up until its work is here)...")
            connection.ssh(f"touch {REMOTE_ROOT}/{remote_id}/stop")
            status = wait_remote_status(connection, remote_id, ("ended", "failed"), STOP_TIMEOUT)
    # The login its end kept for this computer: a token it refreshed while this computer was off is the only
    # good one left (remotelive.take_back_logins).
    from .remotelive import take_back_logins
    take_back_logins(layout, remote_id, connection, state, say)
    found = Retrieved(status=str(status.get("status")), reason=str(status.get("reason") or status.get("error") or ""),
                      left_out=[str(p) for p in (status.get("left_out") or [])][:50])
    say(f"Session on the instance: {found.status} ({found.reason or '-'})")
    if found.status == "failed":
        log = connection.ssh(f"tail -n 30 {REMOTE_ROOT}/{remote_id}/host.log | head -c 20000", check=False,
                             timeout=120)
        found.log_tail = log.stdout.decode("utf-8", errors="replace").rstrip()

    session_id = status.get("session_id")
    # Every run of it on the instance has records of its own (continue_session): the earlier ones first, as many
    # as this computer started (the list is the instance's writing).
    runs = [r for r in (status.get("runs") or []) if isinstance(r, str)][-max(1, state.runs):]
    for run_id in dict.fromkeys([*runs, session_id] if isinstance(session_id, str) else runs):
        if not re.match(r"^[0-9A-Za-z_-]{1,64}$", run_id):
            continue
        if (layout.sessions / run_id).exists():
            if run_id == session_id and run_id != state.session_id:
                raise RemoteError(f"the instance names its session {run_id}, which this computer already has: its "
                                  f"records are not brought back over it")
            continue
        records = connection.ssh(f"tar -C {REMOTE_HOME}/.cactus/sessions -czf - {shlex.quote(run_id)} "
                                 f"| head -c {MAX_RECORD_BYTES + 1}", check=False, timeout=900)
        if len(records.stdout) > MAX_RECORD_BYTES:
            raise RemoteError("the session's records are larger than expected; not brought back")
        if records.stdout:
            try:
                count = extract_records(records.stdout, layout.sessions, run_id)
            except (tarfile.TarError, EOFError, OSError) as e:
                raise RemoteError(f"the session's records could not be read ({type(e).__name__})") from e
            if run_id == session_id:
                state.session_id = found.session_id = session_id
                # Saved now: a bring back that fails further on must find these records its own when retried.
                state.save(layout)
            localise_record(layout.sessions / run_id / "meta.json", state.workspace)
            say(f"Session records: {count} files in {layout.sessions / run_id} (cactus scan {run_id})")
            if run_id == session_id:
                note = report_when_back(layout, run_id)
                if note:
                    say(f"  {note}")

    result = status.get("result")
    if isinstance(result, str) and re.match(r"^[0-9a-f]{40}$", result):
        scratch = Path(tempfile.mkdtemp(prefix="cactus-fetch-")) if state.new_folder else None
        try:
            shadow = ShadowRepo(layout.shadow_repo(state.ws_hash), scratch or Path(state.workspace))
            found.ref = f"refs/cactus/result/{remote_id}"
            refs = [f"+refs/heads/{RESULT_BRANCH}:{found.ref}"]
            base = status.get("base")
            templated = isinstance(base, str) and re.match(r"^[0-9a-f]{40}$", base) is not None
            if templated:
                # A template's repositories, cloned on the instance: the result is the agent's work on them.
                refs.append(f"+refs/heads/{SNAPSHOT_BRANCH}:refs/cactus/base/{remote_id}")
            if state.history_branch:
                # The agent's branches, as the instance's host took them from its repository: commits only, checked
                # as they arrive (transfer.fsckObjects), reaching the user's repository only at Apply.
                shadow.drop_refs(f"refs/cactus/history/{remote_id}/")
                refs.append(f"+{AGENT_REFS}*:refs/cactus/history/{remote_id}/*")
            nested = nested_repos(status.get("nested"))
            if nested:
                # The branches of the repositories the agent made in the folder: commits only, checked as they
                # arrive, made repositories again at Apply (bring_nested).
                shadow.drop_refs(f"refs/cactus/nested/{remote_id}/")
                refs.append(f"+{NESTED_REFS}*:refs/cactus/nested/{remote_id}/*")
            shadow.git("fetch", "-q", connection.url(f"{REMOTE_ROOT}/{remote_id}/repo.git"), *refs,
                       extra_env=connection.git_env())
            state.nested = nested
            if state.history_branch:
                found.commits = {name: commit for name, commit in
                                 shadow.refs_under(f"refs/cactus/history/{remote_id}/").items()
                                 if commit != state.history_base}
            if templated:
                fetched = shadow.git("rev-parse", f"refs/cactus/base/{remote_id}").decode().strip()
                if fetched != base:
                    raise RemoteError("the instance's base snapshot is not the one its state names: not brought back")
                state.base = base
                state.repos = sent_repos(state, status.get("repos"))
            since = state.base or state.snapshot
            found.changes = shadow.changes(since, found.ref)
            if found.changes:
                found.stat = shadow.stat(since, found.ref).rstrip()
                found.symlinks = shadow.symlinks(found.ref, [p for s, p in found.changes if s != "D"])
        finally:
            if scratch:
                shutil.rmtree(scratch, ignore_errors=True)
    # The session is over: its bot is re-keyed, so the instance's copy is worthless. Before its state says so:
    # until then no other start takes the bot (open_ids), whose new token the release would undo.
    release_bot(layout, state, say)
    state.status = STATUS_FETCHED
    state.fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state.save(layout)
    # Everything is here: the NAT gateway (no session needing it) goes, and the instance stops at once rather
    # than at the fetch's time limit (its disk stays, with the work, until Terminate).
    try:
        release_session_resources(layout, state, session, say)
    except Exception as e:  # botocore's errors: the work is here all the same; Clean up finds the NAT
        say(f"The NAT gateway stays for now ({type(e).__name__}): Clean up removes it.")
    state.save(layout)
    try:
        connection.ssh("sudo -n systemctl poweroff --no-block", check=False, timeout=60)
        say(f"{state.instance_id}: stopping (its disk is kept until you terminate it).")
    except (RemoteError, subprocess.TimeoutExpired):
        say(f"{state.instance_id} stops by itself within the hour.")
    return found


# A repository's path in the folder, as the instance reports it: relative, no `.`, `..` or `.git` step.
NESTED_PATH = re.compile(r"^(?!.*(?:^|/)\.{1,2}(?:/|$))(?!.*(?:^|/)\.git(?:/|$))[^/\x00-\x1f]{1,255}(?:/[^/\x00-\x1f]{1,255}){0,9}$")


def nested_repos(reported: Any) -> list[dict[str, Any]]:
    """
    The repositories the agent made in the folder, as the instance's state names them (its writing): each
    with a plain relative path, an index of its own, a branch name and an `origin` URL Cactus accepts (an
    HTTPS one with no credentials, or SSH), else none. Their branches themselves are read from the fetched refs.
    """
    from .shadow import BRANCH_NAME, MAX_NESTED_REPOS, REMOTE_URL, SEND_MAX_NESTED_REPOS

    most = SEND_MAX_NESTED_REPOS + MAX_NESTED_REPOS  # the user's, and those the agent made
    found: list[dict[str, Any]] = []
    for item in reported if isinstance(reported, list) else []:
        if not isinstance(item, dict):
            continue
        path, index, branch, url = item.get("path"), item.get("index"), item.get("branch"), item.get("url")
        if not (isinstance(path, str) and NESTED_PATH.match(path) and isinstance(index, int)
                and not isinstance(index, bool) and 0 <= index < most
                and isinstance(branch, str) and BRANCH_NAME.match(branch)):
            continue
        if any(n["index"] == index or n["path"] == path for n in found):
            continue
        found.append({"path": path, "index": index, "branch": branch,
                      "url": url if isinstance(url, str) and REMOTE_URL.match(url) else None})
    return found[:most]


def sent_repos(state: RemoteState, reported: Any) -> list[dict[str, str]]:
    """
    The repositories the instance says it cloned, kept only where this
    computer sent them (the template's, at launch): the instance names the
    commits, never which repositories the user's own git clones here.
    """
    planned = {(str(r.get("url")), str(r.get("path"))) for r in state.planned_repos if isinstance(r, dict)}
    return [{"url": str(r.get("url")), "path": str(r.get("path")), "commit": str(r.get("commit"))}
            for r in (reported if isinstance(reported, list) else []) if isinstance(r, dict)
            and (str(r.get("url")), str(r.get("path"))) in planned][:20]


def apply_result(layout: Layout, remote_id: str) -> Any:
    """
    The result fetched by `retrieve` into the folder, or to a new folder next
    to it (shadow.py); with remote.git_history, the agent's commits into the
    folder's repository after it.
    """
    from .shadow import ShadowError, ShadowRepo

    state = load_state(layout, remote_id)
    if state.new_folder:
        return apply_new_folder(layout, state)
    shadow = ShadowRepo(layout.shadow_repo(state.ws_hash), Path(state.workspace))
    ref = f"refs/cactus/result/{remote_id}"
    elsewhere = Path(state.workspace).parent / f"{Path(state.workspace).name}.cactus-{remote_id}"
    outcome = shadow.apply(state.snapshot, ref, elsewhere, nested=state.nested_files)
    if state.history_branch and state.history_base:
        try:
            outcome.notes = shadow.bring_history(Path(state.workspace), remote_id, state.history_branch,
                                                 state.history_base, state.snapshot, outcome.written,
                                                 in_place=outcome.elsewhere is None)
        except ShadowError as e:
            outcome.notes = [f"The agent's commits could not be brought into your repository ({e}); they stay in "
                             f"{shadow.git_dir} under refs/cactus/history/{remote_id}/."]
    outcome.notes += _bring_nested(shadow, outcome.elsewhere or Path(state.workspace), state, outcome.written,
                                   in_place=outcome.elsewhere is None)
    return outcome


def _bring_nested(shadow: Any, folder: Path, state: RemoteState, written: Optional[list[str]] = None,
                  in_place: bool = False) -> list[str]:
    """The repositories inside the folder, their commits brought into `folder` (ShadowRepo.bring_nested)."""
    from .shadow import BRANCH_NAME, ShadowError

    if not state.nested:
        return []
    # This computer's own record of what went (never the instance's): a plain path, a branch name, a commit.
    sent = {n["path"]: n for n in state.nested_sent if isinstance(n, dict) and isinstance(n.get("path"), str)
            and NESTED_PATH.match(n["path"]) and BRANCH_NAME.match(str(n.get("branch", "")))
            and re.fullmatch(r"[0-9a-f]{40}", str(n.get("base", "")))}
    try:
        return shadow.bring_nested(folder, state.id, state.nested, sent=sent, snapshot=state.snapshot,
                                   written=written or [], in_place=in_place)
    except ShadowError as e:
        return [f"The agent's repositories could not be made again ({e}): their files are here; their branches "
                f"stay in {shadow.git_dir} under refs/cactus/nested/{state.id}/."]


@dataclass
class NewFolderOutcome:
    """What bringing back a session on a new folder wrote: where, and how (clones laid under it, or files only)."""

    folder: Path
    written: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    cloned: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    elsewhere: Optional[Path] = None
    conflicts: list[str] = field(default_factory=list)


def local_clone(repo: dict[str, Any], target: Path) -> Optional[str]:
    """
    A template's repository cloned on this computer at the commit the
    instance cloned, with the user's own git (their credentials), no hooks
    run and no local transport: a repository to review the agent's work in.
    None when it worked, else why not.
    """
    url, commit = str(repo.get("url", "")), str(repo.get("commit", ""))
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d{1,5})?/[A-Za-z0-9._~-][A-Za-z0-9._~/-]*", url) or \
            not re.fullmatch(r"[0-9a-f]{40}", commit):
        return "not a repository and commit cactus clones"
    safe = ["-c", "core.hooksPath=" + os.devnull, "-c", "protocol.allow=never", "-c", "protocol.https.allow=always"]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        clone = subprocess.run(["git", *safe, "clone", "-q", "--no-checkout", "--no-recurse-submodules", "--", url,
                                str(target)], capture_output=True, timeout=1800, env=env)
        if clone.returncode != 0:
            return clone.stderr.decode("utf-8", errors="replace").strip()[-300:] or "git clone failed"
        checkout = subprocess.run(["git", *safe, "-C", str(target), "checkout", "-q", commit], capture_output=True,
                                  timeout=600, env=env)
        if checkout.returncode != 0:
            return checkout.stderr.decode("utf-8", errors="replace").strip()[-300:] or "git checkout failed"
    except (OSError, subprocess.TimeoutExpired) as e:
        return str(e)
    return None


def apply_new_folder(layout: Layout, state: RemoteState) -> NewFolderOutcome:
    """
    A session on a new folder, brought back: the folder made now, under
    `remote.folders`. With a template's repositories, each is cloned here at
    the commit the instance had and the agent's changes are written over it,
    so they show as the repository's own uncommitted changes; without them,
    or when a clone fails here, the folder gets every file of the result.
    """
    from .shadow import ShadowRepo

    folder = Path(state.workspace)
    if folder.exists():
        folder = folder.parent / f"{folder.name}.cactus-{state.id}"
    outcome = NewFolderOutcome(folder=folder)
    ref = f"refs/cactus/result/{state.id}"
    folder.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".cactus-new-", dir=folder.parent))
    try:
        target = staging / folder.name
        shadow = ShadowRepo(layout.shadow_repo(state.ws_hash), staging)
        failed = []
        if state.base and state.repos:
            target.mkdir()
            for repo in state.repos:
                path = str(repo.get("path") or "")
                if not (path == "." or re.fullmatch(r"[A-Za-z0-9._][A-Za-z0-9._-]{0,99}", path)) or path == "..":
                    failed.append(f"{path}: not a folder name")
                    continue
                why = local_clone(repo, target if path == "." else target / path)
                if why:
                    failed.append(f"{repo.get('url')}: {why}")
                else:
                    outcome.cloned.append(path)
        if state.base and state.repos and not failed:
            shadow.worktree = target
            outcome.written, outcome.deleted = shadow.write_changes(state.base, ref, target)
        else:
            if target.exists():
                shutil.rmtree(target)
            shadow.materialize(ref, target)
            outcome.cloned = []
            outcome.written = [p for _s, p in shadow.changes(state.snapshot, ref)]
            if failed:
                outcome.notes.append("The repositories could not be cloned here (" + "; ".join(failed)[:500]
                                     + "): the folder has the session's files, without git.")
        target.rename(folder)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    outcome.notes += _bring_nested(ShadowRepo(layout.shadow_repo(state.ws_hash), folder), folder, state)
    return outcome


def fetch(layout: Layout, remote_id: str, assume_yes: bool, prompt_input: Callable[[str], str] = input,
          say: Say = print) -> RemoteState:
    """`cactus stop` of a remote session: the work and the records back, then the instance terminated (each asked first)."""
    say = plain(say)
    try:
        found = retrieve(layout, remote_id, stop_running=assume_yes, say=say)
    except StillRunning as e:
        say(f"{str(e)[0].upper()}{str(e)[1:]}.")
        if not confirm("Stop it now and bring its work back?", prompt_input, False):
            raise RemoteError("left running; fetch it again later") from e
        found = retrieve(layout, remote_id, stop_running=True, say=say)
    if found.log_tail:
        say("The end of its log:\n" + found.log_tail)
    state = load_state(layout, remote_id)
    if found.commits:
        say("The agent's commits: " + ", ".join(f"{name} at {commit[:7]}" for name, commit in found.commits.items()))
    if found.ref is None:
        say("The instance has no result to bring back (the session did not get as far as the end).")
    elif not found.changes and not found.commits:
        say("The agent changed no file.")
    else:
        say(f"\nThe agent's changes ({len(found.changes)} files):\n{found.stat}")
        if found.symlinks:
            say(f"  Symbolic links among them: {', '.join(found.symlinks[:10])}")
        if found.left_out:
            say(f"  Not brought back (secrets, large files, the .git of a repository made in the folder): "
                f"{', '.join(found.left_out[:10])}")
        if assume_yes or confirm(f"Apply them to {state.workspace}?", prompt_input, True):
            outcome = apply_result(layout, remote_id)
            if isinstance(outcome, NewFolderOutcome):
                say(f"Written to the new folder {outcome.folder}"
                    + (f", over fresh clones of {', '.join(outcome.cloned)}: git status shows the agent's changes."
                       if outcome.cloned else "."))
                for note in outcome.notes:
                    say(f"  {note}")
            elif outcome.elsewhere:
                say(f"You changed some of the same files since the start ({', '.join(outcome.conflicts[:8])}): "
                    f"the whole result is in {outcome.elsewhere}, and your folder is untouched.")
            else:
                say(f"Applied: {len(outcome.written)} written, {len(outcome.deleted)} deleted.")
            for note in getattr(outcome, "notes", []) if not isinstance(outcome, NewFolderOutcome) else []:
                say(f"  {note}")
        else:
            say(f"Not applied. It stays in {layout.shadow_repo(state.ws_hash)} as {found.ref}.")
    if assume_yes or confirm(f"Terminate the instance {state.instance_id} now?", prompt_input, True):
        destroy(layout, remote_id, say=say)
    else:
        say(f"It is stopped, and its disk kept (billed until it is deleted). Later: cactus stop --discard {remote_id}")
    return load_state(layout, remote_id)


def release_session_resources(layout: Layout, state: RemoteState, session: Any = None, say: Say = print,
                              retire_key: bool = False) -> None:
    """
    What a session made that costs, once it is no longer needed: the NAT
    gateway of cactus's private network (when no other session of this
    computer there still runs: its work back, or its instance gone), and,
    with `retire_key` (its instance terminated), its own disk key.
    """
    from .remotesetup import load_record, nat_down, network_of

    if not state.nat and not (retire_key and state.session_key):
        return
    session = session or aws_session(state.profile, state.region)
    if state.nat:
        others = [s for s in list_states(layout) if s.id != state.id and s.nat and s.status in OPEN_STATUSES
                  and (s.profile, s.region) == (state.profile, state.region)]
        network = network_of(load_record(layout, state.profile, state.region))
        if network and not others:
            nat_down(session.client("ec2"), network, say)
        state.nat = False
    if retire_key and state.session_key:
        from .diskkey import retire

        retire(session, state.session_key)
        say("This session's disk key: deleted in 7 days (no charge while it waits).")
        state.session_key = None


def shared_endpoint_rule(layout: Layout, state: RemoteState, found: Resources) -> Optional[list[str]]:
    """
    The endpoint rule this session needs: the one it added, else the one
    another session of this computer added to the same endpoint for the same
    instances' group, which this session uses as well (it found SSH let out
    already) and must hold too, or that session's end would remove it from
    under this one.
    """
    if found.endpoint_rule:
        return found.endpoint_rule
    return next((list(s.endpoint_rule) for s in list_states(layout) if s.id != state.id and s.endpoint_rule
                 and len(s.endpoint_rule) == 2 and s.endpoint_rule[1] == found.security_group
                 and (s.profile, s.region, s.endpoint) == (state.profile, state.region, found.endpoint)), None)


def release_endpoint_rule(layout: Layout, state: RemoteState, session: Any = None) -> bool:
    """
    The SSH rule this session added to the user's endpoint, removed unless
    another session of this computer still needs it (it is the same rule).
    True when it was removed.
    """
    rule = state.endpoint_rule
    if not rule:
        return False
    if _rule_held(layout, state):
        state.endpoint_rule = None  # the other session's, from now on
        return False
    remove_endpoint_rule((session or aws_session(state.profile, state.region)).client("ec2"), rule)
    state.endpoint_rule = None  # only once it is gone: until then Clean up finds it in this state
    return True


def destroy(layout: Layout, remote_id: str, session: Any = None, say: Say = print) -> None:
    """
    Terminate the instance (its volume goes with it) and its spot request,
    remove the endpoint's rule made for it, and forget the session's key.
    """
    state = load_state(layout, remote_id)
    if state.instance_id and state.status != STATUS_DESTROYED:
        from botocore.exceptions import ClientError

        session = session or aws_session(state.profile, state.region)
        ec2 = session.client("ec2")
        cancel_spot_request(ec2, state)  # first: a persistent request would start a new instance in its place
        try:
            ec2.terminate_instances(InstanceIds=[state.instance_id])
        except ClientError as e:
            if "NotFound" not in str(e):
                raise
        say(f"{state.instance_id}: terminating (its volume is deleted with it).")
    try:
        release_session_resources(layout, state, session, say, retire_key=bool(state.instance_id))
        if release_endpoint_rule(layout, state, session):
            say("The SSH rule added to the endpoint's security group for this session: removed.")
    except Exception as e:  # botocore's errors: the instance is gone all the same, and Clean up finds the rule
        say(f"The SSH rule added to the endpoint's security group stays for now ({type(e).__name__}): Clean up "
            f"removes it.")
    shutil.rmtree(layout.remote_dir(remote_id) / "ssh", ignore_errors=True)
    release_bot(layout, state, say)
    state.status = STATUS_DESTROYED
    state.destroyed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state.save(layout)
    remains = what_remains(layout, state) if state.instance_id else None
    if remains:
        say(remains)


# --- clean up ------------------------------------------------------------------------


@dataclass
class Leftover:
    """Something cactus made in the instances' account and keeps: what it is, what it costs, whether it can go now."""

    kind: str  # "instance", "endpoint-rule", "nat", "endpoint", "security-group", "image", "disk-key", "network",
    # "companion"
    id: str
    detail: str
    cost: str = ""  # "" when it costs nothing
    removable: bool = True
    why_kept: str = ""
    vpc: str = ""


def _tagged_instances(ec2: Any) -> list[dict[str, Any]]:
    found = []
    for page in ec2.get_paginator("describe_instances").paginate(Filters=[
            {"Name": "tag-key", "Values": [REMOTE_TAG]},
            {"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped"]}]):
        found += [i for r in page.get("Reservations", []) for i in r.get("Instances", [])]
    return found


def leftovers(layout: Layout, session: Any, profile: str = "") -> list[Leftover]:
    """
    What cactus keeps for remote sessions in the account and region of
    `session`, and whether each can go now. An instance this computer has
    work on, or did not start, is never removable; the endpoint and the
    security groups go only once no instance of cactus's is left in their VPC;
    the disk key only once no volume uses it (a stopped instance of another
    computer of yours may hold work encrypted with it). What Set up made
    (remotesetup.py: the NAT gateway, the image, the network) goes too; the
    next Set up, or start, makes it again.
    """
    from botocore.exceptions import ClientError

    from .diskkey import _remembered, alias_for, owner
    from .remotesetup import load_record, network_of

    ec2 = session.client("ec2")
    region = session.region_name
    states = {s.instance_id: s for s in list_states(layout) if s.instance_id}
    record = load_record(layout, profile, region) if profile else {}
    found: list[Leftover] = []
    instances = _tagged_instances(ec2)
    busy_vpcs = set()
    for instance in instances:
        state = states.get(instance["InstanceId"])
        item = Leftover("instance", instance["InstanceId"], f"{instance['State']['Name']}, "
                        f"{instance.get('InstanceType', '')} in {instance.get('VpcId', '')}",
                        cost="its hourly price while it runs; its disk while it exists", vpc=instance.get("VpcId", ""))
        builder = any(t.get("Key") == REMOTE_TAG and t.get("Value") == "image-builder"
                      for t in instance.get("Tags", []))
        if builder:
            item.detail = "the instance that built the image, left behind: " + item.detail
        elif state is None:
            item.removable, item.why_kept = False, "not started from this computer"
        elif state.status in OPEN_STATUSES:
            item.removable, item.why_kept = False, f"its work is not brought back yet ({state.workspace})"
        elif state.status == STATUS_FETCHED:
            item.removable, item.why_kept = False, f"brought back: terminate it in Sessions ({state.workspace})"
        if not item.removable:
            busy_vpcs.add(item.vpc)
        found.append(item)
    for state in _ended_holding(layout, "endpoint_rule", profile, region):
        if not _rule_held(layout, state):
            found.append(Leftover("endpoint-rule", state.endpoint_rule[0],
                                  f"SSH out to {state.endpoint_rule[1]}, added for session {state.id}"))
    running_nat = any(s.nat and s.status in OPEN_STATUSES and s.region == region for s in list_states(layout))
    for nat in ec2.describe_nat_gateways(Filters=[{"Name": "tag-key", "Values": [REMOTE_TAG]},
                                                  {"Name": "state", "Values": ["pending", "available"]}]).get(
            "NatGateways", []):
        found.append(Leftover("nat", nat["NatGatewayId"],
                              f"NAT gateway of cactus's private network ({nat.get('VpcId', '')})",
                              cost="by the hour, and by the GB it carries; its Elastic IP by the hour",
                              removable=not running_nat, why_kept="a session there still needs its way out",
                              vpc=nat.get("VpcId", "")))
    image = record.get("image")
    if image:
        found.append(Leftover("image", image["id"], f"cactus's image (AMI), built {image.get('built_at', '')[:10]}",
                              cost="its snapshot, by the GB-month"))
    for name, built in sorted((record.get("images") or {}).items()):
        if isinstance(built, dict) and built.get("id"):
            found.append(Leftover("image", built["id"], f"cactus's image for the template {name} (AMI), built "
                                                        f"{str(built.get('built_at', ''))[:10]}",
                                  cost="its snapshot, by the GB-month"))
    for state in _ended_holding(layout, "session_key", profile, region):
        found.append(Leftover("session-key", state.session_key, f"the disk key of session {state.id}, its "
                              f"deletion not scheduled yet", cost="about 1 USD a month, by the hour"))
    for endpoint in ec2.describe_instance_connect_endpoints(Filters=[{"Name": "tag-key", "Values": [REMOTE_TAG]}]).get(
            "InstanceConnectEndpoints", []):
        if endpoint.get("State") not in ("create-in-progress", "create-complete"):
            continue
        vpc = endpoint.get("VpcId", "")
        found.append(Leftover("endpoint", endpoint["InstanceConnectEndpointId"],
                              f"EC2 Instance Connect Endpoint of {vpc}",
                              removable=vpc not in busy_vpcs, why_kept="an instance in its VPC still needs it",
                              vpc=vpc))
    for tag in (SG_TAG, ENDPOINT_SG_TAG):
        for group in ec2.describe_security_groups(Filters=[{"Name": "tag-key", "Values": [tag]}]).get(
                "SecurityGroups", []):
            vpc = group.get("VpcId", "")
            found.append(Leftover("security-group", group["GroupId"], f"{group.get('GroupName', '')} in {vpc}",
                                  removable=vpc not in busy_vpcs, why_kept="an instance in its VPC still needs it",
                                  vpc=vpc))
    identity = session.client("sts").get_caller_identity()
    try:
        alias = alias_for(owner(identity["Arn"], identity["UserId"]))
    except Exception:  # not a caller a disk key is made for
        alias = None
    if alias:
        kms = session.client("kms")
        try:
            key = kms.describe_key(KeyId=alias)["KeyMetadata"]
        except ClientError:
            key = None
        if key and key.get("KeyState") == "Enabled":
            where = f"{identity['Account']}/{session.region_name}/{alias}"
            used = [v["VolumeId"] for page in ec2.get_paginator("describe_volumes").paginate(
                Filters=[{"Name": "encrypted", "Values": ["true"]}]) for v in page.get("Volumes", [])
                if v.get("KmsKeyId") == key["Arn"] and v.get("State") != "deleting"]
            item = Leftover("disk-key", alias, f"KMS key {key['KeyId']}", cost="about 1 USD a month")
            if _remembered(layout.remote / "disk-keys.json").get(where) != key["Arn"]:
                item.removable, item.why_kept = False, "this computer did not make it"
            elif used:
                item.removable, item.why_kept = False, f"{len(used)} disk(s) still use it ({', '.join(used[:3])})"
            found.append(item)
    from .deploy import COMPANION_STACK, companion_url

    page = companion_url(session)
    if page:
        busy = sorted(open_ids(layout))
        found.append(Leftover("companion", COMPANION_STACK, f"the companion's page, {page} (S3 bucket, CloudFront)",
                              cost="cents a month at most", removable=not busy,
                              why_kept=f"remote session {busy[0]} may still ask for a sign-in" if busy else ""))
    network = network_of(record)
    if network:
        found.append(Leftover("network", network["vpc"], f"cactus's {network.get('kind')} network (VPC, subnets, "
                              f"internet gateway)", removable=network["vpc"] not in busy_vpcs,
                              why_kept="an instance in it still needs it", vpc=network["vpc"]))
    return found


def _ended_holding(layout: Layout, name: str, profile: str, region: str) -> list[RemoteState]:
    """
    The ended sessions (destroyed, failed) of this profile and region that
    still hold `name` (endpoint_rule, session_key): what Clean up may take
    away in the account it looks at, never another's of the same name.
    """
    return [s for s in list_states(layout) if getattr(s, name) and s.status in (STATUS_DESTROYED, STATUS_FAILED)
            and s.region == region and (not profile or s.profile == profile)]


def _rule_held(layout: Layout, state: RemoteState) -> bool:
    """Whether a session that may still need it holds the same endpoint rule (it is the same rule)."""
    return any(s.id != state.id and s.status in OPEN_STATUSES + (STATUS_FETCHED,) and s.endpoint_rule
               == state.endpoint_rule and (s.profile, s.region) == (state.profile, state.region)
               for s in list_states(layout))


def clean_up(layout: Layout, session: Any, say: Say = print, profile: str = "") -> list[Leftover]:
    """
    Remove what `leftovers` says can go: instances this computer terminated
    already but which are still there, the endpoint rules added for ended
    sessions, the endpoint and the security groups (free, but nobody's once
    the sessions are over), and the disk key, scheduled for deletion in 7
    days (its alias deleted, so the next session makes a new one). Returns
    what stays.
    """
    from botocore.exceptions import ClientError

    from .diskkey import retire
    from .remotesetup import load_record, network_of, remove_image, remove_network, save_record

    ec2 = session.client("ec2")
    reap_launches(layout, say)  # a start that died holds nothing any more
    found = leftovers(layout, session, profile)
    kept = [item for item in found if not item.removable]
    record = load_record(layout, profile, session.region_name) if profile else {}

    def save() -> None:
        if profile:
            save_record(layout, profile, session.region_name, record)

    def forget(name: str) -> None:
        record.pop(name, None)
        save()

    from .deploy import SetupError as StackError

    def attempt(item: Leftover, action: Callable[[], Any], done: str) -> bool:
        """True once done; otherwise the item is kept, with why."""
        try:
            action()
            say(f"{item.id}: {done}")
            return True
        except StackError as e:  # the companion's stack: CloudFormation said why
            item.why_kept = str(e)[:300]
            kept.append(item)
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            item.why_kept = ("still in use: Clean up again in a few minutes" if code == "DependencyViolation"
                             else f"{code or 'refused'}: {e.response.get('Error', {}).get('Message', '')[:200]}")
            kept.append(item)
        return False

    for item in [i for i in found if i.removable and i.kind == "instance"]:
        state = next((s for s in list_states(layout) if s.instance_id == item.id), None)

        def terminate(i: Leftover = item, s: Optional[RemoteState] = state) -> None:
            if s is not None:
                cancel_spot_request(ec2, s)  # first, and in the same attempt: a request left brings an instance back
            ec2.terminate_instances(InstanceIds=[i.id])
        attempt(item, terminate, "terminating")
    for state in _ended_holding(layout, "endpoint_rule", profile, session.region_name):
        if not _rule_held(layout, state):
            item = next((i for i in found if i.kind == "endpoint-rule" and i.id == state.endpoint_rule[0]), None)
            if item is None or not attempt(item, lambda s=state: remove_endpoint_rule(ec2, s.endpoint_rule),
                                           "its SSH rule removed"):
                continue  # kept in this state: the next Clean up tries again
        state.endpoint_rule = None  # removed, or a session that may still run holds it: it goes with that one
        state.save(layout)
    for item in [i for i in found if i.removable and i.kind == "nat"]:
        def delete_nat(i: Leftover = item) -> None:
            nat = ec2.describe_nat_gateways(NatGatewayIds=[i.id])["NatGateways"][0]
            ec2.delete_nat_gateway(NatGatewayId=i.id)
            ec2.get_waiter("nat_gateway_deleted").wait(NatGatewayIds=[i.id])
            for address in nat.get("NatGatewayAddresses", []):
                if address.get("AllocationId"):
                    ec2.release_address(AllocationId=address["AllocationId"])
            if network_of(record):
                record["network"]["nat_kept"] = False  # from now on, made for each session again
                save()
        attempt(item, delete_nat, "deleted, and its Elastic IP released")
    def forget_image(image_id: str) -> None:
        if (record.get("image") or {}).get("id") == image_id:
            record.pop("image", None)
        record["images"] = {n: b for n, b in (record.get("images") or {}).items() if b.get("id") != image_id}
        if not record["images"]:
            record.pop("images")
        save()

    for item in [i for i in found if i.removable and i.kind == "image"]:
        attempt(item, lambda i=item: remove_image(ec2, {"id": i.id}) or forget_image(i.id),
                "deregistered, its snapshot deleted")
    for item in [i for i in found if i.removable and i.kind == "companion"]:
        def remove_page() -> None:
            from .deploy import remove_companion
            from .remotesetup import forget_page, hosted_page

            remove_companion(session)
            hosted = hosted_page(layout)
            if hosted and hosted["account"] == session.client("sts").get_caller_identity()["Account"]:
                forget_page(layout)  # the next pairing or Set up hosts it again; the device's pairing stays
            forget("companion")
        attempt(item, remove_page, "deleted (its bucket and CloudFront distribution)")
    for state in _ended_holding(layout, "session_key", profile, session.region_name):
        item = next((i for i in found if i.kind == "session-key" and i.id == state.session_key), None)
        if item is not None and attempt(item, lambda s=state: retire(session, s.session_key), "deleted in 7 days"):
            state.session_key = None  # only once it is: until then Clean up finds it in this state
            state.save(layout)
    for item in [i for i in found if i.removable and i.kind == "endpoint"]:
        attempt(item, lambda i=item: ec2.delete_instance_connect_endpoint(InstanceConnectEndpointId=i.id),
                "deleting (a few minutes)")
    groups = [i for i in found if i.removable and i.kind == "security-group"]
    # The groups name each other (the endpoint's lets SSH out to the instances', which lets it in): those
    # rules go first, or neither group could be deleted.
    for item in groups:
        try:
            described = ec2.describe_security_groups(GroupIds=[item.id])["SecurityGroups"][0]
            if described.get("IpPermissions"):
                ec2.revoke_security_group_ingress(GroupId=item.id, IpPermissions=described["IpPermissions"])
            if described.get("IpPermissionsEgress"):
                ec2.revoke_security_group_egress(GroupId=item.id, IpPermissions=described["IpPermissionsEgress"])
        except ClientError:
            pass  # its deletion says why
    for item in groups:
        attempt(item, lambda i=item: ec2.delete_security_group(GroupId=i.id), "deleted")
    kms = session.client("kms")

    def forget_key(item: Leftover) -> None:
        key = kms.describe_key(KeyId=item.id)["KeyMetadata"]
        kms.delete_alias(AliasName=item.id)
        kms.schedule_key_deletion(KeyId=key["KeyId"], PendingWindowInDays=7)

    for item in [i for i in found if i.removable and i.kind == "disk-key"]:
        attempt(item, lambda i=item: forget_key(i) or forget("disk_key"), "deleted in 7 days (no charge while it "
                "waits); each session then gets a key of its own")
    network = network_of(record)
    for item in [i for i in found if i.removable and i.kind == "network"]:
        attempt(item, lambda: remove_network(ec2, network) or forget("network"),
                "deleted (Set up makes it again)")
    return kept


def what_remains(layout: Layout, state: RemoteState) -> Optional[str]:
    """
    Said after the last session of this computer in an account ends: what
    cactus still keeps there and what it costs, for Clean up.
    """
    others = [s for s in list_states(layout) if s.id != state.id and s.status in OPEN_STATUSES + (STATUS_FETCHED,)
              and s.profile == state.profile and s.region == state.region]
    if others:
        return None
    from .remotesetup import load_record

    record = load_record(layout, state.profile, state.region)
    costs = [what for what, there in (("your disk key (about 1 USD a month)", record.get("disk_key")),
                                      ("cactus's images (their snapshots, by the GB-month)",
                                       record.get("image") or record.get("images")),
                                      ("the NAT gateway you kept (by the hour)",
                                       (record.get("network") or {}).get("nat_kept"))) if there]
    return (f"No other remote session of this computer in {state.profile} ({state.region}). Cactus keeps there "
            + (f"{', '.join(costs)}, and " if costs else "") + "the endpoint, the security groups and any network "
            "of its own (free) for the next sessions: Clean up removes them (Settings › Remote, or cactus setup "
            "remote --cleanup).")
