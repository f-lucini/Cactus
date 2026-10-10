#!/usr/bin/env bash
# Upload the working tree (tracked files, uncommitted edits included) and print a presigned
# GET URL for it (4 hours at most: it also ends with the profile's temporary credentials, which
# sign it). The URL carries those credentials: never print it in logs.
source "$(dirname "$0")/env.sh"
REPO=$(git -C "$INFRA" rev-parse --show-toplevel)
out=$(mktemp --suffix .tgz)
git -C "$REPO" ls-files -z --cached --others --exclude-standard | (cd "$REPO" && tar --null -T - -czf "$out")
aws s3 cp "$out" "s3://$BUCKET/cactus.tgz" --quiet
rm -f "$out"
aws s3 presign "s3://$BUCKET/cactus.tgz" --expires-in 14400
