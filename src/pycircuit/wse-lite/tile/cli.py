"""Run a verified PTOAS Linx module, deployment and timing profile."""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from statistics import median
from time import perf_counter_ns

import tile_native

from .program import Program
from .trace import export


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ir", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument(
        "--machine",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "workloads/tile/architecture.json",
    )
    parser.add_argument("--trace", type=Path)
    parser.add_argument(
        "--check", action="store_true", help="compare all event times with interval reservations"
    )
    parser.add_argument("--rounds", type=int, default=0)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    if args.rounds < 0 or args.repeat < 1:
        parser.error("expected nonnegative rounds and positive repeat")
    start = perf_counter_ns()
    plan = json.loads(args.deployment.read_text())
    machine = json.loads(args.machine.read_text())
    program = Program(args.ir, plan, machine)
    loaded = perf_counter_ns()
    result = program.run()
    stop = perf_counter_ns()
    if args.check and program.run(intervals=True) != result:
        raise RuntimeError("reservation algorithms disagree")
    cycles, stall, times = result
    puts = [t for t in program.tasks if t.op == "PUT"]
    summary = {
        "native_sha256": hashlib.sha256(Path(tile_native.__file__).read_bytes()).hexdigest(),
        "mesh": plan["mesh"],
        "tasks": len(times),
        "cycles": cycles,
        "puts": len(puts),
        "remote_bytes": sum(t.detail["rows"] * t.detail["row_bytes"] for t in puts),
        "sum_put_wait_cycles": stall,
        "load_ms": (loaded - start) / 1e6,
        "captured_run_ms": (stop - loaded) / 1e6,
        "interval_check": args.check,
    }
    if args.rounds:
        samples = []
        for _ in range(args.rounds):
            before = perf_counter_ns()
            for _ in range(args.repeat):
                observed = program.run(capture=False)
                if observed[:2] != result[:2]:
                    raise RuntimeError("replay changed timing")
            samples.append((perf_counter_ns() - before) / args.repeat / 1e6)
        summary.update(
            rounds=args.rounds, repeat=args.repeat, median_ms=median(samples), samples_ms=samples
        )
    if args.trace:
        export(program, times, args.trace)
    sys.stdout.write(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
