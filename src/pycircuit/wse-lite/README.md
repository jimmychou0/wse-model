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

## Execution boundary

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
later, Python with development headers, PyYAML and pybind11, and a PTOAS
checkout containing `include/PTO/IR/Linx`. Install LLVM/MLIR with
`mlir-tblgen` and the LLVM and MLIR CMake packages. The extension links the
required components and builds the Linx dialect and verifier from source.
Static libraries must be position independent. On Linux, configure the
pyCircuit SDK with `-DCMAKE_POSITION_INDEPENDENT_CODE=ON` before building it.

Tested on Linux ARM64 with Python 3.12, LLVM 22.1.8, PTOAS `f09cb9d9b`
and the external TileSim snapshot in [decision 0009](../../../docs/decisions/0009-allgather-direct.md).
With Clang 22, apply the upstream [DenseMap initialization fix](https://github.com/PTO-ISA/pyCircuit/commit/34eebd9efdd108933f7ea77df6936738a3047c8f)
to the pinned SDK before building. The additional libc++ adjustment in
decision 0009 applies to macOS.

```sh
export PYC_LOCAL_PYTHON=/path/to/venv/bin/python
export PTOAS_ROOT=/path/to/PTOAS
export LLVM_ROOT=/path/to/llvm
export TILESIM_ROOT=/path/to/tilesim-master
"$PYC_LOCAL_PYTHON" -m pip install PyYAML 'pybind11>=2.13,<4'
bash tests/test-tile.sh
```

This builds the native module once, writes inputs under `build/tile/` and
checks the 1, 4 and 144 core configurations. Use the same launcher for every
case. Run from this directory.

```sh
dir=build/tile/2x2
./tile-sim "$dir/compute.pto" "$dir/matmul.json" --check
./tile-sim "$dir/compute.pto" "$dir/direct.json" --trace "$dir/direct.trace.json"
./tile-sim "$dir/compute.pto" "$dir/ring.json" --trace "$dir/ring.trace.json"
./tile-sim build/tile/12x12/compute.pto build/tile/12x12/ring.json --check
bash tools/bench_tile.sh
```

Open a trace in [Perfetto](https://ui.perfetto.dev/). One display microsecond
represents one simulated cycle. Inspect the station lanes and a PUT's
`ready`, `wait_cycles` and `predecessors` fields. Results include all cycles
from time zero. The four-core example starts communication at cycle 35
because V can prefetch while the producer runs. Direct delivery finishes
at 311 and the last Z at 335. The ring finishes its last Z at 357.

The benchmark records the native binary hash, load time, captured run and
21 rounds of replay without capture. Each sample averages 100 runs on small
meshes or one run at 144 cores. A run resets all timing and reservations.
Changing a deployment also incurs load time. `--check` compares all task
timestamps with interval scheduling before timing. Machine parameters
are [explicit assumptions](workloads/tile/architecture.json). Use
`--machine` to select a different profile.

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
  its destination write completes.
- `id` names a completion. `after` lists earlier completions to wait for.
  A `sync` task names a delay from the machine profile and joins its
  dependencies. The input order binds versions and breaks ties between
  equally ready tasks.

The older target below remains a separate four-core, cycle-by-cycle
reference with strict conflict termination. The commands above never
invoke that target.

## Four-core direct AllGather with TileSim

The experimental `allgather` target uses a 2×2 patch, a preloaded PGAS program and
a separate TileSim event timeline. See [decision 0009](../../../docs/decisions/0009-allgather-direct.md)
for the scope and uncalibrated assumptions. The existing core and SoC targets
keep their execution models.

Use Python 3.11 with PyYAML, the built SDK above and the extracted TileSim
snapshot. The adapter imports its `core.backend.evaluation` package directly.
Run from this directory.

```sh
export PYCIRCUIT_ROOT=/path/to/pyCircuit
export PYC_LOCAL_PYTHON=/path/to/venv/bin/python
export TILESIM_ROOT=/path/to/tilesim-master
bash tests/test-allgather.sh
```

The test builds `direct.AllGather` through GFIR and the behavioral C++ emitter.
Each run compares clock-only and recorded termination, checks each cycle
against an independent path expansion, then schedules consumers from recorded
destination writes.

Each core sends its tile to three peers, for 12 unicast transfers in total.
A batch starts one or two transfers together. The next batch starts after
all writes in the current batch are visible.
The [eight-batch schedule](workloads/allgather/batches.json)
pairs the first eight transfers and sends the four diagonal transfers
individually. The six-batch schedule also pairs the diagonal transfers.
The hardware still forwards each transfer by destination address.

With a local wait, a core can load G once its own three remote writes are
visible and the notification arrives. With a group wait, every core waits
for all 12 writes. Under [the example assumptions](workloads/allgather/assumptions.json),
the following times are measured in cycles from the common launch S.

| Schedule | Wait | Last remote write | Core 3 TLOAD G | Last Z |
| --- | --- | ---: | ---: | ---: |
| 12 batches, one transfer at a time | Local | 412 | 311 | 436 |
| 8 batches, diagonal transfers sent individually | Local | 276 | 175 | 300 |
| 6 batches, two transfers per batch | Local | Node conflict at 138 | — | — |
| 8 batches, same transfers | Group | 276 | 280 | 300 |
| 8 batches, final write delayed by 2 cycles | Local | 278 | 175 | 302 |

In batch 5 of the six-batch schedule, 0 → 3 and 1 → 2 each need to
forward through the other sender's node. Injection and forwarding exceed
the assumed capacity at (0,0) and (0,1). The simulation stops at the first
conflict. It does not estimate a completion time for this schedule.

Inspect `build/allgather/results/summary.json` for all ranks, each flow's first
destination offset and fault details. The CSV columns for injection, forwarding
and ejection are node bit masks. Each write records its source byte offset,
absolute destination address, payload size and tail flag. TileSim event files
(`*.tiles.json`) use absolute cycles. Subtract the case's `S` for comparison
with the CSV and the table. The two wait policies for eight batches
reuse the same `8-batches-local-wait.csv`.

To try another compiler schedule, supply a JSON list of batches in
[the example format](workloads/allgather/batches.json). Include each of the twelve
ordered pairs once and at most two transfers per batch, with distinct sources
and destinations. To calibrate the model separately, pass a copy of the
assumptions file. Custom runs retain the cycle and conservation checks and
skip the fixed example's golden times.

```sh
bash tests/test-allgather.sh --no-build --batches workloads/allgather/batches.json --out build/allgather/custom
bash tests/test-allgather.sh --no-build --profile workloads/allgather/assumptions.json --out build/allgather/profile
```

### Inspecting the AllGather timeline in Perfetto

Open `build/allgather/results/8-batches-local-wait.trace.json` in [Perfetto](https://ui.perfetto.dev/)
with **Open trace file**, then expand all track groups. Each verification
case exports a Chrome JSON trace from its recorded NoC and TileSim events.
The display uses **1 µs per simulated cycle**. With the example profile,
launch S appears at 44 µs. Select a slice to inspect its cycle offsets from
S. A NoC sample at cycle t covers the interval from S + t − 1 to S + t.

- **NoC A/B** span first injection through tail visibility or a fault.
  The four node tracks show injection, forwarding and ejection separately.
- **Core 0–3** show Tile operations and waits. The TileSim control tracks
  show publication, issue and synchronization. Select a PUT to follow
  its dependency into the receiver or the group barrier.
- Compare Core 3's `TLOAD G` with `8-batches-group-wait.trace.json`.
  With local waits, Core 3 starts its load 105 cycles earlier and then
  waits for permission to store from S + 190 to S + 276. The last core
  still finishes at S + 300.
- Open `6-batches-local-wait.trace.json` to inspect both `CONFLICT` slices
  at S + 138.

The verification run exports traces outside the compiler search benchmark.
Use the benchmark below for elapsed host time.

### Measuring compiler search throughput

After building the current target, run the benchmark from this directory
with the same environment. The default uses 1,000 distinct permutations of
the eight batches in the example schedule. Each plan sends all twelve
transfers. The benchmark rotates run order and measures 21 rounds after
a warmup for each mode.

```sh
bash tests/test-allgather.sh --no-build --bench --count 1000 --rounds 21
```

| Mode | TileSim | pyCircuit network |
| --- | --- | --- |
| `fresh` | New graph and producer schedule per candidate | One step per cycle |
| `cycles` | Reuse the graph and state at S | One step per cycle |
| `events` | Same reuse, reschedule consumers on every candidate | Visit possible contention and completion times |

Each mode runs one C++ process per set of plans, resetting the component
between images. Results must agree on sampled tail and fault records and all
rank timings. The `wall` section of `build/allgather/bench/timing.json` includes
image construction, device process startup, preload, execution, boundary
record I/O, decoding and TileSim scoring. It excludes Python imports, candidate
generation, compilation, comparisons and file export. P95 is over whole batches.
The original verification command retains full CSV and per-byte checking.

For custom plans, `analysis.allgather_batch.score(plans, config)` takes a list of
batch tables and one assumptions dictionary. It returns results in order,
timing statistics, and the device's boundary records. A conflict has no
completion score. Only reuse a producer schedule when the workload, resource
model and wait scope are fixed. See [the event assumptions](../../../docs/decisions/0009-allgather-direct.md).
