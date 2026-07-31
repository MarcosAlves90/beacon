#!/usr/bin/env bash
set -euo pipefail
output_path="${1:-beacon-export.db}"
python_bin="${PYTHON_BIN:-python3}"
exec "$python_bin" -m beacon export "$output_path"
