// FP32 data for one execution. The timing engine decides when an operation
// completes and when individual PUT fragments become visible.
#pragma once

#include <pybind11/numpy.h>
#include <pybind11/stl.h>

#include <algorithm>
#include <cmath>
#include <cstring>
#include <limits>
#include <map>
#include <numeric>
#include <string>
#include <vector>

class Values {
  struct View {
    float *data = nullptr;
    size_t rows = 0, cols = 0, pitch = 0;

    float *row(size_t r) const { return data + r * pitch; }
  };

  struct Instruction {
    std::string name;
    View a, b, dst;
  };

  // Pin the per-core GM arrays and private allocations for all bound views.
  pybind11::dict buffers;
  std::map<std::pair<size_t, size_t>, std::vector<float>> tiles;
  std::vector<Instruction> code;

public:
  pybind11::dict outputs;

  Values(size_t cores, size_t window, pybind11::dict views,
         pybind11::list tasks, pybind11::dict inputs)
      : code(tasks.size()) {
    namespace py = pybind11;
    // Allocate only declared buffers, not the gaps between PGAS windows.
    for (auto [key, spec] : views) {
      if (key.cast<std::string>().find('.') != std::string::npos)
        continue;
      auto m = spec.attr("rows").cast<size_t>();
      auto n = spec.attr("cols").cast<size_t>();
      py::array_t<float> array({cores, m, n});
      std::fill_n(array.mutable_data(), array.size(),
                  std::numeric_limits<float>::quiet_NaN());
      buffers[key] = array;
    }

    auto gm = [&](const std::string &name, size_t address, bool write) {
      auto root = py::str(name.substr(0, name.find('.')));
      auto base = views[root].attr("offset").cast<size_t>();
      auto view = views[py::str(name)];
      auto array = buffers[root].cast<py::array_t<float>>();
      auto core = address / window;
      auto offset = address % window - base;
      auto width = view.attr("cols").cast<size_t>();
      auto pitch = size_t(array.shape(2));
      if (core >= cores || offset % sizeof(float) ||
          offset / sizeof(float) > pitch - width)
        throw py::value_error("invalid PGAS buffer address");
      if (write)
        outputs[root] = array;
      return View{array.mutable_data(core, 0, offset / sizeof(float)),
                  size_t(array.shape(1)), width, pitch};
    };

    for (auto [key, value] : inputs) {
      auto name = key.cast<std::string>();
      auto array = value.cast<py::array>();
      if (!array.dtype().is(py::dtype::of<float>()))
        throw py::value_error("expected float32 input for " + name);
      auto src = py::array_t<float, py::array::c_style>::ensure(array);
      auto offset = views[key].attr("offset").cast<size_t>();
      auto view = gm(name, offset, false);
      if (!src || src.ndim() != 3 || size_t(src.shape(0)) != cores ||
          size_t(src.shape(1)) != view.rows ||
          size_t(src.shape(2)) != view.cols)
        throw py::value_error("expected [cores, rows, cols] for " + name);
      for (size_t r = 0; r < cores * view.rows; ++r)
        std::copy_n(src.data() + r * view.cols, view.cols, view.row(r));
    }

    for (size_t i = 0; i < code.size(); ++i) {
      auto task = tasks[i];
      auto &op = code[i];
      op.name = task.attr("op").cast<std::string>();
      auto d = task.attr("detail").cast<py::dict>();
      if (op.name == "PUT" || op.name == "copy") {
        op.a = gm(d["source"].cast<std::string>(),
                  d["src_address"].cast<size_t>(), false);
        op.dst = gm(d["target"].cast<std::string>(),
                    d["address"].cast<size_t>(), true);
      } else if (op.name.starts_with("linx.")) {
        auto scope = d["scope"].cast<size_t>();
        auto ids = d["operands"].cast<std::vector<size_t>>();
        auto shapes =
            d["shapes"].cast<std::vector<std::pair<size_t, size_t>>>();
        auto local = [&](size_t k) {
          auto [m, n] = shapes.at(k);
          auto &tile = tiles[{scope, ids.at(k)}];
          tile.resize(m * n);
          return View{tile.data(), m, n, n};
        };
        auto global = [&](bool write) {
          auto name = d["buffer"].cast<std::string>();
          auto offset = views[py::str(name)].attr("offset").cast<size_t>();
          return gm(name, task.attr("core").cast<size_t>() * window + offset,
                    write);
        };
        op.a = op.name == "linx.tload" ? global(false) : local(0);
        if (ids.size() == 3)
          op.b = local(1);
        op.dst =
            op.name == "linx.tstore" ? global(true) : local(ids.size() - 1);
      }
    }
  }

  // A PUT holds its source until the destination write completes. A fragment
  // offset indexes packed rows. Each endpoint retains its own physical pitch.
  void deliver(size_t id, size_t offset, size_t bytes) {
    const auto &op = code.at(id);
    size_t width = op.a.cols * sizeof(float);
    size_t row = offset / width, col = offset % width;
    if (row >= op.a.rows || !bytes || bytes > width - col)
      throw std::runtime_error("PUT fragment crosses a row");
    auto src = reinterpret_cast<const char *>(op.a.row(row)) + col;
    auto dst = reinterpret_cast<char *>(op.dst.row(row)) + col;
    std::memcpy(dst, src, bytes);
  }

  void complete(size_t id) {
    auto &[name, a, b, dst] = code.at(id);
    for (size_t r = 0; r < dst.rows; ++r) {
      const float *x = a.row(r);
      float *y = dst.row(r);
      if (name == "linx.tload" || name == "linx.tstore" || name == "copy") {
        std::memmove(y, x, a.cols * sizeof(float));
      } else if (name == "linx.tmatmul") {
        std::fill_n(y, dst.cols, 0.f);
        for (size_t k = 0; k < a.cols; ++k)
          for (size_t j = 0; j < dst.cols; ++j)
            y[j] += x[k] * b.row(k)[j];
      } else if (name == "linx.tadd") {
        for (size_t j = 0; j < dst.cols; ++j)
          y[j] = x[j] + b.row(r)[j];
      } else if (name == "linx.texp") {
        for (size_t j = 0; j < dst.cols; ++j)
          y[j] = std::exp(x[j]);
      } else if (name == "linx.trowmax") {
        y[0] = *std::max_element(x, x + a.cols);
      } else if (name == "linx.trowsum") {
        y[0] = std::accumulate(x, x + a.cols, 0.f);
      } else if (name == "linx.trowexpandsub" || name == "linx.trowexpanddiv") {
        const float scalar = b.row(r)[0];
        const bool sub = name == "linx.trowexpandsub";
        for (size_t j = 0; j < dst.cols; ++j)
          y[j] = sub ? x[j] - scalar : x[j] / scalar;
      } else {
        throw std::runtime_error("unsupported numeric operation " + name);
      }
    }
  }
};

inline void bind_values(pybind11::module_ &m) {
  namespace py = pybind11;
  py::class_<Values>(m, "Values")
      .def(py::init<size_t, size_t, py::dict, py::list, py::dict>())
      .def_readonly("outputs", &Values::outputs);
}
