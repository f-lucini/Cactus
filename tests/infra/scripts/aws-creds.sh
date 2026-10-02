#!/usr/bin/env bash
# Short-lived credentials for the `aws` end-to-end scenarios on the test machines:
#   aws-creds.sh   (with CACTUS_TEST_AWS_PROFILE set)   -> prints a presigned GET URL
# Exports the current temporary credentials of CACTUS_TEST_AWS_PROFILE (the profile the user named
# for the AWS scenarios: the account where `cactus setup` deployed the role they assume) as a
# shared-credentials file with one profile, `cactus-e2e`, uploads it to the run's bucket (SSE-S3,
# never on this disk) and prints a presigned GET URL for the jobs (test-suite.sh and
# windows-cactus.ps1 fetch it into ~/.aws/credentials). Never long-term keys: an SSO or assumed-role
# session, which expires on its own; the machines are destroyed at the end of the run anyway.
# The URL and the file carry credentials: never print them in logs.
source "$(dirname "$0")/env.sh"
: "${CACTUS_TEST_AWS_PROFILE:?set CACTUS_TEST_AWS_PROFILE to the profile the user named for the AWS scenarios}"
aws configure export-credentials --profile "$CACTUS_TEST_AWS_PROFILE" --format process | python3 -c '
import json, sys, datetime
c = json.load(sys.stdin)
if not c.get("SessionToken"):
    sys.exit("refusing long-term keys: use an SSO or assumed-role profile, whose credentials expire")
left = datetime.datetime.fromisoformat(c["Expiration"].replace("Z", "+00:00")) - datetime.datetime.now(datetime.timezone.utc)
print(f"credentials of the AWS scenarios valid for {int(left.total_seconds() // 60)} more minutes", file=sys.stderr)
if left.total_seconds() < 2 * 3600:
    print("warning: less than 2 hours; a long run outlives them (sign in again, or raise the permission set session duration)", file=sys.stderr)
print("[cactus-e2e]")
print("aws_access_key_id =", c["AccessKeyId"])
print("aws_secret_access_key =", c["SecretAccessKey"])
print("aws_session_token =", c["SessionToken"])
' | aws s3 cp - "s3://$BUCKET/in/aws-credentials" --sse AES256 --quiet
aws s3 presign "s3://$BUCKET/in/aws-credentials" --expires-in 14400
