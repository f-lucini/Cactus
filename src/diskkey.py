"""
The remote instances' disk key (`remote.disk_key: cactus`): a KMS key of the
user's own that encrypts the instance's volume, one per session (made at its
start, scheduled for deletion with its instance), or one kept per user and
account when Set up was asked to keep it (remotesetup.py).

The instance's disk holds the folder, the session's records and the agent's
login. Encrypted with the account's default EBS key, anyone allowed to use
EBS in that account could snapshot it, attach it elsewhere, or start the
stopped instance again with other user data. With this key:

- only the user who starts the sessions may use it: the key policy matches
  the caller's role by its ARN (a pattern, so a permission set's role made
  again still matches, where a principal would name the old one's id) and,
  for an IAM Identity Center role, the user's own session name
  (`aws:userid` ends with it), so others with the same permission set are
  kept out too;
- the account, through IAM, may only read it and schedule (or cancel) its
  deletion, never use it, change its policy or grant it: whoever the account
  allows can end its cost even when the user can no longer sign in, which
  makes the disk unreadable, as terminating the instance does anyway.

Starting an instance whose volume uses the key needs kms:CreateGrant on it,
so nobody who is not the owner may start one from it either.

**Spot and the residual risk.** A persistent spot instance is restarted by
EC2's Spot service (its service-linked role), which must be able to use the
key then (`allow_spot`, on when `remote.spot`). That standing access cannot
be scoped to only this instance: a snapshot keeps the volume's encryption
context (`aws:ebs:id`), so KMS cannot tell "restart this volume" from "read a
snapshot of it". So with spot, a principal the account lets run spot EBS
instances could have the Spot service read the disk. On demand
(`remote.spot: false`) needs no such service access: the key is then a hard
boundary only the owner crosses, and the instance is still brought back by
the owner's own StartInstances. Either way the account's own admins are kept
out of everything else (direct KMS use, CreateVolume, an on-demand launch);
the design's rule stands: run the instances in an account only you control.
CreateSnapshot by the account is possible (EC2's grant on the live volume
makes it), but the snapshot is unreadable without the key.

The computer remembers the keys it made (`record`): an alias it did not
make the key of is refused, never adopted. Anyone in the account could make
a key under the alias cactus would look for, grant themselves its use, and
let the user rewrite its policy: a grant outlives the policy.
"""

import json
import re
from pathlib import Path
from typing import Any, Optional

from .credentials import atomic_write

ALIAS_PREFIX = "alias/cactus-remote/"
SPOT_ROLE = "role/aws-service-role/spot.amazonaws.com/AWSServiceRoleForEC2Spot"
# What the account may do with the key: read it, delete it. Nothing that uses it or changes who may.
DELETE_ACTIONS = ["kms:DescribeKey", "kms:GetKeyPolicy", "kms:ListResourceTags", "kms:ScheduleKeyDeletion",
                  "kms:CancelKeyDeletion"]
USE_ACTIONS = ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey*", "kms:ReEncrypt*", "kms:CreateGrant",
               "kms:DescribeKey"]
_ASSUMED = re.compile(r"^arn:(aws[a-z-]*):sts::(\d{12}):assumed-role/([\w+=,.@-]+)/(.+)$")
_USER = re.compile(r"^arn:(aws[a-z-]*):iam::(\d{12}):user/.+$")


class DiskKeyError(Exception):
    """The caller cannot own a key, or AWS refused one."""


def owner(arn: str, user_id: str) -> dict[str, Any]:
    """
    Who the key is for, from GetCallerIdentity: the account, the conditions
    that match this caller and no one else, a label, and the partition.
    """
    assumed = _ASSUMED.match(arn)
    if assumed:
        partition, account, role, session = assumed.groups()
        roles = f"arn:{partition}:iam::{account}:role"
        conditions: dict[str, Any] = {"StringEquals": {"aws:PrincipalAccount": account},
                                      "ArnLike": {"aws:PrincipalArn": [f"{roles}/{role}", f"{roles}/*/{role}"]}}
        sso = re.match(r"^(AWSReservedSSO_.+_)[0-9a-f]{16}$", role)
        if sso:
            # A permission set's role: any of its incarnations, and only this user's sessions of it.
            conditions["ArnLike"]["aws:PrincipalArn"] = f"{roles}/aws-reserved/sso.amazonaws.com/*{sso.group(1)}*"
            conditions["StringLike"] = {"aws:userid": f"*:{session}"}
            label = session
        else:
            label = role  # any session of the role: its session names are the caller's choice
        return {"account": account, "partition": partition, "conditions": conditions, "label": label}
    if _USER.match(arn):
        partition, account = _USER.match(arn).groups()
        return {"account": account, "partition": partition, "label": arn.rsplit("/", 1)[-1],
                "conditions": {"StringEquals": {"aws:PrincipalAccount": account}, "ArnEquals": {"aws:PrincipalArn": arn}}}
    raise DiskKeyError(f"{arn}: a disk key belongs to a role's session or an IAM user, not to this caller")


def alias_for(found: dict[str, Any]) -> str:
    return ALIAS_PREFIX + re.sub(r"[^A-Za-z0-9/_-]", "-", found["label"])[:200]


def key_policy(found: dict[str, Any], allow_spot: bool = True) -> dict[str, Any]:
    """
    The key's policy: the owner may do anything with it; with `allow_spot`,
    EC2's Spot service-linked role may use it (to restart a persistent spot
    instance); the account may only schedule its deletion. `allow_spot` is
    off for on-demand instances, which need no service access (see the module
    docstring on the residual spot risk).
    """
    account, partition = found["account"], found["partition"]
    statements: list[dict[str, Any]] = [
        {"Sid": "TheOwner", "Effect": "Allow", "Principal": {"AWS": "*"}, "Action": "kms:*", "Resource": "*",
         "Condition": found["conditions"]},
        {"Sid": "TheAccountMayDeleteIt", "Effect": "Allow", "Principal": {"AWS": f"arn:{partition}:iam::{account}:root"},
         "Action": DELETE_ACTIONS, "Resource": "*"},
    ]
    if allow_spot:
        spot = {"StringEquals": {"aws:PrincipalAccount": account},
                "ArnEquals": {"aws:PrincipalArn": f"arn:{partition}:iam::{account}:{SPOT_ROLE}"}}
        # The AWS-documented least privilege for a service-linked role: the use actions, and CreateGrant only
        # for an AWS resource (kms:GrantIsForAWSResource), so the role cannot hand the key to a principal.
        statements[1:1] = [
            {"Sid": "SpotRestartUse", "Effect": "Allow", "Principal": {"AWS": "*"},
             "Action": [a for a in USE_ACTIONS if a != "kms:CreateGrant"], "Resource": "*", "Condition": spot},
            {"Sid": "SpotRestartGrant", "Effect": "Allow", "Principal": {"AWS": "*"}, "Action": "kms:CreateGrant",
             "Resource": "*", "Condition": {**spot, "Bool": {"kms:GrantIsForAWSResource": "true"}}},
        ]
    return {"Version": "2012-10-17", "Statement": statements}


def _remembered(record: Optional[Path]) -> dict[str, str]:
    if record is None or not record.is_file() or record.is_symlink():
        return {}
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def ensure(session: Any, say: Any = print, record: Optional[Path] = None, make: bool = True,
           allow_spot: bool = True) -> Optional[str]:
    """
    The caller's kept disk key in the session's account and region: made
    when there is none (and remembered in `record`) unless `make` is off,
    its policy brought up to date when it differs. A key under the alias
    this computer did not make is refused. Returns its ARN, or None when
    there is none and `make` is off. `allow_spot`: the policy lets the Spot
    service use the key (a kept key is shared, so it stays allowed once any
    spot session may need it).
    """
    from botocore.exceptions import ClientError

    identity = session.client("sts").get_caller_identity()
    found = owner(identity["Arn"], identity["UserId"])
    policy = key_policy(found, allow_spot)
    kms = session.client("kms")
    alias = alias_for(found)
    where = f"{found['account']}/{session.region_name}/{alias}"
    known = _remembered(record)
    try:
        try:
            described = kms.describe_key(KeyId=alias)["KeyMetadata"]
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "NotFoundException":
                raise
            described = None
        if described is None and not make:
            return None
        if described is None:
            say(f"  Making your disk key {alias} (KMS, about 1 USD a month, kept)...")
            described = kms.create_key(
                Description=f"cactus remote sessions: the disks of {found['label']}'s instances",
                KeyUsage="ENCRYPT_DECRYPT", KeySpec="SYMMETRIC_DEFAULT", Policy=json.dumps(policy),
                Tags=[{"TagKey": "cactus:remote", "TagValue": "disk-key"},
                      {"TagKey": "cactus:owner", "TagValue": found["label"][:256]}])["KeyMetadata"]
            aliased = False
            try:
                kms.create_alias(AliasName=alias, TargetKeyId=described["KeyId"])
                aliased = True
                if record is not None:
                    record.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    atomic_write(record, json.dumps({**known, where: described["Arn"]}, indent=2) + "\n", 0o600)
            except (ClientError, OSError):
                # A key without its alias is never found again and billed all the same (the alias taken by
                # another start a moment ago, say); an alias this computer has no record of is refused from
                # then on. Neither is left behind: the key goes as a session's own does.
                try:
                    if aliased:
                        kms.delete_alias(AliasName=alias)
                    retire(session, described["Arn"])
                except ClientError:
                    say(f"  The key {described['Arn']} was made but is not used: schedule its deletion in KMS.")
                raise
            return described["Arn"]
        if known.get(where) != described["Arn"]:
            raise DiskKeyError(f"{alias} points to a key this computer did not make: it is not used. If it is "
                               f"yours (made from another computer), delete the alias and cactus makes a new key; "
                               f"if not, someone else made it")
        if described.get("KeyState") != "Enabled":
            if not make:
                # Ours, but not usable (its deletion scheduled by Clean up, say): no kept key, so the session
                # gets one of its own. The alias goes with the key; meanwhile nobody else can take it.
                say(f"  {alias} is {described.get('KeyState')}: this session gets a disk key of its own.")
                return None
            raise DiskKeyError(f"{alias} is {described.get('KeyState')}: enable it, or delete the alias for a new key")
        current = json.loads(kms.get_key_policy(KeyId=described["KeyId"], PolicyName="default")["Policy"])
        if current != policy:
            say(f"  Updating the policy of {alias}...")
            kms.put_key_policy(KeyId=described["KeyId"], PolicyName="default", Policy=json.dumps(policy))
        return described["Arn"]
    except ClientError as e:
        raise DiskKeyError(f"the disk key {alias}: {e}") from e


def session_key(session: Any, remote_id: str, say: Any = print, allow_spot: bool = True) -> str:
    """
    A disk key for one session, with the same policy as a kept one and no
    alias (nothing to squat on): it costs only while the session's instance
    exists, and `retire` schedules its deletion with it. `allow_spot`: let
    the Spot service use it (off for an on-demand session, which needs none).
    """
    from botocore.exceptions import ClientError

    identity = session.client("sts").get_caller_identity()
    found = owner(identity["Arn"], identity["UserId"])
    say("  Making this session's disk key (KMS, deleted with its instance)...")
    try:
        return session.client("kms").create_key(
            Description=f"cactus remote session {remote_id}: its disk, for {found['label']}",
            KeyUsage="ENCRYPT_DECRYPT", KeySpec="SYMMETRIC_DEFAULT", Policy=json.dumps(key_policy(found, allow_spot)),
            Tags=[{"TagKey": "cactus:remote", "TagValue": remote_id},
                  {"TagKey": "cactus:owner", "TagValue": found["label"][:256]}])["KeyMetadata"]["Arn"]
    except ClientError as e:
        raise DiskKeyError(f"this session's disk key: {e}") from e


def retire(session: Any, arn: str) -> None:
    """A session's own key, scheduled for deletion at the shortest wait (no charge while it waits)."""
    session.client("kms").schedule_key_deletion(KeyId=arn, PendingWindowInDays=7)


def disk_key(session: Any, setting: str, say: Any = print, record: Optional[Path] = None,
             remote_id: Optional[str] = None, spot: bool = True) -> tuple[Optional[str], bool]:
    """
    What the volume is encrypted with, and whether it is the session's own
    key: the user's kept key (Set up), else one for this session alone; a
    key named in the config; or None (the account's). `spot`: whether the
    key's policy lets EC2's Spot service use it (needed only for spot).
    """
    if setting == "account":
        return None, False
    if setting == "cactus":
        kept = ensure(session, say, record, make=False, allow_spot=spot)
        if kept:
            return kept, False
        return session_key(session, remote_id or "session", say, allow_spot=spot), True
    return setting, False  # a key ARN or alias of the user's choosing
