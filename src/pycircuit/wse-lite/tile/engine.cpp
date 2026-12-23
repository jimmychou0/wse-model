// A Linx completion may enable a PUT. Only a write observed on the generated
// destination can release a remote reader. All cores share the same timebase.
#include "station.hpp"
#include "values.hpp"

#include <algorithm>
#include <array>
#include <cstdint>
#include <deque>
#include <memory>
#include <queue>
#include <tuple>
#include <vector>

namespace py = pybind11;
using namespace pybind11::literals;
py::dict read_linx(const std::string &);
using Tick = int64_t;
using Id = unsigned;
using Stamp = std::tuple<Tick, Tick, Tick>; // ready, start, completion
using Event = std::pair<Tick, Id>;
using Queue = std::priority_queue<Event, std::vector<Event>, std::greater<>>;

struct Task {
  int cost; // -1 asks the core for a resource reservation
  Id pending;
  std::vector<Id> users;
  Id source = 0;
  mesh::Command put{};
};

// One elaboration, distinct storage for each station. All directions use the
// same clock. Credits come from committed ingress FIFO occupancy. Link data
// is combinational up to that FIFO, which supplies the one-cycle link delay.
class Fabric {
  struct Link {
    Id from, port, to, opposite;
  };
  std::deque<mesh::Node> nodes;
  std::vector<Link> links;
  std::vector<mesh::Input> pins;
  std::vector<mesh::Output> observed;
  struct Network : gfsim::SimSystem {
    bool Precheck() noexcept override { return true; }
  } system;

  void sample(bool high, bool reset = false) {
    for (Id i = 0; i < nodes.size(); ++i)
      nodes[i].drive(pins[i], high, reset);
    if (system.Step() != gfsim::SimStepResult::Running)
      throw std::runtime_error("NoC step failed: " +
                               std::string(system.failureInfo().message));
    if (!reset && !high)
      for (Id i = 0; i < nodes.size(); ++i)
        observed[i] = nodes[i].sample();
  }

public:
  Fabric(Id rows, Id cols, uint64_t window)
      : pins(rows * cols), observed(rows * cols) {
    for (Id i = 0; i < rows * cols; ++i) {
      nodes.emplace_back(i, cols, window);
      if (!system.AddModule(nodes.back().module()))
        throw std::runtime_error("failed to attach NoC station");
      if (i >= cols)
        links.push_back({i, 0, i - cols, 2});
      if ((i + 1) % cols)
        links.push_back({i, 1, i + 1, 3});
      if (i + cols < rows * cols)
        links.push_back({i, 2, i + cols, 0});
      if (i % cols)
        links.push_back({i, 3, i - 1, 1});
    }
    system.Build();
    system.Reset();
    sample(false, true);
    sample(true, true);
  }

  const auto &step(const std::vector<std::deque<Id>> &commands,
                   const std::vector<Task> &tasks) {
    for (Id i = 0; i < nodes.size(); ++i) {
      pins[i] = {};
      if (!commands[i].empty())
        pins[i].cmd = tasks[commands[i].front()].put;
    }
    sample(false);
    for (const auto &w : links)
      pins[w.from].space[w.port] = observed[w.to].credit[w.opposite];
    sample(false);
    for (const auto &w : links)
      pins[w.to].in[w.opposite] = observed[w.from].out[w.port];
    sample(true);
    return observed;
  }
};

struct Receipt {
  Id bytes = 0;
  bool accepted = false, visible = false, acked = false;
};

class Engine {
  Id rows, cols;
  uint64_t window;
  std::vector<Task> tasks;
  // Time, node, output (N/E/S/W/write/ack), task, byte offset, size, ACK, tail.
  using Sample = std::tuple<Tick, Id, Id, Id, Id, Id, bool, bool>;
  std::vector<Sample> samples;
  std::vector<std::vector<Id>> paths;

public:
  bool record_flits = false;
  py::dict stats;
  Engine(Id r, Id c, uint64_t bytes) : rows(r), cols(c), window(bytes) {
    if (!r || !c || uint64_t(r) * c > 65535 || !bytes ||
        bytes > UINT64_MAX / (r * c))
      throw py::value_error("invalid mesh or PGAS address window");
  }

  void add(const std::vector<Id> &deps, int cost,
           const std::vector<uint64_t> &put) {
    Id id = tasks.size();
    Task task{cost, Id(deps.size()), {}};
    if (!put.empty()) {
      if (put.size() != 5 || cost < 0 || cost > UINT16_MAX)
        throw py::value_error("invalid PUT descriptor");
      auto src = put[0], addr = put[1], height = put[2], width = put[3],
           stride = put[4];
      if (src >= rows * cols || addr / window >= rows * cols ||
          src == addr / window || !height || !width || width > stride ||
          height > UINT32_MAX || stride > UINT32_MAX ||
          height * width > UINT32_MAX ||
          (height - 1) * stride + width > window - addr % window)
        throw py::value_error("PUT outside PGAS window");
      task.source = src;
      task.put = {true,      id,         addr,          Id(height),
                  Id(width), Id(stride), uint16_t(cost)};
    }
    for (Id dep : deps) {
      if (dep >= id)
        throw py::value_error("invalid task dependency");
      tasks[dep].users.push_back(id);
    }
    tasks.push_back(std::move(task));
  }

  const auto &flits() const { return samples; }
  const auto &path(Id id) const { return paths.at(id); }

  py::tuple run(const py::function &schedule, bool capture, Values &values) {
    const Id count = rows * cols;
    std::vector<std::deque<Id>> commands(count);
    std::unique_ptr<Fabric> fabric;
    std::vector<Id> pending;
    std::vector<Stamp> times(tasks.size());
    std::vector<Receipt> receipts(tasks.size());
    samples.clear();
    paths.assign(tasks.size(), {});
    Queue ready, done;
    for (Id i = 0; i < tasks.size(); ++i) {
      pending.push_back(tasks[i].pending);
      if (!pending.back())
        ready.emplace(0, i);
    }

    Tick now = 0, wait = 0, last = 0, idle = 0;
    Id completed = 0, outstanding = 0;
    uint64_t injected = 0, delivered = 0, bytes = 0, hops = 0, acks = 0,
             response_hops = 0;
    auto complete = [&](Id id) {
      if (tasks[id].cost < 0)
        values.complete(id);
      ++completed;
      last = now;
      for (auto next : tasks[id].users)
        if (!--pending[next])
          ready.emplace(now, next);
    };

    while (completed < tasks.size() || outstanding) {
      // No device cycles can affect the result while the entire NoC is idle.
      if (!outstanding && ready.empty()) {
        if (done.empty())
          throw std::runtime_error("unresolved dependencies");
        now = done.top().first;
      }
      while (!done.empty() && done.top().first == now) {
        auto id = done.top().second;
        done.pop();
        complete(id);
      }
      while (!ready.empty()) {
        auto [release, id] = ready.top();
        ready.pop();
        const auto &task = tasks[id];
        auto &[at, start, end] = times[id];
        at = release;
        if (task.put.valid) {
          commands[task.source].push_back(id);
          ++outstanding;
          continue;
        }
        start = at;
        if (task.cost < 0)
          std::tie(start, end) = schedule(id, at).cast<std::pair<Tick, Tick>>();
        else
          end = at + task.cost;
        if (start < at || end < start)
          throw std::runtime_error("noncausal tile timing");
        if (end == now)
          complete(id);
        else
          done.emplace(end, id);
      }
      if (!outstanding)
        continue;

      if (!fabric)
        fabric = std::make_unique<Fabric>(rows, cols, window);
      const auto &ports = fabric->step(commands, tasks);
      bool progress = false;
      for (Id node = 0; node < count; ++node) {
        const auto &port = ports[node];
        if (port.accepted) {
          const Id id = commands[node].front();
          commands[node].pop_front();
          receipts[id].accepted = true;
          std::get<1>(times[id]) = now;
          wait += now - std::get<0>(times[id]);
          progress = true;
        }
        injected += port.injected.valid;
        auto record = [&](Id side, const mesh::Flit &f) {
          progress = true;
          if (record_flits)
            samples.emplace_back(now, node, side, f.id, f.offset, f.size,
                                 f.reply, f.last);
        };
        for (Id side = 0; side < 4; ++side) {
          const auto &f = port.out[side];
          if (!f.valid)
            continue;
          record(side, f);
          if (f.reply)
            ++response_hops;
          else {
            ++hops;
            if (capture && f.offset == 0)
              paths.at(f.id).push_back(node);
          }
        }
        const auto &f = port.delivered;
        if (f.valid) {
          record(4, f);
          auto &r = receipts.at(f.id);
          const auto &task = tasks[f.id];
          const auto &put = task.put;
          if (!r.accepted || r.visible || f.reply ||
              node != put.address / window || f.src != task.source ||
              f.dst != node || !f.size || f.offset != r.bytes ||
              f.address !=
                  put.address +
                      (uint64_t(f.offset) / put.row_bytes) * put.stride +
                      f.offset % put.row_bytes ||
              f.size > put.row_bytes - f.offset % put.row_bytes)
            throw std::runtime_error(
                "misrouted, out-of-order or duplicate PUT fragment");
          if (capture && !f.offset)
            paths[f.id].push_back(node);
          values.deliver(f.id, f.offset, f.size);
          r.bytes += f.size;
          bytes += f.size;
          ++delivered;
          if (f.last != (r.bytes == put.rows * put.row_bytes))
            throw std::runtime_error("incorrect tail on PGAS write");
          if (f.last) {
            r.visible = true;
            std::get<2>(times[f.id]) = now + 1;
            done.emplace(now + 1, f.id);
          }
        }
        const auto &ack = port.ack;
        if (ack.valid) {
          record(5, ack);
          auto &r = receipts.at(ack.id);
          if (!ack.reply || !r.visible || r.acked ||
              tasks[ack.id].source != node)
            throw std::runtime_error("invalid PUT acknowledgement");
          r.acked = true;
          --outstanding;
          ++acks;
        }
      }
      idle = progress ? 0 : idle + 1;
      if (idle > UINT16_MAX + 8)
        throw std::runtime_error("stalled NoC");
      ++now;
    }
    if (injected != delivered)
      throw std::runtime_error("flit conservation failure");
    stats = py::dict("data_flits"_a = delivered, "data_hops"_a = hops,
                     "ack_hops"_a = response_hops, "acks"_a = acks,
                     "remote_bytes"_a = bytes, "drained"_a = now);
    if (!capture)
      times.clear();
    return py::make_tuple(last, wait, times);
  }
};

PYBIND11_MODULE(tile_native, m) {
  bind_values(m);
  m.def("read_linx", &read_linx);
  py::class_<Engine>(m, "Engine")
      .def(py::init<Id, Id, uint64_t>())
      .def("add", &Engine::add)
      .def("run", &Engine::run)
      .def("path", &Engine::path)
      .def("flits", &Engine::flits)
      .def_readwrite("record_flits", &Engine::record_flits)
      .def_readonly("stats", &Engine::stats);
}
