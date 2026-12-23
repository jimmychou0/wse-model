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

cmake -S tile -B "$out/native" -DCMAKE_BUILD_TYPE=Release \
  -DLLVM_DIR="$LLVM_ROOT/lib/cmake/llvm" -DMLIR_DIR="$LLVM_ROOT/lib/cmake/mlir" \
  -DPython_EXECUTABLE="$(command -v "$PYC_LOCAL_PYTHON")" \
  -Dpybind11_DIR="$("$PYC_LOCAL_PYTHON" -m pybind11 --cmakedir)" -DOUT="$out"
cmake --build "$out/native" --parallel "${CMAKE_BUILD_PARALLEL_LEVEL:-4}"
