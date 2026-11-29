#!/usr/bin/env bash
# Regenerate the logo and icons (tools/brand.py) in Docker: no Python packages needed on the host.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$root:/work" -w /work python:3.12-slim \
  sh -c "pip install -q --no-warn-script-location --user fonttools==4.55.3 pillow==11.0.0 2>/dev/null && python tools/brand.py"
