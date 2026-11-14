#!/bin/bash
# AWS Emulator for tests/functional, without root: its Debian package at a
# pinned version, its signature checked against AWS's publishing key (the
# fingerprint the user guide gives), then extracted into DIR. Prints the path
# of the aws-emulator command, for CACTUS_AWS_EMULATOR.
#
#   tests/functional/get-aws-emulator.sh [DIR] [VERSION]
#
# DIR defaults to ~/.local/aws-emulator. Debian and Ubuntu (dpkg-deb, gpg,
# curl); elsewhere, install the package or build the Docker image as
# docs/development.md says.
set -euo pipefail

dir=${1:-$HOME/.local/aws-emulator}
version=${2:-1.0.365}
fingerprint=98BCF336A3BE53B734E967C52E5BF49BD940F624
base=https://downloads.aws.com/aws-emulator/packages/aws-emulator/LTS

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
package="aws-emulator_${version}-1_$(dpkg --print-architecture).deb"
curl -fsSLo "$work/$package" "$base/$package"
curl -fsSLo "$work/$package.sig" "$base/$package.sig"
curl -fsSLo "$work/aws-publishing.asc" https://downloads.aws.com/keys/gpg/current.asc

export GNUPGHOME="$work/gnupg"  # a keyring of its own: the user's is not touched
mkdir -m 700 "$GNUPGHOME"
gpg --quiet --import "$work/aws-publishing.asc"
found=$(gpg --with-colons --fingerprint ssm-publishing@amazon.com | awk -F: '/^fpr/ { print $10; exit }')
if [ "$found" != "$fingerprint" ]; then
  echo "get-aws-emulator: the publishing key's fingerprint is $found, not $fingerprint: not installed" >&2
  exit 1
fi
gpg --quiet --verify "$work/$package.sig" "$work/$package"

rm -rf "$dir"
mkdir -p "$dir"
dpkg-deb -x "$work/$package" "$dir"
"$dir/opt/aws-emulator/bin/aws-emulator" -v >&2
echo "$dir/opt/aws-emulator/bin/aws-emulator"
