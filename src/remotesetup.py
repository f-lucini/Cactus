"""
Setting up the instances' account for remote sessions, once (Settings ›
Remote › Set up, `cactus setup remote --prepare`): what the first start
would otherwise make or the user would have to bring.

What it makes, in the account and region of `remote.profile`:

- **A network of cactus's**, only when asked (an advanced option: by default
  Set up makes no network, and the user's `remote.subnet` is used): a VPC
  with one subnet in a zone that offers the instance type, either public (an
  internet gateway, the instance gets a public address while it runs: no NAT
  to pay) or private (the instance's way out a NAT gateway in a public subnet
  beside it). Free, kept; its subnet and `public_subnet` are then written to
  the settings.
- **The security group and the VPC's EC2 Instance Connect Endpoint**
  (remote.py): free, kept.
- **The companion's page**, when the mobile sign-in is on (`remote.mobile_signin`,
  preselected then): a private S3 bucket behind CloudFront (deploy.py), kept;
  the pairing makes it too when Set up did not.
- **What costs, only when the user ticks it** (unticked by default):
  - the NAT gateway of a private network, kept; otherwise made at each
    start and deleted once no session of this computer needs it (its work
    brought back, or the instance terminated);
  - the disk key, kept (diskkey.py); otherwise each session gets a key of
    its own, scheduled for deletion with its instance;
  - an image (AMI) with the packages, the Dev Containers CLI and the tools
    images of the agents chosen already in it, so a start skips the
    installs and the image build; otherwise every instance does them.

The image holds no folder, credential, key or login: it is built on an
instance of its own that never gets any, which is then cleaned (cactus's
files, its SSH key and host keys, cloud-init's state, the machine id) and
imaged. A session's instance still gets everything per session: its user
data (its own key, the checks that nothing else lets anyone in), the
package, the folder and the secrets. Its snapshot is encrypted with the
account's EBS key, since it holds nothing secret and must outlive any
session's key; a session's own disk is encrypted again with its key at
launch.

What exists is remembered on this computer (~/.cactus/remote/setup.json, by
profile and region) and carries the `cactus:remote` tag, which Clean up
(remote.py) finds. Nothing here starts on its own: the user chooses, sees
the costs, then confirms.
"""

import hashlib
import json
import re
import secrets
import shlex
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional

from .config import Config, Layout
from .credentials import atomic_write

NETWORK_CIDR = "10.77.0.0/16"
PUBLIC_CIDR = "10.77.0.0/24"
PRIVATE_CIDR = "10.77.1.0/24"
IMAGE_MARKER = "/etc/cactus-image"  # on an instance started from cactus's image: the installs are done
BUILD_MINUTES = 90  # the builder's own time limit, whatever happens on this computer
IMAGE_TIMEOUT = 45 * 60
NAT_TIMEOUT = 15 * 60
BUILDER_VOLUME_GB = 20  # remote.volume_gb is at least this
NATIVE = "editor"  # the image of an editor's own CLI (Kiro, Cursor): no agent CLI in it
AGENT_NAME = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
TOOL_NAME = re.compile(r"^-?[a-z0-9][a-z0-9.+-]{0,62}$")
NETWORKS = ("public", "private")

Say = Callable[[str], None]


class SetupError(Exception):
    """The account could not be set up; the message says what to do."""


# --- what this computer remembers ---------------------------------------------------


def record_file(layout: Layout) -> Path:
    return layout.remote / "setup.json"


def _key(profile: str, region: str) -> str:
    return f"{profile}/{region}"


def load_record(layout: Layout, profile: str, region: str) -> dict[str, Any]:
    """What Set up made for this profile and region (empty: nothing)."""
    path = record_file(layout)
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    found = data.get(_key(profile, region)) if isinstance(data, dict) else None
    return found if isinstance(found, dict) else {}


def save_record(layout: Layout, profile: str, region: str, record: dict[str, Any]) -> None:
    path = record_file(layout)
    data: dict[str, Any] = {}
    if path.is_file() and not path.is_symlink():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    if record:
        data[_key(profile, region)] = record
    else:
        data.pop(_key(profile, region), None)
    layout.ensure_dirs(layout.remote)
    atomic_write(path, json.dumps(data, indent=2) + "\n", 0o600)


def _tags(kind: str, value: str, name: str = "cactus-remote") -> list[dict[str, Any]]:
    from .remote import REMOTE_TAG

    return [{"ResourceType": kind, "Tags": [{"Key": REMOTE_TAG, "Value": value}, {"Key": "Name", "Value": name}]}]


# --- the network ----------------------------------------------------------------------


def zone_for(ec2: Any, instance_type: str) -> str:
    """An availability zone of the region that offers the instance type (the first, by name)."""
    zones = sorted(o["Location"] for o in ec2.describe_instance_type_offerings(
        LocationType="availability-zone",
        Filters=[{"Name": "instance-type", "Values": [instance_type]}]).get("InstanceTypeOfferings", []))
    if not zones:
        raise SetupError(f"no availability zone of this region offers {instance_type}: choose another "
                         f"remote.instance_type")
    return zones[0]


def make_network(ec2: Any, kind: str, instance_type: str, say: Say) -> dict[str, Any]:
    """
    A VPC of cactus's: an internet gateway and a public subnet; for `private`,
    a second subnet whose route table gets the NAT's route when there is one
    (`nat_up`). Nothing in it costs. Returns what was made.
    """
    if kind not in NETWORKS:
        raise SetupError(f"the network is public or private, not {kind!r}")
    zone = zone_for(ec2, instance_type)
    say(f"  Making a VPC for the instances ({NETWORK_CIDR}, {kind}, in {zone}): free...")
    vpc = ec2.create_vpc(CidrBlock=NETWORK_CIDR, TagSpecifications=_tags("vpc", "network"))["Vpc"]["VpcId"]
    made: dict[str, Any] = {"kind": kind, "vpc": vpc, "zone": zone}
    ec2.get_waiter("vpc_available").wait(VpcIds=[vpc])
    made["igw"] = ec2.create_internet_gateway(TagSpecifications=_tags("internet-gateway", "network"))[
        "InternetGateway"]["InternetGatewayId"]
    ec2.attach_internet_gateway(InternetGatewayId=made["igw"], VpcId=vpc)
    made["public_subnet"] = ec2.create_subnet(VpcId=vpc, CidrBlock=PUBLIC_CIDR, AvailabilityZone=zone,
                                              TagSpecifications=_tags("subnet", "network", "cactus-remote-public"))[
        "Subnet"]["SubnetId"]
    made["public_route_table"] = ec2.create_route_table(VpcId=vpc, TagSpecifications=_tags(
        "route-table", "network", "cactus-remote-public"))["RouteTable"]["RouteTableId"]
    ec2.create_route(RouteTableId=made["public_route_table"], DestinationCidrBlock="0.0.0.0/0", GatewayId=made["igw"])
    ec2.associate_route_table(RouteTableId=made["public_route_table"], SubnetId=made["public_subnet"])
    made["subnet"] = made["public_subnet"]
    if kind == "private":
        made["subnet"] = ec2.create_subnet(VpcId=vpc, CidrBlock=PRIVATE_CIDR, AvailabilityZone=zone,
                                           TagSpecifications=_tags("subnet", "network", "cactus-remote-private"))[
            "Subnet"]["SubnetId"]
        made["private_route_table"] = ec2.create_route_table(VpcId=vpc, TagSpecifications=_tags(
            "route-table", "network", "cactus-remote-private"))["RouteTable"]["RouteTableId"]
        ec2.associate_route_table(RouteTableId=made["private_route_table"], SubnetId=made["subnet"])
    return made


def remove_network(ec2: Any, network: dict[str, Any]) -> None:
    """The VPC `make_network` made, and what is in it (its NAT, endpoint and groups go first: remote.clean_up)."""
    for table in (network.get("private_route_table"), network.get("public_route_table")):
        if not table:
            continue
        found = ec2.describe_route_tables(RouteTableIds=[table]).get("RouteTables", [])
        for association in (found[0].get("Associations", []) if found else []):
            if not association.get("Main") and association.get("RouteTableAssociationId"):
                ec2.disassociate_route_table(AssociationId=association["RouteTableAssociationId"])
    for subnet in dict.fromkeys(s for s in (network.get("subnet"), network.get("public_subnet")) if s):
        ec2.delete_subnet(SubnetId=subnet)
    for table in (network.get("private_route_table"), network.get("public_route_table")):
        if table:
            ec2.delete_route_table(RouteTableId=table)
    if network.get("igw"):
        ec2.detach_internet_gateway(InternetGatewayId=network["igw"], VpcId=network["vpc"])
        ec2.delete_internet_gateway(InternetGatewayId=network["igw"])
    ec2.delete_vpc(VpcId=network["vpc"])


# --- the NAT gateway of a private network ---------------------------------------------


def _live_nat(ec2: Any, network: dict[str, Any]) -> Optional[dict[str, Any]]:
    from .remote import REMOTE_TAG

    found = ec2.describe_nat_gateways(Filters=[
        {"Name": "subnet-id", "Values": [network["public_subnet"]]},
        {"Name": "tag-key", "Values": [REMOTE_TAG]},
        {"Name": "state", "Values": ["pending", "available"]}]).get("NatGateways", [])
    return found[0] if found else None


def nat_up(ec2: Any, network: dict[str, Any], say: Say, keep: bool = False) -> Optional[str]:
    """
    A private network's way out: its NAT gateway (and Elastic IP), made when
    there is none, and the private route table's default route to it. None
    for a public network. Billed by the hour while it exists: `nat_down`.
    """
    if network.get("kind") != "private":
        return None
    nat = _live_nat(ec2, network)
    if nat is None:
        say("  Making the NAT gateway, the private network's way out" + (" (kept)" if keep else
            ": billed while it exists, deleted once no session needs it") + "...")
        allocation = ec2.allocate_address(Domain="vpc", TagSpecifications=_tags("elastic-ip", "nat"))["AllocationId"]
        nat = ec2.create_nat_gateway(SubnetId=network["public_subnet"], AllocationId=allocation,
                                     TagSpecifications=_tags("natgateway", "nat-kept" if keep else "nat"))["NatGateway"]
    nat_id = nat["NatGatewayId"]
    ec2.get_waiter("nat_gateway_available").wait(NatGatewayIds=[nat_id],
                                                 WaiterConfig={"Delay": 15, "MaxAttempts": NAT_TIMEOUT // 15})
    try:
        ec2.replace_route(RouteTableId=network["private_route_table"], DestinationCidrBlock="0.0.0.0/0",
                          NatGatewayId=nat_id)
    except Exception:  # botocore's ClientError: no route yet
        ec2.create_route(RouteTableId=network["private_route_table"], DestinationCidrBlock="0.0.0.0/0",
                         NatGatewayId=nat_id)
    return nat_id


def nat_down(ec2: Any, network: dict[str, Any], say: Say) -> bool:
    """
    The NAT gateway gone, its route and its Elastic IP with it, unless it is
    the kept one. True when one was deleted. The caller makes sure no session
    still needs it.
    """
    from .remote import REMOTE_TAG

    if network.get("kind") != "private":
        return False
    nat = _live_nat(ec2, network)
    if nat is None or any(t.get("Key") == REMOTE_TAG and t.get("Value") == "nat-kept" for t in nat.get("Tags", [])):
        return False
    try:
        ec2.delete_route(RouteTableId=network["private_route_table"], DestinationCidrBlock="0.0.0.0/0")
    except Exception:  # botocore's ClientError: the route is gone already, nothing to undo  # nosec B110
        pass
    ec2.delete_nat_gateway(NatGatewayId=nat["NatGatewayId"])
    say(f"  {nat['NatGatewayId']}: the NAT gateway is being deleted (no session needs it).")
    ec2.get_waiter("nat_gateway_deleted").wait(NatGatewayIds=[nat["NatGatewayId"]],
                                               WaiterConfig={"Delay": 15, "MaxAttempts": NAT_TIMEOUT // 15})
    for address in nat.get("NatGatewayAddresses", []):
        if address.get("AllocationId"):
            ec2.release_address(AllocationId=address["AllocationId"])
    return True


# --- the image ------------------------------------------------------------------------


def image_sets(agents: list[str]) -> list[list[str]]:
    """
    The tools images an instance may need, one per agent a remote session can
    run (remote.py runs one: Claude Code's or Codex's CLI), and the editor's
    own CLI's (no agent CLI in its image).
    """
    from .remote import REMOTE_AGENTS

    sets = [[a] for a in agents if a in REMOTE_AGENTS]
    return sets + ([[]] if NATIVE in agents else [])


def build_images_on_instance(spec: dict[str, Any]) -> int:
    """
    On the builder (`python -m cactus.remotehost build-images`): the tools
    images of `spec` and the egress proxy's, as a remote session asks for
    them, so its start finds them ready.
    """
    from . import egress
    from .agents import AGENTS
    from .devcontainer import devcontainer_image, ensure_devcontainer_image, image_exists

    tools = [t for t in spec.get("tools") or [] if isinstance(t, str) and TOOL_NAME.match(t)]
    failed = []
    for names in spec.get("sets") or []:
        agents = [AGENTS[n] for n in names if n in AGENTS]
        image = devcontainer_image(True, tools, agents)
        _built, note = ensure_devcontainer_image(image, True, tools, agents)
        print(note, flush=True)
        if not image_exists(image):
            failed.append(image)
    egress.ensure_image()
    if failed:
        print(f"Not built: {', '.join(failed)}", flush=True)
        return 1
    return 0


# Run on the builder before it is imaged: nothing of the build's, nor anything an instance must make for itself.
# A step that fails stops it before the power-off: the builder is then not imaged (the wait for its stop fails, and
# it is terminated).
CLEAN_SCRIPT = f"""set -eu
shutdown -c 2>/dev/null || true
systemctl disable cactus-boot.service 2>/dev/null || true
rm -f /etc/systemd/system/cactus-boot.service /usr/local/sbin/cactus-boot /etc/cactus-deadline
rm -rf /var/lib/cactus /opt/cactus/lib/* /home/admin/cactus-remote /home/admin/.cactus /home/admin/.ssh /root/.ssh
rm -f /etc/ssh/ssh_host_*
touch {IMAGE_MARKER}
cloud-init clean --logs --machine-id --seed
journalctl --rotate >/dev/null 2>&1 || true
journalctl --vacuum-time=1s >/dev/null 2>&1 || true
rm -rf /tmp/* /var/tmp/*
sync
systemctl poweroff --no-block
"""


def rm_default_base() -> str:
    from .remote import DEFAULT_BASE
    return DEFAULT_BASE


def build_image(session: Any, layout: Layout, config: Config, network: Optional[dict[str, Any]], agents: list[str],
                tools: list[str], say: Say, sleep: Callable[[float], None] = time.sleep,
                base: str = "debian-13") -> dict[str, Any]:
    """
    The image (AMI): an instance of its own, never given anything of the
    user's, installs what a session needs and builds the tools images, is
    cleaned, stopped and imaged, then terminated. Returns what the image
    holds, for the record.
    """
    from . import remote as rm
    from .devcontainer import dockerfile_digest

    ec2 = session.client("ec2")
    resources = network_resources(session, config, network, say)
    sets = image_sets(agents)
    if not sets:
        raise SetupError("choose at least one agent (or the editor's own CLI) for the image")
    workdir = layout.remote / "image-build"
    if workdir.exists():
        import shutil
        shutil.rmtree(workdir)
    public_key = rm.session_key(workdir)
    arch = rm.instance_architecture(ec2, config.remote.instance_type)
    if base in rm.AMI_PARAMETERS:
        base = rm.debian_image(session, base, arch)
    else:  # a template's image of the account's own, checked as a start checks it
        base = rm.base_image(session, {}, arch, SimpleNamespace(name="", base=base), say) or ""
    root_device = ec2.describe_images(ImageIds=[base])["Images"][0].get("RootDeviceName", "/dev/sda1")
    private = bool(network) and network.get("kind") == "private"
    if private:
        nat_up(ec2, network, say, keep=bool(network.get("nat_kept")))
    instance = None
    try:
        say(f"  Starting the instance that builds the image ({config.remote.instance_type}, on demand: about "
            f"{BUILD_MINUTES // 3} minutes, then terminated)...")
        instance = ec2.run_instances(
            ImageId=base, InstanceType=config.remote.instance_type, MinCount=1, MaxCount=1,
            UserData=rm.bootstrap_script(BUILD_MINUTES, public_key=public_key, ssh_from=resources.ssh_from,
                                         for_image=True),
            MetadataOptions={"HttpTokens": "required", "HttpPutResponseHopLimit": 1, "HttpEndpoint": "enabled"},
            BlockDeviceMappings=[{"DeviceName": root_device, "Ebs": {
                "VolumeSize": BUILDER_VOLUME_GB, "VolumeType": "gp3", "Encrypted": True, "DeleteOnTermination": True}}],
            InstanceInitiatedShutdownBehavior="stop",
            NetworkInterfaces=[{"DeviceIndex": 0, "SubnetId": resources.subnet, "Groups": [resources.security_group],
                                "AssociatePublicIpAddress": bool(resources.ssh_from), "Ipv6AddressCount": 0}],
            TagSpecifications=[{"ResourceType": kind, "Tags": [{"Key": rm.REMOTE_TAG, "Value": "image-builder"},
                                                               {"Key": "Name", "Value": "cactus-image-builder"}]}
                               for kind in ("instance", "volume")],
        )["Instances"][0]["InstanceId"]
        rm.wait_for(lambda: rm.starting_state(ec2, instance) == "running", rm.BOOT_TIMEOUT, "the builder's start",
                    sleep)
        connection = rm.Connection(workdir, instance, config.remote.profile or "", session.region_name, session,
                                   resources.endpoint)
        connection.prepare()
        say("  Installing Docker, git, Node.js and the Dev Containers CLI...")
        rm.wait_for(lambda: rm.instance_ready(connection), rm.BOOT_TIMEOUT, "the builder's setup", sleep)
        rm.upload(connection, rm.package_tarball(), f"{rm.PACKAGE_DIR}/cactus")
        say(f"  Building the tools images ({', '.join('+'.join(s) or 'the editor CLI' for s in sets)}) and the "
            f"egress proxy's...")
        spec = shlex.quote(json.dumps({"sets": sets, "tools": tools}))
        connection.ssh(f"PYTHONPATH={rm.PACKAGE_DIR} {rm.PYTHON} -m cactus.remotehost build-images {spec}",
                       timeout=IMAGE_TIMEOUT)
        say("  Cleaning it: nothing of the build stays, and each instance makes its own keys...")
        connection.ssh("sudo -n bash -s", stdin=CLEAN_SCRIPT.encode(), check=False)  # it powers off at its end
        rm.wait_for(lambda: rm.instance_state(ec2, instance) == "stopped", rm.STOP_TIMEOUT, "the builder's stop", sleep)
        name = f"cactus-remote-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
        image = ec2.create_image(InstanceId=instance, Name=name, Description="cactus remote host: Debian with "
                                 "Docker and the tools images; no folder, key or credential",
                                 TagSpecifications=_tags("image", "image", name) + _tags("snapshot", "image", name)
                                 )["ImageId"]
        say(f"  {image}: imaging (some minutes)...")
        ec2.get_waiter("image_available").wait(ImageIds=[image],
                                               WaiterConfig={"Delay": 15, "MaxAttempts": IMAGE_TIMEOUT // 15})
    finally:
        if instance:
            ec2.terminate_instances(InstanceIds=[instance])
            say(f"  {instance}: the builder is terminated.")
        if private and not network.get("nat_kept") and not any(
                s.status in rm.OPEN_STATUSES and s.profile == config.remote.profile and s.region == session.region_name
                for s in rm.list_states(layout)):
            nat_down(ec2, network, say)
    return {"id": image, "name": name, "arch": arch, "base": base, "sets": sets, "tools": list(tools),
            "dockerfile": dockerfile_digest(), "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def remove_image(ec2: Any, image: dict[str, Any]) -> None:
    """The image and its snapshots (billed while they exist)."""
    found = ec2.describe_images(ImageIds=[image["id"]], Owners=["self"]).get("Images", [])
    snapshots = [m["Ebs"]["SnapshotId"] for i in found for m in i.get("BlockDeviceMappings", [])
                 if m.get("Ebs", {}).get("SnapshotId")]
    ec2.deregister_image(ImageId=image["id"])
    for snapshot in snapshots:
        ec2.delete_snapshot(SnapshotId=snapshot)


def usable_image(ec2: Any, record: dict[str, Any], arch: str, say: Say, template: Optional[str] = None) -> Optional[str]:
    """
    The image Set up made (for `template`, when one was built for it), when it
    is still there, the account's own, of the instance's architecture: else
    None (the instance installs everything). The id is this computer's
    record: an image someone registers under the same name is never picked up.
    """
    from .remote import REMOTE_TAG

    image = (record.get("images") or {}).get(template) if template else record.get("image")
    if template and not image:
        return None
    if not image:
        return None
    if image.get("arch") != arch:
        say(f"  The image {image.get('id')} is for {image.get('arch')}, the instance type for {arch}: not used.")
        return None
    found = ec2.describe_images(ImageIds=[image["id"]], Owners=["self"]).get("Images", [])
    if not found or found[0].get("State") != "available" or not any(
            t.get("Key") == REMOTE_TAG and t.get("Value") == "image" for t in found[0].get("Tags", [])):
        say(f"  The image {image['id']} is not available any more: the instance installs everything (Set up builds "
            f"it again).")
        return None
    return image["id"]


# --- putting it together --------------------------------------------------------------


@dataclass
class Choice:
    """What the user chose in Set up: the network, and which of the resources that cost to keep."""

    network: str = "config"  # "config" (remote.subnet, as it is), "public" or "private"
    keep_nat: bool = False
    keep_disk_key: bool = False
    image: bool = False
    companion: bool = False  # the companion's page (remote.mobile_signin), free within CloudFront's free tier
    agents: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    # The image is built for this template of remote.templates (its base and tools), kept apart from the general one.
    template: Optional[str] = None

    def check(self) -> None:
        if self.network not in ("config", *NETWORKS):
            raise SetupError("network: config, public or private")
        if self.template is not None and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", self.template):
            raise SetupError("invalid template name")
        if not all(AGENT_NAME.match(a) for a in self.agents) or not all(TOOL_NAME.match(t) for t in self.tools):
            raise SetupError("invalid agent or tool name")


# --- the companion's page (remote.mobile_signin) ------------------------------------------

PAGE_FILE = "companion-page.json"  # in ~/.cactus/channel: where the companion's page is hosted
PAGE_READY_SECONDS = 180  # a new CloudFront address can take a moment to answer
PAGE_URL = re.compile(r"^https://[a-z0-9.-]+\.cloudfront\.net/$")
PAGE_FIELDS = ("url", "account", "region", "sha256", "version")


def hosted_page(layout: Layout) -> Optional[dict[str, str]]:
    """
    Where the companion's page is hosted ({url, account, region}) and what
    cactus last sent there (its SHA-256 and the bucket's version of it), as
    Set up or the pairing left it; else None.
    """
    path = layout.channel / PAGE_FILE
    if not path.is_file() or path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8")[:4096])
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not PAGE_URL.match(str(data.get("url", ""))):
        return None
    return {k: str(data.get(k) or "") for k in PAGE_FIELDS}


def forget_page(layout: Layout) -> None:
    (layout.channel / PAGE_FILE).unlink(missing_ok=True)


def _served_digest(url: str) -> str:
    """The SHA-256 of the page served at `url` now (no redirect followed)."""
    import urllib.error
    import urllib.request

    from .channel import no_redirect_opener
    from .companion import MAX_PAGE_BYTES

    request = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
    try:
        with no_redirect_opener(request, 20) as response:
            return hashlib.sha256(response.read(MAX_PAGE_BYTES + 1)).hexdigest()
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise SetupError(f"the companion's page could not be read at {url} ({type(e).__name__})") from None


def _changed_outside(url: str, recorded: dict[str, str]) -> SetupError:
    if not recorded.get("sha256"):
        return SetupError(f"cactus does not know which page it sent to {url} (the pairing was made by an older "
                          f"cactus): pair the companion again with a new key (Settings › Mobile, New key; or cactus "
                          f"setup channel companion --new), which sends this release's page and records it")
    return SetupError(f"the companion's page at {url} was changed outside cactus: no button opens it. Whoever changed "
                      f"it (cactus of another release on another computer that uses this account, or someone else) "
                      f"may have read the companion's pairing on your mobile device: pair it again with a new key "
                      f"(Settings › Mobile, New key; or cactus setup channel companion --new), which sends this "
                      f"release's page again")


def _sent_again(url: str) -> SetupError:
    """The page served is cactus's own, written again since this computer sent it: by cactus elsewhere, usually."""
    return SetupError(f"the companion's page at {url} was sent again since this computer last did: by cactus on "
                      f"another computer that uses this account (a new key, or another release), most likely. This "
                      f"computer cannot tell what was served in between, so it opens no button until the companion "
                      f"is paired again with a new key here (Settings › Mobile, New key; or cactus setup channel companion "
                      f"--new)")


def companion_page(layout: Layout, config: Config, say: Say = print, make: bool = False, session: Any = None,
                   sleep: Callable[[float], None] = time.sleep) -> str:
    """
    The address of the companion's page (prepare_page), recorded as what
    cactus sent: Set up, and the start of a remote session.
    """
    url, record = prepare_page(layout, config, say, make=make, session=session, sleep=sleep)
    record_page(layout, record)
    return url


def record_page(layout: Layout, record: dict[str, str]) -> None:
    """What cactus sent to the companion's page (prepare_page), checked against it next time."""
    layout.channel.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write(layout.channel / PAGE_FILE, json.dumps(record) + "\n", 0o600)


def prepare_page(layout: Layout, config: Config, say: Say = print, make: bool = False, session: Any = None,
                 sleep: Callable[[float], None] = time.sleep, restore: bool = False,
                 pairing: bool = False) -> tuple[str, dict[str, str]]:
    """
    The address of the companion's page, hosted in the account of
    `remote.profile` (deploy.py): its hosting made when there is none and
    `make` is on (Set up, the pairing), and this release's page sent again
    when the one served is the one cactus sent before (an older release).
    Checked before it is returned: the buttons that open it are sent only
    then. With it, what to record (record_page) once the buttons can go.

    The page holds the pairing on the mobile device, so a page cactus did
    not send (other content, a version of the bucket's own since, another
    address than the one recorded) opens no button: the companion must be
    paired again with a new key, which is `restore` (it sends this release's
    page whatever is there). The pairing (`pairing`, or `make` on a
    terminal) records the page only once its key is there: recorded before,
    a failure in between would leave the old key trusted with a page sent
    again.
    """
    from . import remote as rm
    from .companion import CompanionError, PageMismatch, check_page, page
    from .deploy import SetupError as DeployError
    from .deploy import companion_page_version, companion_url, deploy_companion, send_companion_page

    if not config.remote.profile:
        raise SetupError("set remote.profile first: the companion's page is hosted in that account (Settings › "
                         "Remote)")
    session = session or rm.aws_session(config.remote.profile, config.remote.region)
    recorded = hosted_page(layout)
    try:
        url = companion_url(session)
        sent = False
        if url is None:
            if not make:
                raise SetupError("the companion's page is not hosted yet: Set up (Settings › Remote, with Sign in "
                                 "on your mobile device ticked), or pair the companion on a terminal (cactus setup "
                                 "channel companion), hosts it")
            say("  Hosting the companion's page in your AWS account (a private S3 bucket and CloudFront; the first "
                "time, some minutes)...")
            url, sent = deploy_companion(session, sleep), True
        if not PAGE_URL.match(url):
            raise SetupError(f"the companion's stack gives an address that is not CloudFront's ({url[:200]!r}): "
                             f"Clean up (Settings › Remote) removes it, then Set up hosts it again")
        if not restore and recorded is not None and recorded["url"] != url:
            raise SetupError(f"the companion's page is now at {url}, not at {recorded['url']}, where it was "
                             f"paired: pair the companion again with a new key (Settings › Mobile, New key; or cactus "
                             f"setup channel companion --new)")
        if not (make or restore or pairing) and recorded is None:
            raise SetupError("the companion is not paired on this computer: Settings › Mobile, or cactus setup "
                             "channel companion")
        deadline = time.monotonic() + PAGE_READY_SECONDS
        while True:
            try:
                check_page(url)
                break
            except PageMismatch as e:
                if sent:
                    raise SetupError(str(e)) from None
                if recorded is not None and not restore:
                    if _served_digest(url) != recorded["sha256"]:
                        raise _changed_outside(url, recorded) from None
                    if companion_page_version(session) != recorded["version"]:
                        raise _sent_again(url) from None  # the page this computer sent, but written again since
                elif recorded is not None and _served_digest(url) != recorded["sha256"]:
                    say("  The companion's page had been changed outside cactus: this release's is sent again, "
                        "and the companion paired with a new key.")
                say("  Sending this release's companion page...")
                send_companion_page(session)
                sent = True
            except CompanionError as e:
                if time.monotonic() > deadline:
                    raise SetupError(str(e)) from None
                sleep(10)  # a new distribution's address, not answering yet
        version = companion_page_version(session)
        if not sent and not restore and recorded is not None and version != recorded["version"]:
            # The same page as sent, but written again since: what was served in between is unknown.
            raise _sent_again(url) if recorded["sha256"] else _changed_outside(url, recorded)
    except DeployError as e:
        raise SetupError(str(e)) from e
    identity = session.client("sts").get_caller_identity()
    return url, {"url": url, "account": identity["Account"], "region": session.region_name,
                 "sha256": hashlib.sha256(page()).hexdigest(), "version": version}


def network_of(record: dict[str, Any]) -> Optional[dict[str, Any]]:
    network = record.get("network")
    return network if isinstance(network, dict) and network.get("vpc") else None


def cactus_network(remote: Any, record: dict[str, Any]) -> Optional[dict[str, Any]]:
    """cactus's network when the settings' subnet is its subnet (Set up writes it there), else None: the user's."""
    network = network_of(record)
    return network if network and remote.subnet == network.get("subnet") else None


def write_network_settings(config_path: Path, subnet: str, public: bool) -> None:
    """remote.subnet and remote.public_subnet in the config file, for the network Set up made."""
    import yaml

    from .config import parse_remote

    data: dict[str, Any] = {}
    if config_path.is_file() and not config_path.is_symlink():
        data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise SetupError(f"{config_path} is not a YAML mapping: set remote.subnet to {subnet} yourself")
    remote = data.get("remote") if isinstance(data.get("remote"), dict) else {}
    remote.update({"subnet": subnet, "public_subnet": public})
    parse_remote(remote)
    data["remote"] = remote
    from .canaries import keep_line

    config_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write(config_path, keep_line(config_path, yaml.safe_dump(data, default_flow_style=False, sort_keys=False,
                                                                   allow_unicode=True)), 0o600)


def network_resources(session: Any, config: Config, network: Optional[dict[str, Any]], say: Say) -> Any:
    """The security group and the endpoint (made when missing), for the config's subnet or cactus's network."""
    from . import remote as rm

    ec2 = session.client("ec2")
    subnet = network["subnet"] if network else config.remote.subnet
    if not subnet:
        raise SetupError("no subnet: set remote.subnet, or choose a network of cactus's")
    vpc, public = rm.check_subnet(ec2, subnet, public_allowed=True, way_out_later=bool(network))
    group = config.remote.security_group or rm.security_group_for(ec2, vpc)
    endpoint, groups, endpoint_subnet, _added = rm.instance_connect_endpoint(ec2, vpc, subnet, group, say)
    rm.allow_endpoint(ec2, group, groups, ours=not config.remote.security_group)
    ssh_from = ec2.describe_subnets(SubnetIds=[endpoint_subnet])["Subnets"][0]["CidrBlock"] if public else None
    return rm.Resources(subnet=subnet, vpc=vpc, security_group=group, endpoint=endpoint, ssh_from=ssh_from)


def prepare(layout: Layout, config: Config, choice: Choice, say: Say = print,
            config_path: Optional[Path] = None) -> dict[str, Any]:
    """
    Set up: the network when asked (written to the settings in `config_path`),
    the group and the endpoint, then what costs among what the user ticked.
    """
    from . import remote as rm
    from .diskkey import DiskKeyError, ensure

    choice.check()
    remote = config.remote
    if not remote.profile:
        raise SetupError("set remote.profile first: the account that runs the instances")
    session = rm.aws_session(remote.profile, remote.region)
    ec2 = session.client("ec2")
    region = session.region_name
    record = load_record(layout, remote.profile, region)
    record["account"] = session.client("sts").get_caller_identity()["Account"]
    network = network_of(record)
    if choice.network in NETWORKS:
        if network is not None and network.get("kind") != choice.network:
            raise SetupError(f"cactus's network here is {network['kind']} ({network['vpc']}): Clean up removes it "
                             f"before another is made")
        if network is None:
            network = make_network(ec2, choice.network, remote.instance_type, say)
            record["network"] = network
            save_record(layout, remote.profile, region, record)
        remote.subnet, remote.public_subnet = network["subnet"], network["kind"] == "public"
        if config_path is not None:
            write_network_settings(config_path, network["subnet"], network["kind"] == "public")
            say(f"  Settings: remote.subnet {network['subnet']}, remote.public_subnet "
                f"{str(network['kind'] == 'public').lower()}.")
    else:
        network = cactus_network(remote, record)
    if remote.subnet:
        say("  The security group and the EC2 Instance Connect Endpoint (free, kept)...")
        network_resources(session, config, network, say)
    elif choice.image:
        raise SetupError("the image is built in a subnet: set remote.subnet, or make a network (Advanced)")
    else:
        say("  No subnet yet (remote.subnet): the security group and the endpoint are made at the first start, or "
            "here once a subnet is set.")
    if network and network.get("kind") == "private":
        network["nat_kept"] = choice.keep_nat
        if choice.keep_nat:
            nat_up(ec2, network, say, keep=True)
        save_record(layout, remote.profile, region, record)
    if choice.keep_disk_key and remote.disk_key == "cactus":
        try:
            record["disk_key"] = ensure(session, say, record=layout.remote / "disk-keys.json",
                                        allow_spot=config.remote.spot)
        except DiskKeyError as e:
            raise SetupError(str(e)) from e
        save_record(layout, remote.profile, region, record)
    if choice.companion:
        record["companion"] = companion_page(layout, config, say, make=True, session=session)
        save_record(layout, remote.profile, region, record)
    if choice.image:
        template = None
        if choice.template:
            try:
                template = remote.template_named(choice.template)
            except ValueError as e:
                raise SetupError(str(e)) from e
            if template.instance_type:
                remote.instance_type = template.instance_type
        before = (record.get("images") or {}).get(choice.template) if template else record.get("image")
        if before:
            say(f"  Replacing the image {before['id']}...")
        tools = sorted(dict.fromkeys([*choice.tools, *(template.tools if template else [])]))
        built = build_image(session, layout, config, network, choice.agents, tools, say,
                            base=template.base if template else rm_default_base())
        if before:
            try:
                remove_image(ec2, before)
            except Exception as e:  # botocore's errors: Clean up finds it by its tag
                say(f"  The image before could not be removed ({type(e).__name__}): Clean up removes it.")
        if template:
            record.setdefault("images", {})[template.name] = {**built, "template": template.name}
        else:
            record["image"] = built
        save_record(layout, remote.profile, region, record)
    say("Ready." + (f" The instances go in {network['subnet']} ({network['kind']})." if network else ""))
    return record


def describe(layout: Layout, config: Config, region: str) -> dict[str, Any]:
    """For the Set up window: what exists already, and what the settings preselect."""
    record = load_record(layout, config.remote.profile or "", region)
    network = network_of(record)
    if not config.agents and config.ide in ("kiro", "cursor"):
        agents = [NATIVE]  # the editor's own AI, as its CLI (remote.remote_agent)
    else:
        agents = list(config.agents or config.config_agents or [])
    return {
        "profile": config.remote.profile, "region": region, "subnet": config.remote.subnet,
        "network": network, "image": record.get("image"), "images": record.get("images") or {},
        "templates": sorted(config.remote.templates), "disk_key": record.get("disk_key"),
        "companion": record.get("companion"),
        # No network is made unless the user opens the advanced part and asks for one; the companion's page is
        # preselected when the mobile sign-in is on.
        "defaults": {"network": "config", "agents": agents, "tools": list(config.tools or []),
                     "companion": bool(config.remote.mobile_signin)},
        "suggested_network": "public" if config.remote.public_subnet else "private",
    }


def as_dict(choice: Choice) -> dict[str, Any]:
    return asdict(choice)
