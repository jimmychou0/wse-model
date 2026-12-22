#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../scripts/env.sh"
: "${TILESIM_ROOT:?Set TILESIM_ROOT to the extracted tilesim-master directory}"
export PYTHONPATH="$TILESIM_ROOT:$PWD:$PWD/../..:$PYTHONPATH"
if [[ ${1:-} == --no-build ]]; then
  shift
else
  bash build.sh --target allgather
fi
if [[ ${1:-} == --bench ]]; then
  shift
  exec "$PYC_LOCAL_PYTHON" tools/bench_allgather.py "$@"
fi
exec "$PYC_LOCAL_PYTHON" tests/allgather.py "$@"
