#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../scripts/env.sh"
: "${TILESIM_ROOT:?Set TILESIM_ROOT to the TileSim source snapshot}"
: "${PTOAS_ROOT:?Set PTOAS_ROOT to the PTOAS source checkout}"
if [[ ${1:-} == --no-build ]]; then shift; else bash build.sh --target tile; fi
export PYTHONPATH="$PWD/build/tile:$PWD:$PWD/../..:$TILESIM_ROOT:$PYTHONPATH"
"$PYC_LOCAL_PYTHON" tests/tile_sim.py "$@"
