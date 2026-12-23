"""Run verified Linx on the flit network and export numerical results."""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from statistics import median
from time import perf_counter_ns

import numpy as np
import tile_native

from .inputs import inputs_for
from .program import Program
from .trace import export


def load_arrays(path):
    with np.load(path, allow_pickle=False) as archive:
        return dict(archive)


def check_expected(outputs, expected):
    if not expected:
        raise ValueError("expected output archive is empty")
    for name, reference in expected.items():
        if name not in outputs or outputs[name].shape != reference.shape:
            raise ValueError(f"missing output or shape mismatch for {name}")
        np.testing.assert_allclose(
            outputs[name],
            reference,
            rtol=1e-5,
            atol=1e-6,
            err_msg=name,
        )


def check_execution(program, times):
    for task, (ready, start, end) in zip(program.tasks, times, strict=True):
        release = max((times[i][2] for i in task.deps), default=0)
        if ready != release or not ready <= start <= end:
            raise RuntimeError("noncausal task timing")
    puts = [t.detail for t in program.tasks if t.op == "PUT"]
    stats = program.engine.stats
    size = sum(t["rows"] * t["row_bytes"] for t in puts)
    if stats["remote_bytes"] != size or stats["acks"] != len(puts):
        raise RuntimeError("incomplete remote writes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ir", type=Path)
    parser.add_argument("deployment", type=Path)
    root = Path(__file__).resolve().parents[1]
    parser.add_argument(
        "--machine",
        type=Path,
        default=root / "workloads/tile/architecture.json",
    )
    parser.add_argument("--inputs", type=Path, help="FP32 NPZ, default seed 42")
    parser.add_argument("--outputs", type=Path, help="save written buffers as NPZ")
    parser.add_argument("--expected", type=Path, help="compare named reference arrays")
    parser.add_argument("--trace", type=Path)
    parser.add_argument("--flits", action="store_true", help="record port events")
    parser.add_argument("--check", action="store_true", help="check event delivery")
    parser.add_argument("--rounds", type=int, default=0)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    if args.rounds < 0 or args.repeat < 1:
        parser.error("expected nonnegative rounds and positive repeat")
    if args.flits and not args.trace:
        parser.error("--flits requires --trace")

    start = perf_counter_ns()
    plan = json.loads(args.deployment.read_text())
    machine = json.loads(args.machine.read_text())
    program = Program(args.ir, plan, machine)
    inputs = load_arrays(args.inputs) if args.inputs else inputs_for(plan)
    program.engine.record_flits = args.flits
    loaded = perf_counter_ns()
    cycles, stall, times = program.run(inputs=inputs)
    stop = perf_counter_ns()

    outputs = program.outputs
    if args.check:
        check_execution(program, times)
    expected = load_arrays(args.expected) if args.expected else {}
    if args.expected:
        check_expected(outputs, expected)
    if args.outputs:
        with args.outputs.open("wb") as stream:
            np.savez(stream, **outputs)
    if args.trace:
        export(program, times, args.trace)
    native = Path(tile_native.__file__)
    summary = {
        "native_sha256": hashlib.sha256(native.read_bytes()).hexdigest(),
        "mesh": plan["mesh"],
        "tasks": len(times),
        "cycles": cycles,
        "puts": sum(task.op == "PUT" for task in program.tasks),
        "sum_put_wait_cycles": stall,
        "load_ms": (loaded - start) / 1e6,
        "captured_run_ms": (stop - loaded) / 1e6,
        "output_shapes": {name: array.shape for name, array in outputs.items()},
        "checked_outputs": sorted(expected),
        **program.engine.stats,
    }
    if args.rounds:
        program.engine.record_flits = False
        samples = []
        for _ in range(args.rounds):
            before = perf_counter_ns()
            for _ in range(args.repeat):
                observed = program.run(inputs=inputs, capture=False)
                if observed[:2] != (cycles, stall):
                    raise RuntimeError("replay changed timing")
            samples.append((perf_counter_ns() - before) / args.repeat / 1e6)
            for name, array in outputs.items():
                np.testing.assert_array_equal(program.outputs[name], array)
        summary.update(
            rounds=args.rounds,
            repeat=args.repeat,
            median_ms=median(samples),
            samples_ms=samples,
        )
    sys.stdout.write(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
