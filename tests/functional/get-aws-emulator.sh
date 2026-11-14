#!/bin/bash
# AWS Emulator for tests/functional, without root: its Debian package, its
# signature checked against AWS's publishing key (the fingerprint the user
# guide gives), then extracted into DIR. Prints the path of the aws-emulator
# command, for CACTUS_AWS_EMULATOR.
#
#   tests/functional/get-aws-emulator.sh [DIR] [VERSION]
#
# DIR defaults to ~/.local/aws-emulator. VERSION defaults to the latest
# release, as AWS recommends (security fixes go only there, and the
# signature is what makes the download trusted, not a version number); give
# one from LTS/versions.json to hold on to a release whose results you know.
# Debian and Ubuntu (dpkg-deb, gpg, curl); elsewhere, install the package or
# build the Docker image as docs/development.md says.
set -euo pipefail

dir=${1:-$HOME/.local/aws-emulator}
version=${2:-latest}
fingerprint=98BCF336A3BE53B734E967C52E5BF49BD940F624
base=https://downloads.aws.com/aws-emulator/packages/aws-emulator/LTS
arch=$(dpkg --print-architecture)

if [ "$version" = latest ]; then
  url="$base/latest/aws-emulator_${arch}.deb"
elif [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  url="$base/aws-emulator_${version}-1_${arch}.deb"
else
  echo "get-aws-emulator: VERSION is latest or MAJOR.MINOR.PATCH, not $version" >&2
  exit 2
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
package="$work/aws-emulator.deb"
curl -fsSLo "$package" "$url"
curl -fsSLo "$package.sig" "$url.sig"
curl -fsSLo "$work/aws-publishing.asc" https://downloads.aws.com/keys/gpg/current.asc

export GNUPGHOME="$work/gnupg"  # a keyring of its own: the user's is not touched
mkdir -m 700 "$GNUPGHOME"
gpg --quiet --import "$work/aws-publishing.asc" 2>/dev/null
# Whatever the key file holds, the package must be signed by the key the
# guide names: VALIDSIG's last field is the signing key's primary fingerprint.
signer=$(gpg --status-fd 1 --verify "$package.sig" "$package" 2>/dev/null |
  awk '$2 == "VALIDSIG" { print $NF; exit }')
if [ "$signer" != "$fingerprint" ]; then
  echo "get-aws-emulator: the package is not signed by AWS's publishing key ($fingerprint): not installed" >&2
  exit 1
fi

rm -rf "$dir"
mkdir -p "$dir"
dpkg-deb -x "$package" "$dir"
"$dir/opt/aws-emulator/bin/aws-emulator" -v >&2
echo "$dir/opt/aws-emulator/bin/aws-emulator"
