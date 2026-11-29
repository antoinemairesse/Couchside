#!/usr/bin/env bash
# Optional: build movielens.db (films liked by the same people, from MovieLens 32M — GroupLens, free for
# non-commercial use, https://grouplens.org/datasets/movielens/) into Couchside's data folder. Couchside picks it up
# at its next start and mixes it into the recommendations. One-off; a few minutes and ~4 GB of RAM.
# Usage: tools/movielens.sh [data folder]      (default: ./data, the folder of docker-compose.yml)
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
data="$(cd "${1:-$root/data}" && pwd)"
mkdir -p "$data/movielens"
zip="$data/movielens/ml-32m.zip"
[ -s "$zip" ] || curl -fL -o "$zip" https://files.grouplens.org/datasets/movielens/ml-32m.zip
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$root/tools:/tools:ro" -v "$data:/data" python:3.12-slim \
  sh -c 'pip install -q --no-warn-script-location numpy==2.1.3 scipy==1.14.1 pandas==2.2.3 2>/dev/null && python /tools/movielens.py /data/movielens/ml-32m.zip /data/movielens.db'
rm -f "$zip"
ls -la "$data/movielens.db"
