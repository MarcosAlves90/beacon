#!/usr/bin/env bash
set -euo pipefail

input_path="${1:?Usage: scripts/import-beacon-data.sh PATH_TO_DATABASE}"
if [[ ! -f "$input_path" ]]; then
  echo "Error: database file not found: $input_path" >&2
  exit 1
fi

input_dir="$(cd "$(dirname "$input_path")" && pwd)"
input_file="$(basename "$input_path")"

docker compose stop beacon
trap 'docker compose start beacon' EXIT
docker run --rm --user beacon \
  -v beacon_data:/data \
  -v "$input_dir":/backup:ro \
  beacon:local cp "/backup/$input_file" /data/beacon.db
