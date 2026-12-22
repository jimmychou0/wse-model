// Import typed SSA directly through the PTOAS Linx dialect and module verifier.
#include "PTO/IR/Linx/LinxDialect.h"
#include "mlir/Dialect/Func/IR/FuncOps.h"
#include "mlir/IR/BuiltinOps.h"
#include "mlir/Parser/Parser.h"
#include <pybind11/pybind11.h>

namespace py = pybind11;
using namespace mlir;
using namespace mlir::pto::linx;

py::dict read_linx(const std::string &path) {
  DialectRegistry registry;
  registry.insert<PTODialect, func::FuncDialect>();
  MLIRContext context(registry);
  auto module = parseSourceFile<ModuleOp>(path, &context);
  if (!module || failed(verifyModule(*module)))
    throw py::value_error("PTOAS rejected Linx IR: " + path);

  py::dict functions;
  for (auto func : module->getOps<func::FuncOp>()) {
    llvm::DenseMap<Value, unsigned> ids;
    py::list shapes, ops;
    auto add = [&](Value value, auto type) {
      ids.try_emplace(value, ids.size());
      shapes.append(py::make_tuple(type.getRows(), type.getCols()));
    };
    for (auto arg : func.getArguments())
      add(arg, cast<GMViewType>(arg.getType()));
    for (auto &op : func.getBody().front()) {
      if (auto alloc = dyn_cast<AllocTileOp>(op)) {
        auto type = cast<TileBufType>(alloc.getTile().getType());
        if (type.getLocation() != TileLocation::Local)
          throw py::value_error("shared tile timing is not configured");
        add(alloc.getTile(), type);
      } else if (!isa<func::ReturnOp>(op)) {
        // The verified straight-line dialect uses a single trailing outs
        // operand.
        py::list operands;
        for (auto operand : op.getOperands())
          operands.append(ids.at(operand));
        ops.append(py::make_tuple(op.getName().stripDialect().str(), operands));
      }
    }
    functions[py::str(func.getName().str())] =
        py::make_tuple(func.getNumArguments(), shapes, ops);
  }
  return functions;
}
