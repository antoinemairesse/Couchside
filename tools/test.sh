#!/usr/bin/env bash
# Runs the API test suite (api/tests) in Docker: no Python needed on the host, nothing written to the checkout.
#
#   tools/test.sh                 # every test
#   tools/test.sh -k i18n -x      # extra arguments go to pytest
#
# COUCHSIDE_TEST_IMAGE  image to run in (default python:3.12-slim). Any image with Python 3.12 works; what is missing
#                       from api/requirements.txt / api/requirements-dev.txt is installed at start (needs PyPI).
# COUCHSIDE_TEST_CPUS   CPU limit of the container (default 1).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE="${COUCHSIDE_TEST_IMAGE:-python:3.12-slim}"
CPUS="${COUCHSIDE_TEST_CPUS:-1}"

exec docker run --rm --init --cpus "$CPUS" --user 0:0 --tmpfs /tmp --entrypoint sh \
  -v "$ROOT:/src:ro" -w /src \
  -e PYTHONDONTWRITEBYTECODE=1 -e PIP_DISABLE_PIP_VERSION_CHECK=1 -e PIP_ROOT_USER_ACTION=ignore \
  "$IMAGE" -c '
    python -c "import fastapi, httpx, pywebpush, pytest" 2>/dev/null \
      || pip install --quiet --no-cache-dir -r api/requirements.txt -r api/requirements-dev.txt
    exec python -m pytest -p no:cacheprovider api/tests "$@"
  ' sh "$@"
