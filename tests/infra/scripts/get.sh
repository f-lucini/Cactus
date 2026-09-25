#!/usr/bin/env bash
# Download s3://<bucket>/out/<name> (uploaded through put-url.sh) to <dest> (default: ./<name>).
source "$(dirname "$0")/env.sh"
aws s3 cp "s3://$BUCKET/out/$1" "${2:-./$1}" --quiet
