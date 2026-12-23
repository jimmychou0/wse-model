"""Compare immutable Linx programs with independent timing and delivery checks."""

import json
import os
from collections import defaultdict
from pathlib import Path

from tile.program import Program
from workloads.tile.examples import write_examples

from wse_model.noc.unicast import reserve, stations

PROFILE = json.loads(Path("workloads/tile/architecture.json").read_text())


def verify(program, plan, *, ring=False):
    cols = plan["mesh"][1]
    delays = {program.ids[t["id"]]: t["delay"] for t in plan["tasks"] if "delay" in t}
    cycles, wait, times = program.run()
    assert program.run(intervals=True) == (cycles, wait, times)
    assert program.run(capture=False)[:2] == (cycles, wait)
    n = program.cores
    busy = set()
    occupancy = defaultdict(list)
    delivered = {}
    remote = 0
    total_bytes = beats = hops = 0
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
            burst = end - start - len(route) - delays.get(i, 0)
            assert burst == 32
            total_bytes += task.detail["rows"] * task.detail["row_bytes"]
            beats += burst
            hops += burst * (len(route) - 1)
            if n <= 4:
                assert reserve(busy, route, ready, 32, 1) == start
            for offset, node in enumerate(route):
                occupancy[node, "station"].append((start + offset, start + offset + 32))
    for spans in occupancy.values():
        spans.sort()
        assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:], strict=False))
    assert remote == n * (n - 1) and len(delivered) == n * n
    assert cycles == max(times[program.ids[f"result-{i}"]][2] for i in range(n))
    if n == 4 and not ring:
        assert (total_bytes, beats, hops) == (12288, 384, 512)
    return cycles, wait, times


def check_paired(program, times, launch):
    # Compare requested station use before arbitration with actual injection.
    first = program.ids["0-to-3"]
    second = program.ids["1-to-2"]

    def requested(i):
        ready, _, _ = times[i]
        # Count the first occupied cycle after launch as cycle 1.
        return {
            (ready - launch + hop + beat, node)
            for hop, node in enumerate(program.engine.path(i))
            for beat in range(1, 33)
        }

    overlap = requested(first) & requested(second)
    tick = min(t for t, _ in overlap)
    assert tick == 138 and {node for t, node in overlap if t == tick} == {0, 1}
    assert times[first][1] == times[first][0]
    assert times[second][1] - times[second][0] == 33


def four_core(directory):
    # All times below are relative to the common communication launch.
    for name, last_write, loads, last_z in [
        ("direct-serial", 412, [381, 416, 346, 311], 436),
        ("direct", 276, [245, 280, 210, 175], 300),
        ("direct-paired", 272, [243, 276, 208, 175], 296),
        ("direct-group-wait", 276, [280, 280, 280, 280], 300),
        ("direct-delayed-write", 278, [245, 282, 210, 175], 302),
    ]:
        plan = json.loads((directory / f"{name}.json").read_text())
        program = Program(directory / "compute.pto", plan, PROFILE)
        end, wait, times = verify(program, plan)
        launch = times[program.ids["launch"]][2]
        arrivals = [0] * 4
        observed = {}
        matmuls = {}
        for task, (_, start, done) in zip(program.tasks, times, strict=True):
            if task.op == "PUT":
                dst = task.detail["destination"]
                arrivals[dst] = max(arrivals[dst], done - launch)
            if task.op == "linx.tload" and task.detail["buffer"] == "G":
                observed[task.core] = start - launch
            if task.op == "linx.tmatmul" and start >= launch:
                matmuls[task.core] = start - launch
        assert max(arrivals) == last_write
        assert observed == dict(enumerate(loads))
        assert matmuls == {i: load + 10 for i, load in enumerate(loads)}
        assert end - launch == last_z
        if name == "direct":
            assert arrivals == [241, 276, 206, 171]
        if name == "direct-paired":
            check_paired(program, times, launch)
            assert wait == 66
        else:
            assert wait == 0
        print(f"PASS {name} last write {last_write} TLOAD G {loads} last Z {last_z}")


def missing_input(ir, plan):
    # A relay cannot send a partition it has not yet received.
    missing = next(cmd for cmd in plan["tasks"] if cmd.get("id") == "0-to-1")
    plan["tasks"].remove(missing)
    try:
        Program(ir, plan, PROFILE)
    except ValueError:
        return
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
    incoming, compute, outgoing = [times[program.ids[k]] for k in ("in", "sum", "out")]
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
        if size == 1:
            continue
        ring = json.loads((directory / "ring.json").read_text())
        cycles, _, _ = verify(Program(ir, ring, PROFILE), ring, ring=True)
        print("PASS", size * size, "cores ring", cycles, "cycles")
        if size == 2:
            four_core(directory)
            missing_input(ir, ring)
        else:
            direct = json.loads((directory / "direct.json").read_text())
            cycles, _, _ = verify(Program(ir, direct, PROFILE), direct)
            print("PASS", size * size, "cores direct", cycles, "cycles")
    feedback()


if __name__ == "__main__":
    main()
