"""
The remote instances' disk key (`remote.disk_key: cactus`): a KMS key of the
user's own, one per user and account, that encrypts the instance's volume.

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
- EC2's Spot service may use it, so an interrupted spot instance can start
  again;
- who may administer it (`remote.disk_key_admins`): `none` (default), only
  the user; `tagged`, also principals tagged `cactus:key-admin=true` (a
  break-glass role); `account`, the account through IAM, for administration
  only (changing the policy, deleting the key), so the key is never lost, at
  the price that an administrator could rewrite its policy, which CloudTrail
  records. Nobody but the user means nobody can recover the key if the user
  loses access: only the work not yet brought back is lost then, and the
  key stays (and is billed) until AWS Support helps the account regain it.

Starting an instance whose volume uses the key needs kms:CreateGrant on it,
so nobody else can start it again either.
"""

import json
import re
from typing import Any, Optional

ALIAS_PREFIX = "alias/cactus-remote/"
ADMIN_TAG = "cactus:key-admin"
ADMIN_MODES = ("account", "tagged", "none")
SPOT_ROLE = "role/aws-service-role/spot.amazonaws.com/AWSServiceRoleForEC2Spot"
ADMIN_ACTIONS = ["kms:Describe*", "kms:Get*", "kms:List*", "kms:PutKeyPolicy", "kms:ScheduleKeyDeletion",
                 "kms:CancelKeyDeletion", "kms:EnableKey", "kms:DisableKey", "kms:TagResource",
                 "kms:UntagResource", "kms:UpdateKeyDescription", "kms:RevokeGrant", "kms:RetireGrant"]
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


def key_policy(found: dict[str, Any], admins: str) -> dict[str, Any]:
    """The key's policy: the owner may do anything with it, the Spot service use it, the admins (if any) manage it."""
    if admins not in ADMIN_MODES:
        raise DiskKeyError(f"remote.disk_key_admins must be one of {', '.join(ADMIN_MODES)}")
    account, partition = found["account"], found["partition"]
    statements: list[dict[str, Any]] = [
        {"Sid": "TheOwner", "Effect": "Allow", "Principal": {"AWS": "*"}, "Action": "kms:*", "Resource": "*",
         "Condition": found["conditions"]},
        {"Sid": "SpotRestarts", "Effect": "Allow", "Principal": {"AWS": "*"}, "Action": USE_ACTIONS, "Resource": "*",
         "Condition": {"StringEquals": {"aws:PrincipalAccount": account},
                       "ArnEquals": {"aws:PrincipalArn": f"arn:{partition}:iam::{account}:{SPOT_ROLE}"}}},
    ]
    if admins != "none":
        admin: dict[str, Any] = {"Sid": "Administration", "Effect": "Allow",
                                 "Principal": {"AWS": f"arn:{partition}:iam::{account}:root"},
                                 "Action": ADMIN_ACTIONS, "Resource": "*"}
        if admins == "tagged":
            admin["Condition"] = {"StringEquals": {f"aws:PrincipalTag/{ADMIN_TAG}": "true"}}
        statements.append(admin)
    return {"Version": "2012-10-17", "Statement": statements}


def ensure(session: Any, admins: str, say: Any = print) -> str:
    """
    The caller's disk key in the session's account and region: made the
    first time, its policy brought up to date when `admins` changed.
    Returns its ARN.
    """
    from botocore.exceptions import ClientError

    identity = session.client("sts").get_caller_identity()
    found = owner(identity["Arn"], identity["UserId"])
    policy = key_policy(found, admins)
    kms = session.client("kms")
    alias = alias_for(found)
    try:
        try:
            described = kms.describe_key(KeyId=alias)["KeyMetadata"]
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "NotFoundException":
                raise
            described = None
        if described is None:
            say(f"  Making your disk key {alias} (KMS, about 1 USD a month)...")
            described = kms.create_key(
                Description=f"cactus remote sessions: the disks of {found['label']}'s instances",
                KeyUsage="ENCRYPT_DECRYPT", KeySpec="SYMMETRIC_DEFAULT", Policy=json.dumps(policy),
                Tags=[{"TagKey": "cactus:remote", "TagValue": "disk-key"},
                      {"TagKey": "cactus:owner", "TagValue": found["label"][:256]}])["KeyMetadata"]
            kms.create_alias(AliasName=alias, TargetKeyId=described["KeyId"])
            return described["Arn"]
        if described.get("KeyState") != "Enabled":
            raise DiskKeyError(f"{alias} is {described.get('KeyState')}: enable it, or delete the alias for a new key")
        current = json.loads(kms.get_key_policy(KeyId=described["KeyId"], PolicyName="default")["Policy"])
        if current != policy:
            say(f"  Updating the policy of {alias} (remote.disk_key_admins: {admins})...")
            kms.put_key_policy(KeyId=described["KeyId"], PolicyName="default", Policy=json.dumps(policy))
        return described["Arn"]
    except ClientError as e:
        raise DiskKeyError(f"the disk key {alias}: {e}") from e


def disk_key(session: Any, setting: str, admins: str, say: Any = print) -> Optional[str]:
    """What the volume is encrypted with: the user's key, a key named in the config, or None (the account's)."""
    if setting == "account":
        return None
    if setting == "cactus":
        return ensure(session, admins, say)
    return setting  # a key ARN or alias of the user's choosing
