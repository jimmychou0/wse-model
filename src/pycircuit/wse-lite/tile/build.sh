#!/usr/bin/env bash
# Build only PTOAS's Linx dialect, including its module verifier.
set -euo pipefail
: "${PTOAS_ROOT:?Set PTOAS_ROOT to the PTOAS source checkout}"
: "${LLVM_ROOT:?Set LLVM_ROOT to an LLVM installation with MLIR}"
out=$1
generated="$out/PTO/IR/Linx"
mkdir -p "$generated"
inc="$PTOAS_ROOT/include"
for part in dialect op typedef enum; do
  extra=()
  case "$part" in
    dialect) file=Dialect; extra=(-dialect=pto) ;;
    op) file=Ops ;;
    typedef) file=Types; extra=(-typedefs-dialect=pto) ;;
    enum) file=Enums ;;
  esac
  for mode in decls defs; do
    ext=h
    if [[ "$mode" == defs ]]; then ext=cpp; fi
    "$LLVM_ROOT/bin/mlir-tblgen" "$inc/PTO/IR/Linx/LinxOps.td" -I "$inc" \
      -I "$LLVM_ROOT/include" "-gen-$part-$mode" ${extra[@]+"${extra[@]}"} \
      -o "$generated/Linx$file.$ext.inc"
  done
done
cpp="$out/behavioral"
flags=(-shared)
if [[ $(uname) == Darwin ]]; then flags=(-bundle -undefined dynamic_lookup); fi
"$CXX" -std=c++20 -O3 -pthread -fPIC -fvisibility=hidden "${flags[@]}" \
  $("$PYC_LOCAL_PYTHON" -m pybind11 --includes) \
  -I"$out" -I"$inc" -I"$LLVM_ROOT/include" -I"$PYC_LOCAL_ROOT/include" -I"$cpp" \
  "$PTOAS_ROOT"/lib/PTO/IR/Linx/{LinxDialect,LinxTypes,LinxVerification}.cpp \
  tile/{linx,engine}.cpp @"$cpp/sources.rsp" "$PYC_BUILD_DIR/runtime/libpyc6_runtime.a" \
  -L"$LLVM_ROOT/lib" -Wl,-rpath,"$LLVM_ROOT/lib" -lMLIR -lLLVM -o "$out/tile_native.so"
