#pragma once
#include "pycircuit_system.hpp"
#include <array>
#include <cstdint>
#include <stdexcept>
#include <string>

namespace mesh {
struct Flit {
  bool valid = false;
  std::uint32_t id = 0, offset = 0, size = 0;
  std::uint64_t address = 0;
  bool last = false, reply = false;
  std::uint16_t src = 0, dst = 0, delay = 0;
};
struct Command {
  bool valid = false;
  std::uint32_t id = 0;
  std::uint64_t address = 0;
  std::uint32_t rows = 0, row_bytes = 0, stride = 0;
  std::uint16_t delay = 0;
};
struct Input {
  Command cmd;
  std::array<Flit, 4> in{};
  std::array<unsigned, 4> space{};
  bool sink_ready = true;
};
struct Output {
  std::array<Flit, 4> out{};
  std::array<unsigned, 4> credit{};
  Flit delivered, ack, injected;
  bool accepted = false;
};

// Physical adapter only. One SimSystem must own all Node modules so checks
// precede every network-wide state commit. Low clock samples do not commit
// the router's sequential state. Transfer all link signals before the high
// step.
class Node {
  unsigned own_, columns_;
  std::uint64_t window_;
  pyc_root root_;

  template <unsigned W> static auto known(std::uint64_t value) {
    return gfsim::wire<gfsim::Bits<W>>::known(gfsim::Bits<W>{value});
  }
  template <class Wire> static auto read(const Wire &wire) {
    if (!wire.isFullyKnown())
      throw std::runtime_error("unknown flit station output");
    return wire.value();
  }
  static auto pack(const Flit &f) {
    using gfsim::Bits;
    return flit::Forward{
        Bits<1>{f.valid},
        flit::Packet{Bits<32>{f.id}, Bits<32>{f.offset}, Bits<6>{f.size},
                     Bits<64>{f.address}, Bits<1>{f.last}, Bits<1>{f.reply},
                     Bits<16>{f.src}, Bits<16>{f.dst}, Bits<16>{f.delay}}};
  }
  static Flit unpack(const flit::Forward &f) {
    const auto &p = f.packet;
    return {bool(f.valid.value()),
            std::uint32_t(p.id.value()),
            std::uint32_t(p.offset.value()),
            std::uint32_t(p.size.value()),
            p.address.value(),
            bool(p.last.value()),
            bool(p.reply.value()),
            std::uint16_t(p.src.value()),
            std::uint16_t(p.dst.value()),
            std::uint16_t(p.delay.value())};
  }

public:
  Node(unsigned own, unsigned columns, std::uint64_t window,
       gfsim::WorkExecutor *executor = nullptr)
      : own_(own), columns_(columns), window_(window),
        root_("station_" + std::to_string(own), executor) {}
  gfsim::SimModule &module() { return root_; }
  void drive(const Input &input, bool high, bool reset = false) {
    using gfsim::Bits;
    root_.pyc_7079635f636c6b = known<1>(high);
    root_.pyc_7079635f727374 = known<1>(reset);
    root_.own = known<16>(own_);
    root_.columns = known<16>(columns_);
    root_.window = known<64>(window_);
    const auto &c = input.cmd;
    root_.command = decltype(root_.command)::known(flit::Command{
        Bits<1>{c.valid}, Bits<32>{c.id}, Bits<64>{c.address}, Bits<32>{c.rows},
        Bits<32>{c.row_bytes}, Bits<32>{c.stride}, Bits<16>{c.delay}});
    root_.north = decltype(root_.north)::known(pack(input.in[0]));
    root_.east = decltype(root_.east)::known(pack(input.in[1]));
    root_.south = decltype(root_.south)::known(pack(input.in[2]));
    root_.west = decltype(root_.west)::known(pack(input.in[3]));
    root_.n_space = known<2>(input.space[0]);
    root_.e_space = known<2>(input.space[1]);
    root_.s_space = known<2>(input.space[2]);
    root_.w_space = known<2>(input.space[3]);
    root_.sink_ready = known<1>(input.sink_ready);
  }
  Output sample() const {
    Output result;
    result.out = {unpack(read(root_.result_0)), unpack(read(root_.result_1)),
                  unpack(read(root_.result_2)), unpack(read(root_.result_3))};
    auto credits = read(root_.result_4).value();
    for (unsigned i = 0; i < 4; ++i)
      result.credit[i] =
          ((credits >> i) & 1) | (((credits >> (i + 4)) & 1) << 1);
    auto status = read(root_.result_5);
    result.delivered = unpack(status.delivered);
    result.ack = unpack(status.ack);
    result.injected = unpack(status.injected);
    result.accepted = status.accepted.value();
    return result;
  }
};
} // namespace mesh
