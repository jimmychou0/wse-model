#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/scripts/env.sh"
target=soc
if [[ ${1:-} == --target ]]; then target=${2:?missing target}; shift 2; fi
case "${1:-}" in
  ""|--emit-only|--sim-only) ;;
  *) echo "usage: bash build.sh [--target core|soc|allgather|tile] [--emit-only|--sim-only]" >&2; exit 2 ;;
esac
cli() { stage "$1" "$PYC_LOCAL_PYTHON" -m pycircuit.cli "${@:2}"; }
out="$PWD/build"
sources=(config types core/{memory,pgas,pe,dma,core,program,syncport} generated/syncsram)
flags=()
driver=driver/driver.cpp
case "$target" in
  core) top=standalone.Core; sources+=(core/standalone); out="$out/core"; flags+=(-DWSE_CORE_ONLY) ;;
  soc) top=mesh.Mesh; sources+=(calendar/{align,device,tx,rx,reduce,node,calendar,reservation} soc/{router,tile,mesh}) ;;
  allgather) top=direct.AllGather; sources=(config types core/{pe,dma,program} soc/direct)
       out="$out/allgather"; driver=tests/allgather_driver.cpp ;;
  tile) top=hop.Hop; sources=(soc/hop); out="$out/tile" ;;
  *) echo "expected --target core, soc, allgather or tile" >&2; exit 2 ;;
esac
mkdir -p "$out/units" "$out/generated"
if [[ "$target" == core || "$target" == soc ]]; then
  "$PYC_LOCAL_PYTHON" scripts/sync_ports.py "$target" "$out/generated/syncsram.py"
fi
units=()
imports=()
for source in "${sources[@]}"; do
  unit=${source##*/}
  dir="$out/units/$unit"
  root="$(dirname "$PWD/model/$source")"
  if [[ "$source" == generated/* ]]; then root="$out/generated"; fi
  cli "compile-$unit" compile -c "$unit.py" --source-root "$root" ${imports[@]+"${imports[@]}"} -o "$dir" --replace
  units+=("$dir")
  imports+=(-I "$dir")
done
structure="$out/structured"
if [[ "$target" == core ]]; then structure="$out/standalone"; fi
cli link link "${units[@]}" --top "$top" --target gfir -o "$structure" --replace

cpp="$out/behavioral"
stage emit-cpp bash -c '"$PYCIRCUIT_EMITTER" "$1" --input-stage gfir --target cpp > "$2"' \
  _ "$structure/design.gfir.mlir" "$cpp.json"
stage unpack "$PYC_LOCAL_PYTHON" "$PYC_LOCAL_ROOT/tests/compiler/lit/CodeGen/Inputs/unpack_bundle.py" "$cpp.json" "$cpp"
if [[ ${1:-} == --emit-only ]]; then exit 0; fi
if [[ "$target" == tile ]]; then
  stage compile-tile bash tile/build.sh "$out"
  exit 0
fi
stage compile-driver "$CXX" ${flags[@]+"${flags[@]}"} -O3 -std=c++20 -pthread -I"$PYC_LOCAL_ROOT/include" \
  -I"$cpp" "$driver" @"$cpp/sources.rsp" \
  "$PYC_BUILD_DIR/runtime/libpyc6_runtime.a" -o "$cpp/wse-task"
if [[ ${1:-} == --sim-only || "$target" == allgather ]]; then exit 0; fi
# No generated device objects or simulator runtime in the offline executable.
stage compile-analysis "$CXX" ${flags[@]+"${flags[@]}"} -O3 -std=c++20 -I"$PYC_LOCAL_ROOT/include" \
  -I"$cpp" analysis/analyze.cpp -o "$cpp/wse-analyze"
