"""Compare batch timing with and without graph reuse and event stepping."""

import argparse
import json
import math
import platform
import random
from itertools import permutations
from pathlib import Path
from statistics import median

from analysis.allgather_batch import score


def report(samples, size):
    result = {"steps_per_plan": samples[0]["steps"] / size}
    for key in ("noc_ns", "tilesim_ns", "wall_ns"):
        ms = sorted(s[key] / 1e6 for s in samples)
        result[key[:-3]] = {
            "batch_ms_median": median(ms),
            "batch_ms_p95": ms[math.ceil(0.95 * len(ms)) - 1],
            "us_per_plan": 1000 * median(ms) / size,
            "plans_per_second": size * 1000 / median(ms),
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=1000)
    parser.add_argument("--rounds", type=int, default=21)
    parser.add_argument("--out", type=Path, default=Path("build/allgather/bench/timing.json"))
    args = parser.parse_args()
    if not 1 <= args.count <= math.factorial(8) or args.rounds < 1:
        parser.error("count must be 1..40320 and rounds must be positive")
    cfg = json.loads(Path("workloads/allgather/assumptions.json").read_text())
    batches = json.loads(Path("workloads/allgather/batches.json").read_text())
    # Fixed seed. Include the original order, then vary the order of whole batches.
    orders = list(permutations(range(8)))
    sample = [orders[0], *random.Random(6).sample(orders[1:], args.count - 1)]
    plans = [[batches[i] for i in order] for order in sample]
    expected, _, captures = score(plans, cfg, events=False, reuse=False)
    if any("conflict" in s for s in expected):
        raise RuntimeError("benchmark requires complete candidates")
    modes = ["fresh", "cycles", "events"]
    runs = {mode: [] for mode in modes}
    for iteration in range(args.rounds + 1):
        modes = modes[1:] + modes[:1]
        for mode in modes:
            scores, stats, records = score(
                plans, cfg, events=mode == "events", reuse=mode != "fresh"
            )
            if records != captures or scores != expected:
                raise RuntimeError(f"{mode} changed a device boundary or a Tile timing")
            if iteration:  # Warm each mode once before recording.
                runs[mode].append(stats)
    result = {
        "count": len(plans),
        "rounds": args.rounds,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "profile": cfg,
        "reference_schedule": expected[0],
        "distinct_rank_timelines": len({tuple(r["tload"] for r in x["ranks"]) for x in expected}),
        "summary": {k: report(v, len(plans)) for k, v in runs.items()},
        "samples": runs,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result["summary"], indent=2))
    print("PASS identical boundary records and rank times", args.out)


if __name__ == "__main__":
    main()
