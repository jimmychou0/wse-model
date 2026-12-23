"""Verify Linx execution, transport, dependency release and numerical results."""

import argparse
import json
import os
from collections import defaultdict
from pathlib import Path
from time import perf_counter

import numpy as np
from numerical import check_outputs, check_softmax, inputs_for
from tile.program import Program
from workloads.tile.examples import write_examples

from wse_model.noc.unicast import fragments, stations

PROFILE = json.loads(Path("workloads/tile/architecture.json").read_text())


def check_flits(program, times):
    # Every output can carry one flit per cycle. Observe both the forward
    # and return paths, including each destination write and received ACK.
    used = set()
    packets = defaultdict(list)
    acks = defaultdict(list)
    for tick, node, side, i, offset, size, reply, tail in program.engine.flits():
        assert (tick, node, side) not in used
        used.add((tick, node, side))
        if reply:
            assert tick >= times[i][2] and tail and size == 0
            acks[i].append(node)
        else:
            assert times[i][1] < tick < times[i][2]
            packets[i, node].append((offset, size))
            if side == 4 and tail:
                assert tick + 1 == times[i][2]
    cols = program.cols
    for i, task in enumerate(program.tasks):
        if task.op != "PUT":
            continue
        d = task.detail
        expected = list(fragments(d["rows"], d["row_bytes"], 52))
        for node in stations(task.core, d["destination"], cols):
            assert packets[i, node] == expected
        assert acks[i] == stations(d["destination"], task.core, cols)


def verify(directory, name):
    plan = json.loads((directory / f"{name}.json").read_text())
    program = Program(directory / "compute.pto", plan, PROFILE)
    n = program.cores
    program.engine.record_flits = n <= 4
    inputs = inputs_for(plan)
    start_time = perf_counter()
    cycles, _, times = program.run(inputs=inputs)
    seconds = perf_counter() - start_time
    check_outputs(plan, inputs, program.outputs)
    if n <= 4:
        check_flits(program, times)
    occupancy = defaultdict(list)
    delivered = {}
    hops = 0
    for i, task in enumerate(program.tasks):
        ready, start, end = times[i]
        assert ready == max((times[p][2] for p in task.deps), default=0)
        assert ready <= start <= end
        if task.unit:
            occupancy[task.core, task.unit].append((start, end))
        if task.op not in ("copy", "PUT"):
            continue
        d = task.detail
        dst = d["destination"]
        origin = int(d["target"].split(".")[-1])
        assert (dst, origin) not in delivered
        assert d["address"] == dst * PROFILE["window"] + 12288 + origin * 64
        assert (d["rows"], d["row_bytes"], d["dst_stride"]) == (16, 64, 64 * n)
        if origin != task.core:
            assert name == "ring" and d["source"] == f"G.{origin}"
            assert ready == delivered[task.core, origin]
        else:
            assert d["source"] == "Y"
        delivered[dst, origin] = end
        if task.op == "PUT":
            if name == "ring":
                assert dst == (task.core + 1) % n
            route = stations(task.core, dst, program.cols)
            assert route == program.engine.path(i)
            hops += len(route) - 1
    for spans in occupancy.values():
        spans.sort()
        assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:], strict=False))
    stats = program.engine.stats
    if name == "matmul":
        assert cycles == 28 and not delivered
        puts = 0
    else:
        puts = n * (n - 1)
        assert len(delivered) == n * n
        assert cycles == max(times[program.ids[f"result-{i}"]][2] for i in range(n))
    assert stats["remote_bytes"] == 1024 * puts
    assert stats["data_flits"] == 32 * puts and stats["data_hops"] == 32 * hops
    assert stats["acks"] == puts and stats["ack_hops"] == hops
    assert stats["drained"] >= cycles
    print(
        f"PASS {n} cores {name} FP32 {cycles} cycles {seconds:.4f}s {stats}",
        flush=True,
    )
    return program, times


def four_core(directory):
    # One command, 16 rows of two data flits, one or two XY hops, one write.
    adjacent = 1 + 16 * 2 + 1 + 1
    diagonal = adjacent + 1
    for name, short_batches, paired, group, delay in [
        ("direct-serial", 8, False, False, 0),
        ("direct", 4, False, False, 0),
        ("direct-paired", 4, True, False, 0),
        ("direct-group-wait", 4, False, True, 0),
        ("direct-delayed-write", 4, False, False, 2),
    ]:
        program, times = verify(directory, name)
        launch = times[program.ids["launch"]][2]
        assert launch == 35
        # Diagonal batches arrive at cores 3, 2, 0 and 1 in that order.
        batches = [2, 2, 1, 1] if paired else [3, 4, 2, 1]
        first = launch + short_batches * adjacent
        expected = [first + b * diagonal for b in batches]
        expected[1] += delay
        last = [0] * 4
        loads = {}
        for task, (_, start, done) in zip(program.tasks, times, strict=True):
            if task.op == "PUT":
                dst = task.detail["destination"]
                last[dst] = max(last[dst], done)
            if task.op == "linx.tload" and task.detail["buffer"] == "G":
                loads[task.core] = start
        assert last == expected
        for core in range(4):
            assert loads[core] == (max(last) if group else last[core]) + 3 + 1
        assert max(t[2] for t in times) == max(loads.values()) + 20
        if paired:
            # Opposite directions at the same two routers use disjoint outputs.
            for label in ("0-to-3", "1-to-2"):
                assert times[program.ids[label]] == (first, first, first + diagonal)


def contention(ir):
    # Both sources need router 1's south port. Forwarding shares the output
    # with local traffic and a full west FIFO must stall injection at 0.
    plan = {
        "mesh": [2, 2],
        "buffers": {"X": [0, 16, 16, 1], "G": [1024, 16, 32, 2]},
        "initial": ["X"],
        "tasks": [{"transfer": [i, "X", 3, f"G.{i}"]} for i in range(2)],
    }
    program = Program(ir, plan, PROFILE)
    program.engine.record_flits = True
    inputs = inputs_for(plan)
    _, _, times = program.run(inputs=inputs)
    check_flits(program, times)
    south, east = [], []
    for tick, node, side, i, _, _, reply, _ in program.engine.flits():
        if (node, side) == (1, 2) and not reply:
            south.append(i)
        if (node, side) == (0, 1) and not reply:
            east.append(tick)
    assert south[:8] == [1, 0] * 4
    assert east[-1] - east[0] + 1 > len(east)
    expected = np.concatenate(inputs["X"][:2], axis=1)
    np.testing.assert_array_equal(program.outputs["G"][3], expected)
    print("PASS shared output round-robin and upstream backpressure")


def feedback():
    ir = Path(os.environ["PTOAS_ROOT"]) / "test/lit/pto/linx/vadd.pto"
    plan = {
        "mesh": [1, 3],
        "buffers": {name: [i * 8192, 16, 128, 1] for i, name in enumerate("ABCDE")},
        "initial": ["A", "C"],
        "tasks": [
            {"transfer": [0, "A", 1, "B"], "id": "in"},
            {"call": "vadd", "core": 1, "args": ["B", "C", "D"], "id": "sum"},
            {"transfer": [1, "D", 2, "E"], "id": "out"},
        ],
    }
    program = Program(ir, plan, PROFILE)
    inputs = inputs_for(plan)
    _, _, times = program.run(inputs=inputs)
    check_outputs(plan, inputs, program.outputs)
    incoming, compute, outgoing = [times[program.ids[k]] for k in ("in", "sum", "out")]
    assert incoming[2] < compute[2] == outgoing[0]
    assert program.engine.stats["drained"] > outgoing[2]
    print("PASS receive, compute and forward", outgoing[2], "cycles")

    # Removing delivery must prevent the consumer from reading an unbound view.
    plan["tasks"].pop(0)
    try:
        Program(ir, plan, PROFILE)
    except ValueError:
        return
    raise AssertionError("accepted a consumer with missing input")


def main():
    if not __debug__:
        raise RuntimeError("verification requires assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true", help="skip 144 cores")
    args = parser.parse_args()
    check_softmax(PROFILE)
    feedback()
    for size in (1, 2) if args.quick else (1, 2, 12):
        directory = Path(f"build/tile/{size}x{size}")
        write_examples(directory, size, size)
        verify(directory, "matmul")
        if size == 2:
            contention(directory / "compute.pto")
            four_core(directory)
        if size == 12:
            verify(directory, "direct")
        if size > 1:
            verify(directory, "ring")


if __name__ == "__main__":
    main()
