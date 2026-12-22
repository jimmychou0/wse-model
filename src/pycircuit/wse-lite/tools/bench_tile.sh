#!/usr/bin/env bash
# Run the same executable on every deployment. Time loaded graph replay only.
set -euo pipefail
cd "$(dirname "$0")/.."
python_bin=${PYC_LOCAL_PYTHON:-python3}
for n in 1 2 12; do
  dir=build/tile/${n}x${n}
  "$python_bin" workloads/tile/examples.py "$dir" --mesh "$n" "$n"
  for name in matmul direct ring; do
    if [[ $n == 1 && $name != matmul ]]; then continue; fi
    flags=(--repeat 100)
    if [[ $n == 12 ]]; then
      flags=(--repeat 1)
    else
      flags+=(--trace "$dir/$name.trace.json")
    fi
    ./tile-sim "$dir/compute.pto" "$dir/$name.json" --check --rounds 21 "${flags[@]}" > "$dir/$name.timing.json"
  done
done
"$python_bin" - <<'PY'
import json
from pathlib import Path

hashes=set()
for shape in ("1x1","2x2","12x12"):
    for name in ("matmul","direct","ring"):
        if shape=="1x1" and name!="matmul":
            continue
        outcome=json.loads((Path("build/tile")/shape/f"{name}.timing.json").read_text())
        hashes.add(outcome["native_sha256"])
        print(shape, name, outcome["puts"], "PUTs", outcome["cycles"], "cycles",
              "load (ms)",round(outcome["load_ms"],3),
              "replay median (ms)",round(outcome["median_ms"],5))
if len(hashes)!=1:
    raise SystemExit("simulator changed between runs")
print("tile_native.so SHA-256",hashes.pop())
PY
