// Boot a generated WSE-Lite component once, then only clock and sample it.
#include "component.hpp"
#include <string_view>

namespace {
template <unsigned Width> auto read_bits() {
  unsigned value;
  require(bool(std::cin >> value) && value < (1ull << Width), "invalid image");
  return Bits<Width>{value};
}

direct::Put read_put() {
  return {read_bits<2>(), read_bits<32>(), read_bits<8>()};
}

void start(Component &sim, bool events) {
  auto &pins = sim.pins;
  pins.boot = decltype(pins.boot)::known({});
  pins.data = decltype(pins.data)::known({});
  pins.profile = decltype(pins.profile)::known(
      {read_bits<4>(), read_bits<1>(), read_bits<2>(), read_bits<7>(),
       read_bits<8>(), read_bits<8>(), read_bits<15>(), Bits<1>{events}});
  sim.reset();
  const auto count = read_bits<4>().value();
  require(count && count <= 12, "batch table size");
  for (unsigned i = 0; i < count; ++i) {
    auto dual = read_bits<1>();
    pins.boot = decltype(pins.boot)::known({Bits<1>{1}, Bits<12>{i}, {}, {}});
    pins.data = decltype(pins.data)::known(
        {read_put(), dual.value() ? read_put() : direct::Put{}, dual,
         Bits<1>{i + 1 == count}});
    sim.cycle();
  }
  pins.data = decltype(pins.data)::known({});
  pins.profile = decltype(pins.profile)::known({});
  pins.boot = decltype(pins.boot)::known({{}, {}, Bits<1>{1}, {}});
  sim.cycle();
  pins.boot = decltype(pins.boot)::known({});
}

void record(const direct::Stream &s) {
  std::cout << ',' << s.inject.value() << ',' << s.forward.value() << ','
            << s.eject.value() << ',' << s.src_offset.value() << ','
            << s.address.value() << ',' << s.size.value() << ','
            << s.tail.value();
}
// Both batch modes export exactly the same records. Only the device advances
// virtual time. Reset separates successive images.
int run(Component &sim, bool capture, bool batch, bool events,
        unsigned long long &steps) {
  start(sim, events);
  // Above the maximum 12 batches of 1024 beats + two hops and write delays.
  for (unsigned i = 1; i <= 32768; ++i) {
    const auto out = sim.cycle();
    require(out.result_0.isFullyKnown() && out.result_1.isFullyKnown() &&
                out.result_2.isFullyKnown() && out.result_3.isFullyKnown() &&
                out.result_4.isFullyKnown() && out.result_5.isFullyKnown() &&
                out.result_6.isFullyKnown(),
            "unknown device output");
    const auto t = out.result_6.value().value();
    require(events || t == i, "dense clock mismatch");
    const auto over = out.result_3.value().value();
    const auto link = out.result_4.value().value();
    const auto done = out.result_5.value().value();
    const bool tail =
        out.result_1.value().tail.value() || out.result_2.value().tail.value();
    if (capture && (!batch || tail || over || link || done)) {
      std::cout << t << ',' << out.result_0.value().value();
      record(out.result_1.value());
      record(out.result_2.value());
      std::cout << ',' << over << ',' << link << ',' << done << '\n';
    }
    if (over || link || done) {
      if (!capture)
        std::cout << t << '\n';
      steps += i;
      return over || link ? 2 : 0;
    }
  }
  throw std::runtime_error("AllGather cycle limit");
}
} // namespace

int main(int argc, char **argv) try {
  std::ios::sync_with_stdio(false);
  std::cin.tie(nullptr);
  const std::string_view mode = argc == 1 ? "" : argv[1];
  const bool events = mode == "--batch-events";
  const bool batch = events || mode == "--batch-cycles";
  require(argc <= 2 && (batch || mode.empty() || mode == "--clock-only"),
          "expected [--clock-only|--batch-cycles|--batch-events]");
  Component sim;
  unsigned long long steps = 0;
  if (!batch)
    return run(sim, mode.empty(), false, false, steps);
  while (std::cin >> std::ws && !std::cin.eof())
    run(sim, true, true, events, steps); // A conflict ends only its own image.
  std::cerr << "steps " << steps << '\n';
  return 0;
} catch (const std::exception &e) {
  std::cerr << e.what() << '\n';
  return 1;
}
