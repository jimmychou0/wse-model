#!/usr/bin/env bash
# Benchmark only the deployments emitted in this run.
set -euo pipefail
cd "$(dirname "$0")/.."
python_bin=${PYC_LOCAL_PYTHON:-python3}
results=()
for n in 1 2 12; do
  dir=build/tile/${n}x${n}
  names=$("$python_bin" workloads/tile/examples.py "$dir" --mesh "$n" "$n")
  while IFS= read -r name; do
    if [[ $n == 12 ]]; then
      flags=(--repeat 1)
    else
      flags=(--repeat 100 --trace "$dir/$name.trace.json")
    fi
    ./tile-sim "$dir/compute.pto" "$dir/$name.json" --check --rounds 21 "${flags[@]}" > "$dir/$name.timing.json"
    results+=("$dir/$name.timing.json")
  done <<< "$names"
done
"$python_bin" - "${results[@]}" <<'PY'
import json
import sys
from pathlib import Path

hashes = set()
for path in map(Path, sys.argv[1:]):
    outcome = json.loads(path.read_text())
    hashes.add(outcome["native_sha256"])
    print(path.parent.name, path.name.removesuffix(".timing.json"),
          outcome["puts"], "PUTs", outcome["cycles"], "cycles",
          "load (ms)", round(outcome["load_ms"], 3),
          "replay median (ms)", round(outcome["median_ms"], 5))
if len(hashes) != 1:
    raise SystemExit("simulator changed between runs")
print("tile_native.so SHA-256", hashes.pop())
PY
