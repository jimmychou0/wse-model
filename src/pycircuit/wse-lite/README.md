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
and the external TileSim snapshot in [decision 0010](../../../docs/decisions/0010-tile-simulation.md).
With Clang 22, apply the upstream [DenseMap initialization fix](https://github.com/PTO-ISA/pyCircuit/commit/34eebd9efdd108933f7ea77df6936738a3047c8f)
to the pinned SDK before building. The additional libc++ adjustment in
decision 0010 applies to macOS.

```sh
export PYC_LOCAL_PYTHON=/path/to/venv/bin/python
export PTOAS_ROOT=/path/to/PTOAS
export LLVM_ROOT=/path/to/llvm
export TILESIM_ROOT=/path/to/tilesim-master
"$PYC_LOCAL_PYTHON" -m pip install PyYAML 'pybind11>=2.13,<4'
bash tests/test-tile.sh
```

This builds the native module once, writes inputs under `build/tile/` and
checks the 1, 3, 4 and 144 core configurations. Use the same launcher for every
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
| `direct-serial.json` | 12 batches, one transfer each | 447 | 471 |
| `direct.json` | 8 batches, local wait | 311 | 335 |
| `direct-paired.json` | 6 batches, paired diagonal transfers | 307 | 331 |
| `direct-group-wait.json` | 8 batches, group wait | 311 | 335 |
| `direct-delayed-write.json` | 8 batches, final write delayed by 2 cycles | 313 | 337 |

Times include the 35 cycles before communication starts.
[Decision 0009](../../../docs/decisions/0009-allgather-direct.md) gives
the per-core times relative to launch. In the six-batch case, both
diagonal pairs request overlapping station use. The simulator delays
one sender in each pair by 33 cycles and delivers all 12 writes.

After building once, run any deployment with the same launcher.
The benchmark above also writes traces for all five comparisons.

```sh
dir=build/tile/2x2
./tile-sim "$dir/compute.pto" "$dir/direct-paired.json" --check --trace "$dir/direct-paired.trace.json"
```
