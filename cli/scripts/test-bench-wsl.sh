#!/usr/bin/env bash
set -euo pipefail
[[ $(id -u) != 0 ]]
bwrap --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 --unshare-net -- /usr/bin/true
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
tar --exclude='./node_modules' -cf - . | tar -C "$scratch" -xf -
cd "$scratch"
npm ci --ignore-scripts --no-audit --no-fund
node --test test/bench.test.mjs
