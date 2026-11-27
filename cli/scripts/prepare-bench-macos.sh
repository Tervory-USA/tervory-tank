#!/usr/bin/env bash
set -euo pipefail
# Keep the standalone interpreter outside Homebrew's framework and user site-packages.
# The existing Seatbelt policy can expose its executable and standard library by exact path.
# uv is MIT OR Apache-2.0, https://github.com/astral-sh/uv.
command -v uv >/dev/null || brew install uv
export UV_PYTHON_INSTALL_DIR="$RUNNER_TEMP/opli-bench-python"
uv python install 3.12.14
interpreter=$(uv python find --managed-python 3.12.14)
dirname "$interpreter" >> "$GITHUB_PATH"
