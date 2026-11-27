#!/usr/bin/env bash
set -euo pipefail
# setup-wsl provides a fresh WSL2 distro. Only this package installation runs as root.
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
curl --fail --silent --show-error --location https://nodejs.org/dist/v22.16.0/node-v22.16.0-linux-x64.tar.xz -o "$archive"
echo "f4cb75bb036f0d0eddf6b79d9596df1aaab9ddccd6a20bf489be5abe9467e84e  $archive" | sha256sum --check --status
tar -xJf "$archive" --directory /usr/local --strip-components=1
node --version
