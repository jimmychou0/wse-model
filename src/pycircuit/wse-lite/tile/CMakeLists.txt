cmake_minimum_required(VERSION 3.20)
project(WSETile LANGUAGES C CXX)

find_package(Python REQUIRED COMPONENTS Interpreter Development.Module)
find_package(pybind11 CONFIG REQUIRED)
find_package(MLIR CONFIG REQUIRED)
find_package(Threads REQUIRED)

set(linx "$ENV{PTOAS_ROOT}/lib/PTO/IR/Linx")
set(dialect "${linx}/LinxDialect.cpp" "${linx}/LinxTypes.cpp" "${linx}/LinxVerification.cpp")
# Match the LLVM build for the dialect. The Python bindings require RTTI.
if(NOT LLVM_ENABLE_RTTI)
  set_source_files_properties(${dialect} PROPERTIES COMPILE_OPTIONS -fno-rtti)
endif()

file(STRINGS "${OUT}/behavioral/sources.rsp" generated)
pybind11_add_module(tile_native NO_EXTRAS linx.cpp engine.cpp ${generated} ${dialect})
set_target_properties(tile_native PROPERTIES LIBRARY_OUTPUT_DIRECTORY "${OUT}" SUFFIX ".so")
target_compile_features(tile_native PRIVATE cxx_std_20)
target_include_directories(tile_native PRIVATE
  "${OUT}" "${OUT}/behavioral" "$ENV{PYC_LOCAL_ROOT}/include" "$ENV{PTOAS_ROOT}/include"
  ${MLIR_INCLUDE_DIRS} ${LLVM_INCLUDE_DIRS})
target_link_libraries(tile_native PRIVATE
  "$ENV{PYC_BUILD_DIR}/runtime/libpyc6_runtime.a" Threads::Threads
  MLIRParser MLIRIR MLIRFuncDialect MLIRSideEffectInterfaces)
