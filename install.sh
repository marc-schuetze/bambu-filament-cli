#!/usr/bin/env bash
# Create the virtualenv with poetry and link the `bambu` command into ~/.local/bin.
set -euo pipefail
cd "$(dirname "$0")"
poetry install -q
mkdir -p "$HOME/.local/bin"
ln -sfn "$(pwd)/bambu" "$HOME/.local/bin/bambu"
echo "installed: ~/.local/bin/bambu -> $(pwd)"
