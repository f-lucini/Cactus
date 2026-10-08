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

Where it runs: an account of its own (`remote.profile`), in the subnet the
user names (`remote.subnet`, with a way out: the instance gets a private
address only), with an instance profile allowed to use Systems Manager and a
security group made at the first start with no inbound rule. Nothing has to
be deployed; `cactus setup remote` can deploy a role dedicated to cactus.

How the computer reaches it: SSH through a Session Manager session, with a
key made for this session and pushed for 60 seconds before each connection
by EC2 Instance Connect. No port is open, no key stays on the instance, and
the connection is AWS-authenticated as the profile's identity. ssh refuses
every forwarding: the instance can never reach back into the computer.

The session's AWS credentials, three ways (`remote.credentials`):
- `user` (default): the user's own temporary credentials of each session
  profile (an IAM user's keys are never sent: a session token of theirs is),
  sent to the instance's memory. They end with their profile's session (an
  Identity Center permission set: 1 to 12 hours); the agent then goes on
  without AWS, or the session ends (`remote.end_with_credentials`).
- `phone`: an IAM Identity Center sign-in the user makes on the phone, in the
  Telegram companion, when the session asks (companion.py): the session gets
  a token of its own, renewed while the user's sign-in lasts, logged out at
  its end. The computer sends a request only the paired companion accepts,
  and the key its reply is sealed with.
- `role`: nothing of the user's: the instance's role (cactus setup remote) is
  trusted by the cactus role of each account (cactus setup --remote),
  with no end and no sign-in; the computer says each session's account and
  the user it is for (the source identity).
The computer's own SSO login never leaves it.

What else it gets: in its home directory (encrypted EBS) the cactus package,
the session's config (dataclasses as JSON, with the computer's file paths
replaced), the inline policy files and the folder's snapshot (shadow.py); in
/run/cactus/<id> (memory only) the git tokens, an editor CLI's API key, the
channel's token, pairing and authenticator seed. The agent's login goes to
its home on the volume while the session runs.

When it ends (the agent idle for `remote.idle_minutes`, `remote.max_hours`,
/stop), the instance commits the folder, deletes the secrets and stops
itself; an OS-level shutdown, set again at every boot, stops it at
`max_hours` whatever the session does. A stopped instance costs only its
volume. Back at the computer, `cactus stop <workspace>` (or Bring back in the
Web UI) starts it again if needed, brings the work back (applied to the
folder where it changed nothing of the user's; otherwise to a new folder)
together with the session's records (journal, requests, meta.json: `cactus
scan` works on them), and terminates it.
"""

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
from typing import Any, Callable, Optional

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

OS_USER = "ubuntu"
REMOTE_HOME = f"/home/{OS_USER}"
REMOTE_ROOT = f"{REMOTE_HOME}/cactus-remote"
SECRETS_ROOT = "/run/cactus"  # /run is a tmpfs on Ubuntu: memory only
PACKAGE_DIR = "/opt/cactus/lib"
PYTHON = "/opt/cactus/venv/bin/python"
AMI_PARAMETER = "/aws/service/canonical/ubuntu/server/24.04/stable/current/{arch}/hvm/ebs-gp3/ami-id"
READY_FILE = "/var/lib/cactus/ready"
FAILED_FILE = "/var/lib/cactus/failed"
REMOTE_ID_PATTERN = re.compile(r"^r\d{8}-\d{6}-[0-9a-f]{6}$")
INSTANCE_ID_PATTERN = re.compile(r"^i-[0-9a-f]{8,17}$")
SNAPSHOT_BRANCH = "snapshot"
RESULT_BRANCH = "result"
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
    session_id: Optional[str] = None
    fetched_at: Optional[str] = None
    destroyed_at: Optional[str] = None
    notified: bool = False
    error: Optional[str] = None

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
    import boto3
    session = boto3.Session(profile_name=profile, region_name=region)
    if not session.region_name:
        raise RemoteError(f"profile {profile!r} has no region: set remote.region")
    return session


def check_private_subnet(ec2: Any, subnet: str) -> str:
    """
    A subnet of the user's for the instance: it must exist and be private (no
    route to an internet gateway: the instance never gets a public address, so
    its way out is a NAT). Returns its VPC.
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
    if any(str(r.get("GatewayId", "")).startswith("igw-") for r in routes):
        raise RemoteError(f"{subnet} is a public subnet (its default route goes to an internet gateway): the "
                          f"instance never gets a public address, so it needs a private subnet with a NAT gateway. "
                          f"Name a private subnet whose way out is a NAT gateway.")
    if not routes:
        raise RemoteError(f"{subnet} has no way out to the internet (no default route): the agent needs its model, "
                          f"the packages and AWS. Give it a NAT gateway, or name another subnet.")
    return vpc


def setup(profile: str, region: Optional[str], role_names: list[str], role_name: Optional[str] = None,
          sleep: Callable[[float], None] = time.sleep) -> dict[str, str]:
    """
    `cactus setup remote`: deploy templates/cactus-remote-host.yaml in the
    remote profile's account, a role for the instances limited to Systems
    Manager, dedicated to cactus (what the role way trusts), named
    `role_name` (default CactusRemoteHost), allowed to assume `role_names`. Its instance profile is then used when the config
    names none.
    """
    from .deploy import DEFAULT_REMOTE_ROLE, deploy_remote_host

    return deploy_remote_host(aws_session(profile, region), role_names, sleep, role_name=role_name or DEFAULT_REMOTE_ROLE)


def stack_outputs(session: Any) -> dict[str, str]:
    """The outputs of the stack `cactus setup remote` deployed, or {} when there is none."""
    from .deploy import remote_host_outputs

    return remote_host_outputs(session.client("cloudformation"))


SG_TAG = "cactus:remote-sg"


@dataclass
class Resources:
    """What an instance is launched with: the config's, the stack's instance profile, a security group made now."""

    subnet: str
    vpc: str
    instance_profile: dict[str, str]  # {"Name": ...} or {"Arn": ...}
    security_group: str


def security_group_for(ec2: Any, vpc: str) -> str:
    """
    cactus's security group in the VPC, made the first time: no inbound rule,
    out on HTTPS and HTTP (the package archive) only. Kept for later sessions.
    """
    found = ec2.describe_security_groups(Filters=[{"Name": "vpc-id", "Values": [vpc]},
                                                 {"Name": "tag-key", "Values": [SG_TAG]}]).get("SecurityGroups", [])
    if found:
        check_no_inbound(ec2, found[0]["GroupId"])
        return found[0]["GroupId"]
    group = ec2.create_security_group(
        GroupName=f"cactus-remote-{vpc}", VpcId=vpc,
        Description="cactus remote host - no inbound rule; out on HTTPS and HTTP (the Ubuntu archive) only",
        TagSpecifications=[{"ResourceType": "security-group", "Tags": [
            {"Key": SG_TAG, "Value": "1"}, {"Key": REMOTE_TAG, "Value": "security-group"},
            {"Key": "Name", "Value": "cactus-remote"}]}],
    )["GroupId"]
    ec2.revoke_security_group_egress(GroupId=group, IpPermissions=[
        {"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}])
    ec2.authorize_security_group_egress(GroupId=group, IpPermissions=[
        {"IpProtocol": "tcp", "FromPort": port, "ToPort": port, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}
        for port in (443, 80)])
    return group


def check_no_inbound(ec2: Any, group: str) -> None:
    """A security group of the user's: refused if anything can come in (the instance is reached through SSM only)."""
    described = ec2.describe_security_groups(GroupIds=[group])["SecurityGroups"][0]
    if described.get("IpPermissions"):
        raise RemoteError(f"{group} has inbound rules: a remote instance takes nothing in (Session Manager "
                          f"reaches it); leave remote.security_group empty to have cactus make one")


def resources(session: Any, config: Config) -> Resources:
    """
    The subnet (the config's: it must have a way out to the internet), the
    instance profile (the config's, or the one `cactus setup remote`
    deployed) and the security group (the config's, else made now), checked.
    """
    remote = config.remote
    ec2 = session.client("ec2")
    if not remote.subnet:
        raise RemoteError("set remote.subnet: a subnet with a way out to the internet (a NAT gateway), where the "
                          "instance gets a private address only")
    vpc = check_private_subnet(ec2, remote.subnet)
    if remote.instance_profile:
        name = remote.instance_profile
        profile = {"Arn": name} if name.startswith("arn:") else {"Name": name}
    else:
        outputs = stack_outputs(session)
        if not outputs.get("InstanceProfileArn"):
            raise RemoteError("set remote.instance_profile (any instance profile allowed to use Systems Manager, "
                              "such as one with AmazonSSMManagedInstanceCore), or deploy one with cactus setup remote")
        profile = {"Arn": outputs["InstanceProfileArn"]}
    if remote.security_group:
        group = remote.security_group
        check_no_inbound(ec2, group)
    else:
        group = security_group_for(ec2, vpc)
    return Resources(subnet=remote.subnet, vpc=vpc, instance_profile=profile, security_group=group)


def bootstrap_script(max_minutes: int, voice: bool = False) -> str:
    """The instance's user data: packages, the memory-only directory, the hard time limit (and the voice model)."""
    from .sshremote import DEVCONTAINER_CLI
    from .transcribe import bootstrap_lines

    voice_lines = "\n".join(["# Voice messages, transcribed here (transcribe.py).", *bootstrap_lines()]) + "\n" \
        if voice else ""

    return f"""#!/bin/bash
# cactus remote host (remote.py): what the session needs, once, at the first boot.
set -eu
# A failure is said at once to the computer, which waits for {READY_FILE}.
trap 'mkdir -p /var/lib/cactus; touch {FAILED_FILE}' ERR
# The memory-only directory for the session's secrets, made again at every boot.
install -d -o {OS_USER} -g {OS_USER} -m 0700 {SECRETS_ROOT}
echo "d {SECRETS_ROOT} 0700 {OS_USER} {OS_USER} -" > /etc/tmpfiles.d/cactus.conf
# The session's time limit, whatever the session itself does; kept at every boot
# (a spot instance AWS starts again, a fetch), with ten minutes at least.
echo $(( $(date +%s) + {max_minutes} * 60 )) > /etc/cactus-deadline
shutdown -h +{max_minutes} "cactus: the remote session's time limit"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q docker.io git python3-venv nodejs npm ec2-instance-connect
usermod -aG docker {OS_USER}
systemctl enable --now docker
npm install -g --no-fund --no-audit {DEVCONTAINER_CLI}
python3 -m venv /opt/cactus/venv
/opt/cactus/venv/bin/pip install -q 'boto3>=1.28.0' 'pyyaml>=6.0' 'cryptography>=42'
install -d -o {OS_USER} -g {OS_USER} -m 0700 {PACKAGE_DIR} {REMOTE_ROOT}
# At every boot: the containers never reach the instance's metadata service, and the time limit holds.
cat > /usr/local/sbin/cactus-boot <<'BOOT'
#!/bin/bash
iptables -C DOCKER-USER -d 169.254.169.254 -j DROP 2>/dev/null || iptables -I DOCKER-USER -d 169.254.169.254 -j DROP
left=$(( ($(cat /etc/cactus-deadline) - $(date +%s)) / 60 ))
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
{voice_lines}mkdir -p /var/lib/cactus
touch {READY_FILE}
"""


def instance_architecture(ec2: Any, instance_type: str) -> str:
    info = ec2.describe_instance_types(InstanceTypes=[instance_type])["InstanceTypes"][0]
    architectures = info["ProcessorInfo"]["SupportedArchitectures"]
    if "x86_64" in architectures:
        return "amd64"
    if "arm64" in architectures:
        return "arm64"
    raise RemoteError(f"{instance_type}: neither x86_64 nor arm64")


def launch_instance(session: Any, config: Config, found: Resources, remote_id: str, ws_hash: str,
                    public_address: bool = False) -> str:
    """
    RunInstances: Ubuntu 24.04, a private address only, IMDSv2 out of the
    containers' reach, an encrypted volume, no key pair. Spot by default, as
    a persistent request whose interruption stops the instance (it can then be
    started again, by AWS or by a fetch) instead of terminating it.
    `public_address` is for tests only, never set by a user's start.
    """
    remote = config.remote
    ec2 = session.client("ec2")
    arch = instance_architecture(ec2, remote.instance_type)
    image = session.client("ssm").get_parameter(Name=AMI_PARAMETER.format(arch=arch))["Parameter"]["Value"]
    root_device = ec2.describe_images(ImageIds=[image])["Images"][0].get("RootDeviceName", "/dev/sda1")
    tags = [{"Key": "Name", "Value": f"cactus-{remote_id}"}, {"Key": REMOTE_TAG, "Value": remote_id},
            {"Key": "cactus:workspace", "Value": ws_hash}]
    spot = {"InstanceMarketOptions": {"MarketType": "spot", "SpotOptions": {
        "SpotInstanceType": "persistent", "InstanceInterruptionBehavior": "stop"}}} if remote.spot else {}
    response = ec2.run_instances(
        ImageId=image, InstanceType=remote.instance_type, MinCount=1, MaxCount=1,
        UserData=bootstrap_script(remote.max_hours * 60, voice=config.channel.enabled and config.channel.voice),
        IamInstanceProfile=found.instance_profile,
        MetadataOptions={"HttpTokens": "required", "HttpPutResponseHopLimit": 1, "HttpEndpoint": "enabled"},
        BlockDeviceMappings=[{"DeviceName": root_device, "Ebs": {"VolumeSize": remote.volume_gb, "VolumeType": "gp3",
                                                                 "Encrypted": True, "DeleteOnTermination": True}}],
        InstanceInitiatedShutdownBehavior="stop",
        # The way out is the subnet's NAT, the way in Session Manager.
        NetworkInterfaces=[{"DeviceIndex": 0, "SubnetId": found.subnet, "Groups": [found.security_group],
                            "AssociatePublicIpAddress": public_address, "Ipv6AddressCount": 0}],
        TagSpecifications=[{"ResourceType": kind, "Tags": tags} for kind in ("instance", "volume", "network-interface")],
        **spot,
    )
    return response["Instances"][0]["InstanceId"]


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
    """
    from botocore.exceptions import ClientError

    request = state.spot_request or (spot_request_of(ec2, state.instance_id) if state.instance_id else None)
    if request:
        try:
            ec2.cancel_spot_instance_requests(SpotInstanceRequestIds=[request])
        except ClientError:
            pass  # gone already


def instance_state(ec2: Any, instance_id: str) -> str:
    reservations = ec2.describe_instances(InstanceIds=[instance_id]).get("Reservations", [])
    if not reservations:
        return "terminated"
    return reservations[0]["Instances"][0]["State"]["Name"]


def wait_for(check: Callable[[], bool], timeout: float, what: str, sleep: Callable[[float], None] = time.sleep,
             every: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        sleep(every)
    raise RemoteError(f"{what}: still not done after {int(timeout // 60)} minutes")


def ssm_online(ssm: Any, instance_id: str) -> bool:
    info = ssm.describe_instance_information(
        Filters=[{"Key": "InstanceIds", "Values": [instance_id]}]).get("InstanceInformationList", [])
    return bool(info) and info[0].get("PingStatus") == "Online"


# --- SSH through Session Manager -------------------------------------------------------


def check_tools() -> None:
    missing = [tool for tool in ("ssh", "ssh-keygen", "git", "aws", "session-manager-plugin") if not shutil.which(tool)]
    if missing:
        raise RemoteError(f"remote sessions need {', '.join(missing)} on this computer (the Session Manager plugin: "
                          f"https://docs.aws.amazon.com/systems-manager/latest/userguide/"
                          f"session-manager-working-with-install-plugin.html)")


class Connection:
    """ssh and git to the instance: Session Manager underneath, a key valid for 60 seconds at a time."""

    def __init__(self, directory: Path, instance_id: str, profile: str, region: str, session: Any,
                 run: Callable[..., subprocess.CompletedProcess] = subprocess.run):
        if not INSTANCE_ID_PATTERN.match(instance_id) or not PROFILE_PATTERN.match(profile) \
                or not REGION_PATTERN.match(region):
            raise RemoteError("invalid instance id, profile or region")
        self.dir = directory / "ssh"
        self.instance_id, self.profile, self.region = instance_id, profile, region
        self._session = session
        self._run = run
        self.key = self.dir / "key"

    def prepare(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not self.key.exists():
            self._run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"cactus-{self.instance_id}",
                       "-f", str(self.key)], check=True, capture_output=True)
        proxy = (f"aws ssm start-session --target %h --document-name AWS-StartSSHSession "
                 f"--parameters portNumber=%p --profile {self.profile} --region {self.region}")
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

    def _push_key(self) -> None:
        from botocore.exceptions import ClientError

        public = (self.key.with_suffix(".pub")).read_text(encoding="utf-8").strip()
        try:
            self._session.client("ec2-instance-connect").send_ssh_public_key(
                InstanceId=self.instance_id, InstanceOSUser=OS_USER, SSHPublicKey=public)
        except ClientError as e:
            raise InstanceUnreachable(f"{self.instance_id} cannot be reached ({e.response['Error']['Code']})") from e

    def ssh(self, command: str, stdin: Optional[bytes] = None, timeout: float = 600,
            check: bool = True) -> subprocess.CompletedProcess:
        self._push_key()
        result = self._run(["ssh", "-F", str(self.config_file), self.instance_id, command], input=stdin,
                           capture_output=True, timeout=timeout)
        if check and result.returncode != 0:
            detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()[-600:]
            raise RemoteError(f"on the instance: {command.split()[0]} failed: {detail}")
        return result

    def git_env(self) -> dict[str, str]:
        self._push_key()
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
    absolute or parent paths, a size cap. Returns the number of files.
    """
    count, total = 0, 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar:
            name = member.name
            parts = Path(name).parts
            if name.startswith("/") or ".." in parts or not parts or parts[0] != top:
                continue
            target = destination.joinpath(*parts)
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
            if target.is_symlink():
                target.unlink()
            _write_bytes(target, source.read())
            count += 1
    return count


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
    For the profiles of a session that works in the account that runs its
    instance: no way into the instance, whatever the session's policy allows.
    Systems Manager can run a command on an instance in many ways that are
    authorized against something else than the instance (an automation, an
    association, a maintenance window), so its ways in are denied in the whole
    account, as is Instance Connect. Every EC2 action on the instance, its
    volume, its network interface and its security group is denied by their
    tag, and the tags themselves cannot be added or removed.
    """
    return [
        {"Sid": "CactusRemoteNoRunAnywhere", "Effect": "Deny", "Resource": "*", "Action": [
            "ssm:SendCommand", "ssm:StartSession", "ssm:ResumeSession", "ssm:Start*Execution", "ssm:*Association*",
            "ssm:*MaintenanceWindow*", "ec2-instance-connect:*"]},
        {"Sid": "CactusRemoteHost", "Effect": "Deny", "Action": "ec2:*", "Resource": "*",
         "Condition": {"Null": {f"aws:ResourceTag/{REMOTE_TAG}": "false"}}},
        {"Sid": "CactusRemoteTag", "Effect": "Deny", "Action": ["ec2:CreateTags", "ec2:DeleteTags"], "Resource": "*",
         "Condition": {"ForAnyValue:StringEquals": {"aws:TagKeys": [REMOTE_TAG, SG_TAG]}}},
    ]


def export_credentials(profile: str, hours: int, session_factory: Optional[Callable[..., Any]] = None) -> dict[str, Any]:
    """
    Temporary credentials of a profile, as credential_process prints them.
    A profile with long-term keys (an IAM user) is never sent as such: a
    session token of those keys goes instead, for the session's hours.
    """
    if session_factory is None:
        import boto3
        session_factory = boto3.Session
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
    which share the instance's account, and, the role way, the account each
    session works in and the user it is for.
    """
    if session_factory is None:
        import boto3
        session_factory = boto3.Session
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


def remote_config(config: Config, profiles: list[str], bundle: Bundle, remote_id: str) -> Config:
    """
    The session's config as the instance uses it: the profiles already
    expanded, the computer's file paths replaced by the copies sent, and what
    belongs to the computer (the editor, the automatic scan, the Athena
    reporting, the clone mode, the analysis on Bedrock) left out.
    """
    from copy import deepcopy

    from .gitaccess import host_identity

    if config.no_role:
        raise RemoteError("a remote session assumes the cactus role in each account: no_role and /n are not "
                          "supported remotely")
    remote = deepcopy(config)
    remote.profiles = list(profiles)
    remote.agent_cli = True  # the agent runs from its CLI
    remote.ide = "vscode"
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
    remote.logging_account = type(remote.logging_account)()
    remote.orgs_dir = Path(REMOTE_HOME) / ".cactus" / "orgs"
    if config.git.host_config:
        bundle.notes.append("git.host_config is not carried to the instance")

    files_dir = f"{REMOTE_ROOT}/{remote_id}/files"
    secrets_dir = f"{SECRETS_ROOT}/{remote_id}"
    counter = iter(range(1, 10_000))

    def ship(path: Path, secret: bool) -> Path:
        source = Path(path).expanduser()
        if not source.is_file():
            raise RemoteError(f"{source}: not found; it is needed on the instance")
        name = f"{next(counter):03d}-{source.name}"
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
    for credential in remote.git.credentials:
        credential.token_file = ship(credential.token_file, secret=True)
    if remote.git.ssh_key:
        remote.git.ssh_key = ship(remote.git.ssh_key, secret=True)
    return remote


def prepare_bundle(config: Config, layout: Layout, workspace: Path, ws_hash: str, remote_id: str, task: str,
                   options: dict[str, Any], profiles: list[str], staging: Path,
                   full_config: Optional[dict[str, Any]] = None, instance_account: Optional[str] = None,
                   identities: Optional[dict[str, tuple[str, str]]] = None,
                   handoff: Optional["Handoff"] = None) -> Bundle:
    """Everything the instance gets, in two staging directories."""
    from .agents import AUTH_LOGIN
    from .channel import TOTP_SEED_FILE, ChannelError, ChannelStore, provider
    from .session import source_identity_for
    from .login import has_login, refresh_shared_login

    bundle = Bundle(public=staging / "public", secret=staging / "secret")
    for directory in (bundle.public, bundle.secret):
        directory.mkdir(parents=True, mode=0o700)
    remote = config.remote
    secrets_dir = f"{SECRETS_ROOT}/{remote_id}"

    role_way = remote.credentials == "role"
    # The role way sends none of the session profiles' credentials: the instance's role is trusted instead.
    phone_way = remote.credentials == "phone"
    exported = [] if role_way or phone_way else list(profiles)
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
        store = ChannelStore(layout.channel)
        try:
            service = provider(config.channel.type)
        except ChannelError as e:
            raise RemoteError(str(e)) from e
        files = store.files(service)
        if not store.paired(service):
            raise RemoteError(f"channel.type is {service.type} but it is not paired: cactus channel setup")
        if config.channel.totp and TOTP_SEED_FILE not in files:
            raise RemoteError("channel.totp is on but no authenticator was set up: cactus channel setup --totp")
        target = bundle.secret / "channel"
        target.mkdir(mode=0o700)
        for name, path in files.items():
            shutil.copyfile(path, target / name)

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
                refresh_shared_login(source, layout.workspaces, agent)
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
    if phone_way and profiles:
        signin, key = phone_signin(config, layout, profiles, full_config, identities, ends_by)
        _write_bytes(bundle.secret / "signin-key", b64u(key).encode())
    guarded = sorted(p for p, (account, _arn) in identities.items() if account == instance_account)
    if guarded:
        bundle.notes.append(f"{', '.join(guarded)}: in the account that runs the instance; the session policy "
                            f"denies every way into the instance (by its tag {REMOTE_TAG})")
    session_config = remote_config(config, profiles, bundle, remote_id)
    bundle.data = {
        "version": 1,
        "id": remote_id,
        "root": f"{REMOTE_ROOT}/{remote_id}",
        "secrets": secrets_dir,
        "workspace_name": workspace.name,
        "agent": agent_name,
        "task": task,
        "config": encode(session_config),
        "options": {**options, "remote": remote_id},
        "profiles": list(dict.fromkeys([*profiles, *exported])),
        "credentials": remote.credentials,
        # The role way: the account of each session profile and the user it is for (the source identity),
        # which the instance's role cannot tell.
        "role_accounts": {p: a for p, (a, _arn) in identities.items()} if role_way else {},
        "role_identities": {p: source_identity_for(arn) for p, (_a, arn) in identities.items()} if role_way else {},
        # Signed in from the phone: the companion's link for this session, and what the sign-in must give.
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
        "agent_permissions": remote.agent_permissions,
    }
    if handoff:
        for rel, content in handoff.files:
            target = bundle.public / "handoff" / rel
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            _write_bytes(target, content)
    atomic_write(bundle.public / "bundle.json", json.dumps(bundle.data, indent=2) + "\n", 0o600)
    return bundle


def phone_signin(config: Config, layout: Layout, profiles: list[str], full_config: dict[str, Any],
                 identities: dict[str, tuple[str, str]], ends_by: datetime) -> tuple[dict[str, Any], bytes]:
    """
    `remote.credentials: phone`: the session's request to the companion (a
    link only the paired companion accepts, until the session's end) and the
    key its reply is sealed with, which only this instance gets. Every
    profile signs in with the same IAM Identity Center, one the companion was
    paired for.
    """
    from .companion import Pairing, request_link, request_payload, session_key, sso_of

    pairing = Pairing.load(layout.channel)
    if pairing is None or not config.channel.companion:
        raise RemoteError("remote.credentials: phone needs the companion: set channel.companion and pair it "
                          "(cactus channel companion, or Settings › Phone)")
    signs_in: dict[str, dict[str, str]] = {}
    for profile in profiles:
        found = sso_of(full_config, profile)
        if found is None:
            raise RemoteError(f"profile {profile} does not sign in with IAM Identity Center: a sign-in from the "
                              f"phone cannot give it credentials (remote.credentials: user or role)")
        signs_in[profile] = found
    used = {(s["start_url"], s["region"]) for s in signs_in.values()}
    if len(used) != 1:
        raise RemoteError("a remote session signed in from the phone uses one IAM Identity Center; these profiles "
                          f"use {len(used)}")
    portal = used.pop()
    if portal not in pairing.portals:
        raise RemoteError(f"the companion was paired before {portal[0]} was in your AWS config: pair it again "
                          f"(cactus channel companion)")
    nonce = secrets.token_bytes(16)
    payload = request_payload(pairing.key, nonce, ends_by, pairing.portals.index(portal))
    data = {"link": request_link(config.channel.companion, payload), "nonce": b64u(nonce),
            "start_url": portal[0], "region": portal[1],
            "profiles": {p: {"account": s["account"], "role": s["role"]} for p, s in signs_in.items()},
            "identities": {p: arn for p, (_a, arn) in identities.items() if p in signs_in}}
    return data, session_key(pairing.key, nonce)


# --- start, fetch, destroy -------------------------------------------------------------

Say = Callable[[str], None]


def confirm(question: str, prompt_input: Callable[[str], str], default: bool) -> bool:
    try:
        answer = prompt_input(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    except EOFError:
        return default
    return default if not answer else answer in ("y", "yes")


def describe_folder(snapshot: Any) -> list[str]:
    lines = [f"{snapshot.files} files, {snapshot.total_bytes / 1024 / 1024:.1f} MB"]
    if snapshot.secrets:
        lines.append(f"Left out, they look like secrets: {', '.join(snapshot.secrets[:12])}"
                     + (f" and {len(snapshot.secrets) - 12} more" if len(snapshot.secrets) > 12 else ""))
    if snapshot.too_large:
        lines.append(f"Left out, over 50 MB: {', '.join(snapshot.too_large[:8])}")
    if snapshot.nested_repos:
        lines.append(f"Left out, repositories of their own: {', '.join(snapshot.nested_repos[:8])}")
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


def plan(config: Config, layout: Layout, workspace: Path) -> Plan:
    """The checks a remote start makes, and what it would send (the folder's files, minus what is left out)."""
    from .devcontainer import workspace_hash
    from .policies import PolicyError, expand_profiles, select_spec
    from .shadow import WARN_TOTAL_BYTES, ShadowRepo, is_git_repository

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
    if remote.credentials == "phone" and not config.no_aws:
        from .companion import Pairing
        if not config.channel.enabled or not config.channel.companion or Pairing.load(layout.channel) is None:
            raise RemoteError("remote.credentials: phone signs in from the Telegram companion: set channel.type, "
                              "channel.companion, and pair it (cactus channel companion, or Settings › Phone)")
    if config.channel.enabled:
        busy = [s for s in list_states(layout) if s.status in OPEN_STATUSES and s.channel]
        if busy:
            raise RemoteError(f"remote session {busy[0].id} still has the channel (one reader per bot): bring it "
                              f"back first (cactus stop {busy[0].workspace})")
    check_tools()
    ws_hash = workspace_hash(str(workspace))
    lines = [f"Instances: profile {remote.profile}, {remote.instance_type}{' spot' if remote.spot else ''}, private "
             f"address only, at most "
             f"{remote.max_hours} h, stops after {remote.idle_minutes} min without new input",
             f"Agent: {native.title if native else config.agents[0]} "
             f"({'every tool' if remote.agent_permissions == 'all' else 'file edits'} without asking, inside the "
             f"container)" + (", experimental: its tool calls are not recorded" if native else ""),
             f"Channel: {config.channel.type or 'none: the agent works alone'}",
             "AWS credentials: " + {"role": "the instances' role, trusted by the cactus role of each account (no end)",
                                    "phone": "a sign-in from your phone, in the companion, when the session asks; "
                                             "renewed while it lasts, logged out at the end"}.get(
                                        remote.credentials, "yours, temporary, until your profiles' sessions end"),
             f"Who can reach it: anyone allowed Session Manager, EC2 Instance Connect or its volume in the account of "
             f"{remote.profile} can read what it holds while it runs ("
             + {"phone": "your sign-in, good for every account of your Identity Center",
                "role": "the sessions of the cactus role"}.get(remote.credentials, "your temporary credentials")
             + ", your folder, the agent's login): use an account only you can reach"]
    for profile in profiles:
        spec = select_spec(profile, config.policies)
        inline = f", inline {spec.inline_file}" if spec.inline_file else ""
        lines.append(f"Profile {profile}: {', '.join(spec.managed) or 'no managed policy'}{inline}")
    shadow = ShadowRepo(layout.shadow_repo(ws_hash), workspace)
    shadow.ensure()
    _tree, snapshot = shadow._tree_of_folder(workspace)
    folder = describe_folder(snapshot)
    if snapshot.total_bytes > WARN_TOTAL_BYTES:
        folder.append("That is a lot to send; a .gitignore in the folder leaves out what the agent does not need.")
    return Plan(remote_id=new_remote_id(), workspace=workspace, ws_hash=ws_hash, profiles=profiles, lines=lines,
                folder=folder, git=is_git_repository(workspace), snapshot=snapshot, agent=agent)


def launch(config: Config, layout: Layout, workspace: Path, task: str, options: dict[str, Any],
           confirm_send: Callable[[Plan], bool], say: Say = print, handoff: Optional[Handoff] = None,
           remote_id: Optional[str] = None, public_address: bool = False) -> RemoteState:
    """
    `cactus start --remote`, and the Web UI's: everything up to a running
    session on the instance. `confirm_send` sees the plan before anything
    leaves; `handoff` continues a local session's conversation there.
    """
    from .shadow import ShadowRepo

    remote = config.remote
    the_plan = plan(config, layout, workspace)
    if remote_id:
        the_plan.remote_id = remote_id
    remote_id, ws_hash, profiles = the_plan.remote_id, the_plan.ws_hash, the_plan.profiles
    say(f"Remote session {remote_id}: {workspace}")
    for line in the_plan.lines:
        say(f"  {line}")
    shadow = ShadowRepo(layout.shadow_repo(ws_hash), workspace)
    say(("The folder goes as it is now, uncommitted changes included, through a shadow repository "
         f"({shadow.git_dir}); your repository is not touched.") if the_plan.git else
        ("Remote sessions move files with git, and this folder is not a git repository: cactus keeps a shadow "
         f"repository for it in {shadow.git_dir}, and the folder itself gets no .git."))
    for line in the_plan.folder:
        say(f"  {line}")
    if handoff:
        say(f"  The agent's conversation goes too: it carries on from where it was ({handoff.thread_id}).")
    if not confirm_send(the_plan):
        raise RemoteError("aborted by the user")
    snapshot = shadow.snapshot(f"refs/cactus/snapshot/{remote_id}", f"cactus: {remote_id}, the folder at the start")

    state = RemoteState(id=remote_id, workspace=str(workspace), ws_hash=ws_hash, profile=remote.profile,
                        region="", snapshot=snapshot.commit, task=task[:200], channel=config.channel.enabled)
    state.save(layout)
    staging = Path(tempfile.mkdtemp(prefix="cactus-remote-"))
    try:
        session = aws_session(remote.profile, remote.region)
        state.region = session.region_name
        found = resources(session, config)
        instance_account = session.client("sts").get_caller_identity()["Account"]
        identities = profile_identities(profiles)
        bundle = prepare_bundle(config, layout, workspace, ws_hash, remote_id, task, options, profiles, staging,
                                instance_account=instance_account, identities=identities, handoff=handoff)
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
        state.instance_id = launch_instance(session, config, found, remote_id, ws_hash,
                                            public_address=public_address)
        state.launched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        state.save(layout)
        say(f"  {state.instance_id}: waiting for it to boot and register with Session Manager...")
        ec2, ssm = session.client("ec2"), session.client("ssm")
        state.spot_request = spot_request_of(ec2, state.instance_id) if remote.spot else None
        state.save(layout)
        wait_for(lambda: instance_state(ec2, state.instance_id) == "running", BOOT_TIMEOUT, "the instance's start")
        wait_for(lambda: ssm_online(ssm, state.instance_id), BOOT_TIMEOUT, "Session Manager registration")
        connection = Connection(layout.remote_dir(remote_id), state.instance_id, state.profile, state.region, session)
        connection.prepare()
        say("  Installing what the session needs (Docker, git, the Dev Containers CLI)...")
        wait_for(lambda: instance_ready(connection), BOOT_TIMEOUT,
                 "the instance's setup (its /var/log/cloud-init-output.log says why)")
        say("  Sending cactus, the session and the folder...")
        upload(connection, package_tarball(), f"{PACKAGE_DIR}/cactus")
        upload(connection, tar_directory(bundle.public), f"{REMOTE_ROOT}/{remote_id}")
        upload(connection, tar_directory(bundle.secret), f"{SECRETS_ROOT}/{remote_id}")
        repo = f"{REMOTE_ROOT}/{remote_id}/repo.git"
        connection.ssh(f"git init -q --bare {shlex.quote(repo)}")
        shadow.git("push", "-q", connection.url(repo), f"refs/cactus/snapshot/{remote_id}:refs/heads/{SNAPSHOT_BRANCH}",
                   extra_env=connection.git_env())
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
        say(f"Remote session {remote_id} is running. You can close this computer"
            + (f": the agent's replies come on {config.channel.type}, and you answer there." if config.channel.enabled
               else "; the agent works alone (no channel), and its requests are refused."))
        say(f"Back here: cactus stop {workspace}")
        return state
    except BaseException as e:
        interrupted = isinstance(e, KeyboardInterrupt)
        state.error = "interrupted on the computer" if interrupted else str(e)[:500]
        if state.instance_id is None:
            state.status = STATUS_FAILED
        state.save(layout)
        if state.instance_id:
            what = "goes on by itself" if interrupted and state.status == STATUS_LAUNCHED else "is left as it is"
            say(f"The instance {state.instance_id} {what}: cactus stop {workspace} "
                f"(or cactus stop --discard {remote_id})")
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def instance_ready(connection: Connection) -> bool:
    """The first boot's setup done; a RemoteError with the end of its log when it failed."""
    result = connection.ssh(f"test -f {READY_FILE} && echo ready || (test -f {FAILED_FILE} && "
                            f"sudo -n tail -n 15 /var/log/cloud-init-output.log && echo failed)", check=False)
    out = result.stdout.decode("utf-8", errors="replace").strip()
    if out.endswith("failed"):
        raise RemoteError("the instance's setup failed:\n" + out[:-len("failed")].rstrip()[-1500:])
    return out.endswith("ready")


def remote_status(connection: Connection, remote_id: str) -> dict[str, Any]:
    result = connection.ssh(f"cat {REMOTE_ROOT}/{remote_id}/state.json", check=False, timeout=120)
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


def retrieve(layout: Layout, remote_id: str, stop_running: bool, say: Say = print) -> Retrieved:
    """
    The instance started again if it stopped, the session stopped if asked
    (StillRunning otherwise), its records copied into this computer's
    sessions, and its result fetched into the shadow repository. The folder
    is not touched: `apply_result` does that.
    """
    from .shadow import ShadowRepo

    state = load_state(layout, remote_id)
    if state.status == STATUS_DESTROYED or not state.instance_id:
        raise RemoteError(f"remote session {remote_id} has no instance any more")
    check_tools()
    session = aws_session(state.profile, state.region)
    ec2, ssm = session.client("ec2"), session.client("ssm")
    current = instance_state(ec2, state.instance_id)
    if current in ("terminated", "shutting-down"):
        cancel_spot_request(ec2, state)
        state.status = STATUS_DESTROYED
        state.save(layout)
        raise RemoteError(f"{state.instance_id} was terminated: its work is gone")
    if current in ("stopping", "stopped"):
        say(f"Starting {state.instance_id} again (it stopped when the session ended)...")
        wait_for(lambda: instance_state(ec2, state.instance_id) == "stopped", STOP_TIMEOUT, "the instance's stop")
        ec2.start_instances(InstanceIds=[state.instance_id])
    wait_for(lambda: instance_state(ec2, state.instance_id) == "running", BOOT_TIMEOUT, "the instance's start")
    wait_for(lambda: ssm_online(ssm, state.instance_id), BOOT_TIMEOUT, "Session Manager registration")
    connection = Connection(layout.remote_dir(remote_id), state.instance_id, state.profile, state.region, session)
    connection.prepare()
    connection.ssh("sudo -n shutdown -h +60 'cactus: fetch time limit'", check=False)

    status = remote_status(connection, remote_id)
    if status.get("status") not in ("ended", "failed"):
        alive = connection.ssh(f"systemctl is-active --quiet cactus-{remote_id}", check=False).returncode == 0
        if not alive:
            # Its process is gone (a reboot, a spot interruption, a crash): its end is made now.
            say("The session's process stopped before its end: finishing it...")
            connection.ssh(f"PYTHONPATH={PACKAGE_DIR} {PYTHON} -m cactus.remotehost finalize "
                           f"{REMOTE_ROOT}/{remote_id}/bundle.json", check=False, timeout=STOP_TIMEOUT)
            status = remote_status(connection, remote_id)
        elif not stop_running:
            raise StillRunning(f"the session is still {status.get('status', 'starting')} on the instance")
        else:
            say("Stopping the session on the instance...")
            connection.ssh(f"touch {REMOTE_ROOT}/{remote_id}/stop")
            status = wait_remote_status(connection, remote_id, ("ended", "failed"), STOP_TIMEOUT)
    found = Retrieved(status=str(status.get("status")), reason=str(status.get("reason") or status.get("error") or ""),
                      left_out=[str(p) for p in (status.get("left_out") or [])][:50])
    say(f"Session on the instance: {found.status} ({found.reason or '-'})")
    if found.status == "failed":
        log = connection.ssh(f"tail -n 30 {REMOTE_ROOT}/{remote_id}/host.log", check=False, timeout=120)
        found.log_tail = log.stdout.decode("utf-8", errors="replace").rstrip()

    session_id = status.get("session_id")
    if isinstance(session_id, str) and re.match(r"^[0-9A-Za-z_-]{1,64}$", session_id):
        records = connection.ssh(f"tar -C {REMOTE_HOME}/.cactus/sessions -czf - {shlex.quote(session_id)}",
                                 check=False, timeout=900)
        if records.returncode == 0:
            count = extract_records(records.stdout, layout.sessions, session_id)
            state.session_id = found.session_id = session_id
            say(f"Session records: {count} files in {layout.sessions / session_id} (cactus scan {session_id})")

    result = status.get("result")
    if isinstance(result, str) and re.match(r"^[0-9a-f]{40}$", result):
        shadow = ShadowRepo(layout.shadow_repo(state.ws_hash), Path(state.workspace))
        found.ref = f"refs/cactus/result/{remote_id}"
        shadow.git("fetch", "-q", connection.url(f"{REMOTE_ROOT}/{remote_id}/repo.git"),
                   f"+refs/heads/{RESULT_BRANCH}:{found.ref}", extra_env=connection.git_env())
        found.changes = shadow.changes(state.snapshot, found.ref)
        if found.changes:
            found.stat = shadow.stat(state.snapshot, found.ref).rstrip()
            found.symlinks = shadow.symlinks(found.ref, [p for s, p in found.changes if s != "D"])
    state.status = STATUS_FETCHED
    state.fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state.save(layout)
    return found


def apply_result(layout: Layout, remote_id: str) -> Any:
    """The result fetched by `retrieve` into the folder, or to a new folder next to it (shadow.py)."""
    from .shadow import ShadowRepo

    state = load_state(layout, remote_id)
    shadow = ShadowRepo(layout.shadow_repo(state.ws_hash), Path(state.workspace))
    ref = f"refs/cactus/result/{remote_id}"
    elsewhere = Path(state.workspace).parent / f"{Path(state.workspace).name}.cactus-{remote_id}"
    return shadow.apply(state.snapshot, ref, elsewhere)


def fetch(layout: Layout, remote_id: str, assume_yes: bool, prompt_input: Callable[[str], str] = input,
          say: Say = print) -> RemoteState:
    """`cactus stop` of a remote session: the work and the records back, then the instance terminated (each asked first)."""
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
    if found.ref is None:
        say("The instance has no result to bring back (the session did not get as far as the end).")
    elif not found.changes:
        say("The agent changed no file.")
    else:
        say(f"\nThe agent's changes ({len(found.changes)} files):\n{found.stat}")
        if found.symlinks:
            say(f"  Symbolic links among them: {', '.join(found.symlinks[:10])}")
        if found.left_out:
            say(f"  Not brought back, they look like secrets or are too large: {', '.join(found.left_out[:10])}")
        if assume_yes or confirm(f"Apply them to {state.workspace}?", prompt_input, True):
            outcome = apply_result(layout, remote_id)
            if outcome.elsewhere:
                say(f"You changed some of the same files since the start ({', '.join(outcome.conflicts[:8])}): "
                    f"the whole result is in {outcome.elsewhere}, and your folder is untouched.")
            else:
                say(f"Applied: {len(outcome.written)} written, {len(outcome.deleted)} deleted.")
        else:
            say(f"Not applied. It stays in {layout.shadow_repo(state.ws_hash)} as {found.ref}.")
    if assume_yes or confirm(f"Terminate the instance {state.instance_id} now?", prompt_input, True):
        destroy(layout, remote_id, say=say)
    else:
        say(f"It stops by itself within the hour. Later: cactus stop --discard {remote_id}")
    return load_state(layout, remote_id)


def destroy(layout: Layout, remote_id: str, session: Any = None, say: Say = print) -> None:
    """Terminate the instance (its volume goes with it), its spot request, and forget the session's key."""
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
    shutil.rmtree(layout.remote_dir(remote_id) / "ssh", ignore_errors=True)
    state.status = STATUS_DESTROYED
    state.destroyed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state.save(layout)
