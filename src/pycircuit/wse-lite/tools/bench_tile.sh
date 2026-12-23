#!/usr/bin/env bash
# Each deployment uses the same native module and produces FP32 output.
set -euo pipefail
cd "$(dirname "$0")/.."
python_bin=${PYC_LOCAL_PYTHON:-python3}
results=()
for n in 1 2 12; do
  dir=build/tile/${n}x${n}
  names=$("$python_bin" workloads/tile/examples.py "$dir" --mesh "$n" "$n")
  while IFS= read -r name; do
    flags=(--check --outputs "$dir/$name.outputs.npz")
    if [[ $n != 12 ]]; then
      flags+=(--rounds 3 --trace "$dir/$name.trace.json" --flits)
    fi
    echo "Running ${n}x${n} $name" >&2
    ./tile-sim "$dir/compute.pto" "$dir/$name.json" "${flags[@]}" > "$dir/$name.timing.json"
    results+=("$dir/$name.timing.json")
  done <<< "$names"
done
"$python_bin" - "${results[@]}" <<'PY'
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, "tests")
from numerical import check_outputs, inputs_for

hashes = set()
for path in map(Path, sys.argv[1:]):
    result = json.loads(path.read_text())
    hashes.add(result["native_sha256"])
    name = path.name.removesuffix(".timing.json")
    plan = json.loads((path.parent / f"{name}.json").read_text())
    with np.load(path.parent / f"{name}.outputs.npz", allow_pickle=False) as outputs:
        check_outputs(plan, inputs_for(plan), outputs)
    print(path.parent.name, name, result["puts"], "PUTs", result["data_flits"], "flits",
          result["cycles"], "cycles", "load (ms)", round(result["load_ms"], 3),
          "run (ms)", round(result["captured_run_ms"], 3), "FP32 PASS")
if len(hashes) != 1:
    raise SystemExit("simulator changed between runs")
print("tile_native.so SHA-256", hashes.pop())
PY
