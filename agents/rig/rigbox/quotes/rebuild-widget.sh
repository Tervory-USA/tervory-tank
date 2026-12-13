#!/usr/bin/env bash
# Reproduce the retailer UMD from its upstream source plus the reviewed copy patch.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo_root=$(git -C "$root" rev-parse --show-toplevel)
build_dir=$(mktemp -d)
trap 'rm -rf -- "$build_dir"' EXIT
git init "$build_dir/source"
cd "$build_dir/source"
git fetch --depth 1 https://github.com/Tervory-USA/tervory-rig.git f382f8da90944a3176c1bd43cfc77f14e78c6a0f
git checkout --detach FETCH_HEAD
git apply --unidiff-zero "$repo_root/docs/rig/widget-source.patch"
git apply "$repo_root/docs/rig/widget-info-points.patch"
npm ci --no-audit --no-fund
npm run build
npx vitest run
node scripts/package-widget.mjs "$root/widget"

npm ci --prefix widget/src/three --no-audit --no-fund
node widget/src/three/build.mjs
three_widget=$(cd -- "$root/../three_d/widget" && pwd)
# index.html in the 3D widget folder is the hand-written touch terminal page; keep it.
cp "$three_widget/index.html" "$build_dir/terminal-index.html"
node widget/src/three/package-widget.mjs "$three_widget"
cp "$build_dir/terminal-index.html" "$three_widget/index.html"
