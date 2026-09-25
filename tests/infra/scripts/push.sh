#!/usr/bin/env bash
# Upload the working tree (tracked files, uncommitted edits included) and print a presigned
# GET URL for it (50 minutes). The URL carries temporary credentials: never print it in logs.
source "$(dirname "$0")/env.sh"
out=$(mktemp --suffix .tgz)
git -C "$REPO" ls-files -z --cached --others --exclude-standard | (cd "$REPO" && tar --null -T - -czf "$out")
aws s3 cp "$out" "s3://$BUCKET/cactus.tgz" --quiet
rm -f "$out"
aws s3 presign "s3://$BUCKET/cactus.tgz" --expires-in 3000
