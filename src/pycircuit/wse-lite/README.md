# WSE-Lite replay on pyCircuit

Use the pyCircuit checkout pinned in [pycircuit.lock.json](pycircuit.lock.json).
Set `PYCIRCUIT_ROOT` to that checkout and `PYC_BUILD_DIR` to its native build
if it lives outside the default `.pycircuit_out/build` directory. The generated
C++ simulator needs a C++20 compiler and a process stack limit that permits
64 MiB for transactional table updates.

```sh
bash test.sh --target core
bash test.sh --target soc
bash tests/test-node.sh
bash test.sh --no-build --case workloads/ffn_allgather --trace build/ffn.json
bash test.sh --no-build --case workloads/ffn_allgather --clock-only
```

## Execution boundary for core and soc replay

[Decision 0008](../../../docs/decisions/0008-wse-lite-execution-boundary.md)
assigns all microarchitectural state transitions to the pyCircuit device.

| Component | Responsibility |
| --- | --- |
| `loader/` | Decode and validate the static program, receive counts, POST operands and CalReg maintenance images. |
| `driver/` | Reset, preload, start once, advance the clock and exit on completion, fault or a requested cycle limit. |
| `model/` | Fetch, issue, synchronization, memory visibility, DMA, network arbitration, Calendar launch and retirement, device completion. |
| `interface/` | Map generated ports, recognize terminal faults and optionally record changes to sampled pins. |
| `analysis/` | Replay samples in a separate process for reference checks, statistics and Chrome traces. |
| `run.py` | Prepare the input, wait for the simulator to exit, then run any requested analysis. The original `driver/pypto.py` command forwards here. |

Startup seals the load ports until reset. The simulator discards its decoded
host image before the first execution cycle. During execution only the clock
changes. Unknown control values, device faults and simultaneous writes to one
Sync SRAM word abort execution. The current interface checks the last condition
before the rising edge. It cannot choose a winning write or supply read data.

## Running and recording

Default replay prints a benchmark line. `--clock-only` is retained as an
explicit spelling of this mode. Use `--max-cycles N` to bound a potentially
deadlocked input. Without this option the driver waits for completion or a
fault. The old observer-based progress watchdog has been removed.

```sh
# Build the simulator by itself. No analysis sources are required.
bash build.sh --target soc --sim-only
python3 run.py workloads/mixed --max-cycles 200

# Build both executables. These examples use the same build.
bash build.sh --target soc
python3 run.py workloads/mixed --verify
python3 run.py workloads/mixed --trace build/mixed.json
python3 run.py workloads/mixed --record build/mixed-samples
build/behavioral/wse-analyze build/mixed-samples build/replayed.json
```

`--verify` and `--trace` record to a temporary directory by default.
`--record DIR` keeps the immutable input and sampled output blocks in a new
directory. This option alone skips analysis. Use the matching build of
`wse-analyze` on trusted local captures. The binary records use the native
output layout and are specific to that build and target. For standalone runs,
use `--target core --core-id N` and `build/core/behavioral/wse-analyze`.

`setup_cycles` includes reset, preload and start. `cycles` counts execution
from cycle 1 through observed completion, including device-side CalReg
installation. `wall_seconds` covers execution and optional capture I/O.
It excludes image preparation, initialization and offline analysis.

## Simulation scope

- This target uses the 40-node mesh. The standalone core uses a pyCircuit
  test peer for GET responses and PUT acknowledgements. Flags produced by
  omitted cores are treated as external completions in standalone mode.
- The preload format has 4,096 addresses. Each PE can load 4,095 decoded
  instructions followed by a halt. The maintenance image can hold 4,095
  entries followed by an empty entry. The loader rejects overflow. These
  are simulator limits. The PE PC remains 32 bits.
- Sync SRAM retains the ideal 512 KiB multiport model. Reads see the last
  committed state. SIGNAL and DMA notifications become visible on the next
  cycle. `scripts/sync_ports.py` generates the fixed pyCircuit ports at build
  time for the selected target.

## Tile simulation from PTOAS Linx IR

Use this target for Matmul, direct AllGather, ring AllGather and other
straight-line Linx programs. The executable takes a verified Linx module
and a static deployment. It does not select an operator by name.
[Decision 0010](../../../docs/decisions/0010-tile-simulation.md) explains
the timing assumptions and the replaceable core interface.

Set the pyCircuit environment above. The Tile build needs CMake 3.20 or
later, Python with development headers, NumPy, PyYAML, pybind11 and a PTOAS
checkout containing `include/PTO/IR/Linx`. Install LLVM/MLIR with
`mlir-tblgen` and the LLVM and MLIR CMake packages. The extension links the
required components and builds the Linx dialect and verifier from source.
Static libraries must be position independent. On Linux, configure the
pyCircuit SDK with `-DCMAKE_POSITION_INDEPENDENT_CODE=ON` before building it.

Tested on Linux ARM64 with Python 3.12, LLVM 22.1.8, PTOAS `f09cb9d9b`
and the external TileSim snapshot in [decision 0010](../../../docs/decisions/0010-tile-simulation.md).
With Clang 22, apply the upstream [DenseMap initialization fix](https://github.com/PTO-ISA/pyCircuit/commit/34eebd9efdd108933f7ea77df6936738a3047c8f)
to the pinned SDK before building. The additional libc++ adjustment in
decision 0010 applies to macOS.

```sh
export PYC_LOCAL_PYTHON=/path/to/venv/bin/python
export PTOAS_ROOT=/path/to/PTOAS
export LLVM_ROOT=/path/to/llvm
export TILESIM_ROOT=/path/to/tilesim-master
"$PYC_LOCAL_PYTHON" -m pip install numpy PyYAML 'pybind11>=2.13,<4'
bash tests/test-tile.sh
```

The target is **144 active cores**. The test uses a uniform 12×12 logical
mesh and makes no claim about physical reticle boundaries or inter-reticle
link timing. The full suite builds one native module, then checks Softmax,
a three-core receive/add/forward chain, and 1, 4 and 144 core deployments.
Use `bash tests/test-tile.sh --quick` to omit only the 144-core runs.
Use `--no-build` before `--quick` to reuse an existing build.

Run from this directory. The example generator defaults to 12×12.
A deployment change needs no rebuild.

```sh
dir=build/tile/12x12
"$PYC_LOCAL_PYTHON" workloads/tile/examples.py "$dir"
./tile-sim "$dir/compute.pto" "$dir/direct.json" --check --outputs "$dir/direct.npz"
./tile-sim "$dir/compute.pto" "$dir/ring.json" --check --outputs "$dir/ring.npz"
bash tools/bench_tile.sh
```

### Simulation and checks

- The [TileSim adapter](tile/tilesim_adapter.py) schedules Tile resources.
  At completion the [C++ executor](tile/values.hpp) runs FP32 operations.
  The [profile](workloads/tile/architecture.json) supplies assumed operation
  and synchronization costs. The matrix multiply latency stays fixed even
  when K changes. Use `--machine` to load another profile.
- The [pyCircuit station](model/soc/flit.py) splits each PUT into at most
  52 bytes per flit within a row. Each station uses the [same arbiter](model/soc/arbitrate.py)
  as the original Router, XY forwarding, separate request and reply queues,
  and backpressure. [Network constants](model/config.py) are build inputs.
  The PUT endpoint adapts PR #6 for strided views and 16-bit logical core IDs.
  It allows eight outstanding PUTs per source. It omits GET and Calendar.
- The generated network carries the identity, byte range and address of
  each flit. The executor holds the source data stable and copies those
  bytes on each actual destination write. The visible tail releases readers.
  An ACK travels back to the source and releases a slot. `cycles` ends at
  the final task, `drained` includes outstanding ACKs. `sum_put_wait_cycles`
  adds the per-command waits for source acceptance across all cores.
- `--inputs` reads an NPZ with one float32 array per initial view, shaped
  `[cores, rows, cols]`. Without it the launcher generates seed-42 inputs.
  `--outputs` saves all written root buffers in that format. Uninitialized
  elements remain NaN. `--check` tests causality, remote byte counts and
  ACK counts. `--expected` additionally compares named arrays from a reference
  NPZ with relative tolerance 1e-5 and absolute tolerance 1e-6.
- The [test oracle](tests/numerical.py) computes Y, G and Z independently
  from the original operands. It compares every FP32 element exactly on
  the supplied matrix workloads and uses tolerance for Softmax.
  The benchmark checks all saved arrays, reports load and execution times
  separately and records the native module hash. It runs each large case
  once and replays small cases three times with tracing disabled. All
  executions use identical network and numerical semantics.

### Supplying a program

[The example generator](workloads/tile/examples.py) only writes inputs.
Start with [a Linx function](workloads/tile/matmul.pto) and a deployment
like the following. The loader accepts the verified single-block Local
FP32 subset. Cross-core placement and synchronization come from JSON.

```json
{
  "mesh": [1, 1],
  "buffers": {"X": [0, 16, 64, 1], "W": [4096, 64, 16, 1], "Y": [8192, 16, 16, 1]},
  "initial": ["X", "W"],
  "tasks": [{"core": 0, "call": "mm", "args": ["X", "W", "Y"]}]
}
```

- `mesh` gives rows and columns. Physical cores are numbered in row-major
  order. Each core has the same named views in its own PGAS window.
  A buffer specifies byte offset, rows, columns and column partition count.
  For example, `G.2` addresses partition 2 of G. A whole-view read waits
  for every partition. Initial views are available on every core.
- `call` binds a Linx function by position. Read and write dependencies
  follow the operands and the current version of each allocation.
  A `gates` map can require a named event before using a given argument.
- `transfer` takes source core, source view, destination core and destination
  view. Local copies use the core. Remote copies use a PUT. Both views
  must match in shape. A receiver can forward a partition as soon as
  its destination write completes. An optional `delay` on a remote transfer
  adds cycles before the final write becomes visible.
- `id` names a completion. `after` lists earlier completions to wait for.
  A `sync` task names a delay from the machine profile and joins its
  dependencies. The input order binds versions and breaks ties between
  equally ready tasks.

### Four-core AllGather workloads

The [example generator](workloads/tile/examples.py) writes five direct
deployments under `build/tile/2x2/`. They share `compute.pto` and the same
machine profile. Only the batch boundaries, wait scope or final write delay
change. The [eight-batch input](workloads/tile/allgather-batches.json)
lists the source and destination of each transfer.

| Deployment | Schedule | Last remote write | Last Z |
| --- | --- | ---: | ---: |
| `direct-serial.json` | 12 batches, one transfer each | 459 | 483 |
| `direct.json` | 8 batches, local wait | 319 | 343 |
| `direct-paired.json` | 6 batches, paired diagonal transfers | 247 | 271 |
| `direct-group-wait.json` | 8 batches, group wait | 319 | 343 |
| `direct-delayed-write.json` | 8 batches, final write delayed by 2 cycles | 321 | 345 |

Times include the 35 cycles before communication starts.
[Decision 0009](../../../docs/decisions/0009-allgather-direct.md) lists when
each core can read G. In the six-batch case, the two diagonal transfers
share routers but use different outputs and can advance together.

```sh
dir=build/tile/2x2
"$PYC_LOCAL_PYTHON" workloads/tile/examples.py "$dir" --mesh 2 2
./tile-sim "$dir/compute.pto" "$dir/direct-paired.json" --check \
  --trace "$dir/direct-paired.trace.json" --flits --outputs "$dir/paired.npz"
```

Open the trace in [Perfetto](https://ui.perfetto.dev/). One displayed
microsecond represents one simulated cycle. `--trace` shows tasks and
dependency flows. `--flits` adds actual port activity (`data`, `reply`),
destination writes (`write`) and ACK receipts (`ack`). The four-core
trace contains 384 data writes and 12 ACK receipts. Full port traces for
144 cores can contain millions of events, so the benchmark records those
lanes only for small meshes.
