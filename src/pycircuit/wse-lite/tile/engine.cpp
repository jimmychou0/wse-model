// Architectural timing model. All edges, endpoints and costs are frozen before
// run().
#include "pycircuit_system.hpp"
#include <algorithm>
#include <bit>
#include <cstdint>
#include <map>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include <queue>
#include <tuple>
#include <vector>

namespace py = pybind11;
py::dict read_linx(const std::string &);
using Tick = int64_t;
using Id = unsigned;
using Stamp = std::tuple<Tick, Tick, Tick>; // ready, start, end

struct Burst {
  std::vector<Id> path;
  unsigned beats = 0;
  Tick latency = 0;
};

struct Task {
  int cost; // -1 delegates the ready operation to TileSim
  Id pending;
  std::vector<Id> users;
  Burst burst;
};

// One service per station per cycle, shared by injection, forwarding and
// ejection. This also excludes two simultaneous users of a directed link.
// For uniform bursts of B beats, a reservation at t blocks exactly the
// integer start times [t-B+1, t+B). Pack them to test 64 starts at a time.
// Mixed lengths and sparse time ranges use exact interval intersections.
struct Station {
  std::map<Tick, Tick> spans;
  std::vector<uint64_t> blocked;

  uint64_t word(size_t i) const { return i < blocked.size() ? blocked[i] : 0; }

  uint64_t mask(Tick start) const {
    const auto i = start / 64;
    const auto shift = start % 64;
    return (word(i) >> shift) | (shift ? word(i + 1) << (64 - shift) : 0);
  }

  void block(Tick start, Tick end) {
    blocked.resize(std::max(blocked.size(), size_t((end + 63) / 64)));
    for (Tick t = std::max<Tick>(0, start); t < end;) {
      auto len = std::min(64 - t % 64, end - t);
      blocked[t / 64] |= (UINT64_MAX >> (64 - len)) << (t % 64);
      t += len;
    }
  }

  Tick available(Tick start, unsigned beats) const {
    auto it = spans.upper_bound(start);
    if (it != spans.begin() && std::prev(it)->second > start)
      return std::prev(it)->second;
    if (it != spans.end() && it->first < start + beats)
      return it->second;
    return start;
  }

  void reserve(Tick start, unsigned beats, unsigned minimum) {
    // No future burst can fit a gap shorter than the smallest transfer
    // in this immutable graph. Coalescing avoids scanning thousands of
    // earlier reservations when a large number of senders start together.
    Tick end = start + beats;
    auto next = spans.lower_bound(start);
    if (next != spans.begin()) {
      auto prev = std::prev(next);
      if (start - prev->second < minimum) {
        start = prev->first;
        spans.erase(prev);
      }
    }
    if (next != spans.end() && next->first - end < minimum) {
      end = next->second;
      next = spans.erase(next);
    }
    spans.emplace_hint(next, start, end);
  }
};

class Engine {
  pyc_dut router;
  Id nodes, columns, payload, hop_cycles, write_cycles;
  uint64_t window;
  bool horizontal;
  std::vector<Task> tasks;
  unsigned minimum = UINT32_MAX, maximum = 0;

  Burst route(Id src, uint64_t address, Id rows, Id width) {
    using gfsim::Bits;
    Burst burst;
    const auto dst = address / window;
    if (src >= nodes || dst >= nodes || src == dst || !rows || !width ||
        uint64_t(rows) * width > window)
      throw py::value_error("invalid remote transfer");
    for (Id node = src; burst.path.size() < nodes;) {
      pyc_dut::Inputs pins{};
      pins.request = decltype(pins.request)::known(
          {Bits<16>{node}, Bits<16>{columns}, Bits<1>{horizontal},
           Bits<64>{address}, Bits<64>{window}, Bits<32>{rows}, Bits<32>{width},
           Bits<32>{payload}, Bits<32>{hop_cycles}, Bits<32>{write_cycles}});
      router.drive(pins);
      if (router.system().Step() != gfsim::SimStepResult::Running)
        throw std::runtime_error("pyCircuit hop evaluation failed");
      auto output = router.sample().result;
      if (!output.isFullyKnown())
        throw std::runtime_error("unknown router output");
      auto stage = output.value();
      burst.path.push_back(node);
      burst.beats = stage.beats.value();
      burst.latency += stage.latency.value();
      if (node == dst)
        return burst;
      node = stage.next_node.value();
      if (node >= nodes)
        break;
    }
    throw std::runtime_error("route failed to reach destination");
  }

  Tick send(const Burst &burst, std::vector<Station> &ports, Tick ready,
            bool packed) const {
    // Reserve the earliest entire continuous burst. If a downstream port is
    // busy, shift injection and recheck every previous station.
    Tick start = ready;
    if (packed) {
      for (;;) {
        uint64_t busy = 0;
        Tick t = start;
        for (auto node : burst.path) {
          busy |= ports[node].mask(t);
          if (busy == UINT64_MAX)
            break;
          t += hop_cycles;
        }
        start += std::countr_one(busy);
        if (busy != UINT64_MAX)
          break;
      }
    } else {
      for (;;) {
        Tick candidate = start;
        Tick offset = 0;
        for (auto node : burst.path) {
          auto free = ports[node].available(start + offset, burst.beats);
          candidate = std::max(candidate, free - offset);
          offset += hop_cycles;
        }
        if (candidate == start)
          break;
        start = candidate;
      }
    }
    Tick t = start;
    for (auto node : burst.path) {
      // Keep intervals as well so a transition to sparse time is exact.
      ports[node].reserve(t, burst.beats, minimum);
      if (packed)
        ports[node].block(t - burst.beats + 1, t + burst.beats);
      t += hop_cycles;
    }
    return start;
  }

public:
  Engine(Id rows, Id cols, Id bytes, Id hop, Id write, Id size, bool xy)
      : nodes(rows * cols), columns(cols), payload(bytes), hop_cycles(hop),
        write_cycles(write), window(size), horizontal(xy) {
    if (!nodes || uint64_t(rows) * cols > 65535 || !bytes || !hop || !write ||
        !size)
      throw py::value_error("invalid mesh or timing profile");
    router.system().Build();
    router.system().Reset();
  }

  void add(const std::vector<Id> &deps, int cost,
           const std::vector<uint64_t> &put) {
    if (cost < -1 || (!put.empty() && put.size() != 4))
      throw py::value_error("invalid task");
    for (Id dep : deps)
      if (dep >= tasks.size())
        throw py::value_error("invalid dependency");
    Task task{cost, Id(deps.size()), {}, {}};
    if (!put.empty()) {
      if (cost < 0 || put[0] >= nodes || put[2] > window || put[3] > window)
        throw py::value_error("invalid transfer bounds");
      task.burst = route(put[0], put[1], put[2], put[3]);
      minimum = std::min(minimum, task.burst.beats);
      maximum = std::max(maximum, task.burst.beats);
    }
    for (Id dep : deps) {
      tasks[dep].users.push_back(tasks.size());
    }
    tasks.push_back(std::move(task));
  }

  auto path(Id id) const { return tasks.at(id).burst.path; }

  py::tuple run(const py::function &schedule, bool intervals,
                bool capture) const {
    std::vector<Station> ports(nodes);
    std::vector<Id> pending;
    std::vector<Tick> release(tasks.size());
    std::vector<Stamp> times;
    using Event = std::pair<Tick, Id>;
    std::priority_queue<Event, std::vector<Event>, std::greater<>> queue;
    for (Id i = 0; i < tasks.size(); ++i) {
      pending.push_back(tasks[i].pending);
      if (!pending.back())
        queue.emplace(0, i);
    }
    if (capture)
      times.resize(tasks.size());
    Tick last = 0, wait = 0;
    bool packed = !intervals && minimum == maximum;
    Id count = 0;
    while (!queue.empty()) {
      auto [ready, i] = queue.top();
      queue.pop();
      const auto &task = tasks[i];
      Tick start = ready, end;
      if (task.cost < 0) {
        auto result = schedule(i, ready).cast<std::pair<Tick, Tick>>();
        start = result.first;
        end = result.second;
      } else if (task.burst.beats) {
        // Bound bitmap memory to about 32 MiB across the mesh.
        const Tick horizon = (32LL << 23) / nodes;
        if (std::max(last, ready) + task.burst.latency + task.burst.beats >
            horizon)
          packed = false;
        start = send(task.burst, ports, ready, packed);
        wait += start - ready;
        end = start + task.burst.beats + task.burst.latency + task.cost;
      } else {
        end = ready + task.cost;
      }
      if (start < ready || end < start)
        throw std::runtime_error("noncausal operation timing");
      if (capture)
        times[i] = {ready, start, end};
      last = std::max(last, end);
      ++count;
      for (auto user : task.users) {
        release[user] = std::max(release[user], end);
        if (--pending[user] == 0)
          queue.emplace(release[user], user);
      }
    }
    if (count != tasks.size())
      throw std::runtime_error("unresolved dependencies");
    return py::make_tuple(last, wait, times);
  }
};

PYBIND11_MODULE(tile_native, m) {
  m.def("read_linx", &read_linx);
  py::class_<Engine>(m, "Engine")
      .def(py::init<Id, Id, Id, Id, Id, Id, bool>())
      .def("add", &Engine::add)
      .def("path", &Engine::path)
      .def("run", &Engine::run);
}
