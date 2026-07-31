#!/usr/bin/env bash
set -euo pipefail

if [[ ! -d .venv ]]; then
  python_bin="${PYTHON_BIN:-}"
  if [[ -z "$python_bin" ]]; then
    if command -v python3 >/dev/null 2>&1; then python_bin=python3; else python_bin=python; fi
  fi
  "$python_bin" -m venv .venv
fi

.venv/bin/python -m pip install -q -c requirements/runtime.lock.txt -e .
exec .venv/bin/python -m beacon "$@"
