#!/usr/bin/env bash
set -euo pipefail
input_path="${1:?Usage: scripts/import-beacon-data.sh PATH_TO_DATABASE}"
python_bin="${PYTHON_BIN:-python3}"
exec "$python_bin" -m beacon import "$input_path"
