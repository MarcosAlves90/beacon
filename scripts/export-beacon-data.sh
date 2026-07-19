#!/usr/bin/env bash
set -euo pipefail

output_path="${1:-beacon-export.db}"
output_dir="$(cd "$(dirname "$output_path")" && pwd)"
output_file="$(basename "$output_path")"

docker compose stop beacon
trap 'docker compose start beacon' EXIT
docker run --rm --user beacon \
  -v beacon_data:/data:ro \
  -v "$output_dir":/backup \
  beacon:local cp /data/beacon.db "/backup/$output_file"
