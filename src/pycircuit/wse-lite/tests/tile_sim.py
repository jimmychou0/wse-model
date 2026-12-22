"""Compare immutable Linx programs with independent timing and delivery checks."""

import json
import os
from collections import defaultdict
from pathlib import Path

from tile.program import Program
from workloads.tile.examples import exchange, write_examples

from wse_model.noc.unicast import reserve, stations

PROFILE = json.loads(Path("workloads/tile/architecture.json").read_text())


def verify(program, cols, ring):
    cycles, wait, times = program.run()
    assert program.run(intervals=True) == (cycles, wait, times)
    assert program.run(capture=False)[:2] == (cycles, wait)
    n = program.cores
    busy = set()
    occupancy = defaultdict(list)
    delivered = {}
    remote = 0
    for i in sorted(range(len(times)), key=lambda i: (times[i][0], i)):
        task = program.tasks[i]
        ready, start, end = times[i]
        assert ready == max((times[p][2] for p in task.deps), default=0)
        assert ready <= start <= end
        if task.unit:
            occupancy[task.core, task.unit].append((start, end))
        if task.op not in ("copy", "PUT"):
            continue
        dst = task.detail["destination"]
        origin = int(task.detail["target"].split(".")[-1])
        assert (dst, origin) not in delivered
        assert task.detail["address"] == dst * PROFILE["window"] + 12288 + origin * 64
        assert task.detail["row_bytes"] == 64 and task.detail["dst_stride"] == 64 * n
        assert task.detail["rows"] == 16
        if origin != task.core:
            assert ring and task.detail["source"] == f"G.{origin}"
            assert ready == delivered[task.core, origin]
        else:
            assert task.detail["source"] == "Y"
        delivered[dst, origin] = end
        if task.op == "PUT":
            remote += 1
            if ring:
                assert dst == (task.core + 1) % n
            route = stations(task.core, dst, cols)
            assert route == program.engine.path(i)
            assert end - start == 32 + len(route)
            if n <= 4:
                assert reserve(busy, route, ready, 32, 1) == start
            for offset, node in enumerate(route):
                occupancy[node, "station"].append((start + offset, start + offset + 32))
    for spans in occupancy.values():
        spans.sort()
        assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:], strict=False))
    assert remote == n * (n - 1) and len(delivered) == n * n
    assert cycles == max(times[program.ids[f"result-{i}"]][2] for i in range(n))
    print("PASS", n, "cores", "ring" if ring else "direct", remote, "PUTs", cycles, "cycles")


def four_core(ir, plan):
    batches = json.loads(Path("workloads/allgather/batches.json").read_text())
    serial = [[pair] for batch in batches for pair in batch]
    for schedule, group, delay, last, load in [
        (serial, False, 0, 436, 311),
        (batches, False, 0, 300, 175),
        (batches, True, 0, 300, 280),
        (batches, False, 2, 302, 175),
    ]:
        deployment = exchange(2, 2, batches=schedule, group=group, delay=delay)
        program = Program(ir, deployment, PROFILE)
        end, _, times = program.run()
        launch = times[program.ids["launch"]][2]
        assert end - launch == last
        assert [
            times[i][1] - launch
            for i, t in enumerate(program.tasks)
            if t.core == 3 and t.op == "linx.tload" and t.detail["buffer"] == "G"
        ] == [load]
    # Identical endpoints in a tighter schedule need admission delays.
    paired = batches[:4] + [batches[4] + batches[5], batches[6] + batches[7]]
    queued = Program(ir, exchange(2, 2, batches=paired), PROFILE)
    _, wait, _ = queued.run()
    assert wait > 0
    verify(queued, 2, False)
    # A relay cannot send a partition it has not yet received.
    missing = next(cmd for cmd in plan["tasks"] if cmd.get("id") == "0-to-1")
    plan["tasks"].remove(missing)
    try:
        Program(ir, plan, PROFILE)
    except ValueError as error:
        assert "before delivery" in str(error)
    else:
        raise AssertionError("missing ring input was accepted")


def feedback():
    # Use a real PTOAS lit input unmodified. The second PUT is gated by a
    # vector addition on the receiving core, not just the first packet.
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
    _, _, times = program.run()
    incoming, compute, outgoing = [times[program.ids[name]] for name in ("in", "sum", "out")]
    assert incoming[2] < compute[2] == outgoing[0]
    assert any(task.op == "linx.tadd" for task in program.tasks)

    # A model swap changes the release of the second PUT without rebuilding
    # the NoC or encoding any operation names in the queue.
    class DelayedCore:
        def bind(self, index, task, latency):
            pass

        def reset(self):
            pass

        def schedule(self, index, ready):
            return ready, ready + 50

    other = Program(ir, plan, PROFILE, core_model=DelayedCore())
    _, _, alt = other.run()
    assert alt[other.ids["in"]] == incoming
    assert alt[other.ids["out"]][0] == alt[other.ids["sum"]][2] > outgoing[0]
    print("PASS receive, compute and forward", outgoing[2], "cycles")


def main():
    if not __debug__:
        raise RuntimeError("verification requires assertions")
    for size in (1, 2, 12):
        directory = Path(f"build/tile/{size}x{size}")
        write_examples(directory, size, size)
        ir = directory / "compute.pto"
        mm = Program(ir, json.loads((directory / "matmul.json").read_text()), PROFILE)
        assert mm.run()[0] == 28
        assert sum(task.op == "linx.tmatmul" for task in mm.tasks) == size * size
        if size > 1:
            for name in ("direct", "ring"):
                plan = json.loads((directory / f"{name}.json").read_text())
                verify(Program(ir, plan, PROFILE), size, name == "ring")
        if size == 2:
            four_core(ir, plan)
    feedback()


if __name__ == "__main__":
    main()
