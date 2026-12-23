"""Perfetto export from completed simulations only. One microsecond per cycle."""

import json


def export(program, times, path):
    events = []
    tracks = {}
    positions = {}
    lane_ends = {}

    def track(core, label):
        key = core, label
        if key not in tracks:
            pid = core + 1
            tid = len(tracks) + 1
            if not any(k[0] == core for k in tracks):
                events.append(
                    {
                        "ph": "M",
                        "name": "process_name",
                        "pid": pid,
                        "tid": 0,
                        "args": {"name": f"Core {core} | 1 us = 1 cycle"},
                    }
                )
            events.append(
                {
                    "ph": "M",
                    "name": "thread_name",
                    "pid": pid,
                    "tid": tid,
                    "args": {"name": label},
                }
            )
            tracks[key] = (pid, tid)
        return tracks[key]

    def span(where, name, start, end, args):
        pid, tid = where
        row = {"pid": pid, "tid": tid, "name": name, "ts": start, "args": args}
        if start == end:
            row.update(ph="i", s="t")
        else:
            row.update(ph="X", dur=end - start)
        events.append(row)

    # PUTs may still be in flight after the source port is free. Display
    # overlapping transfers on distinct rows so Perfetto can bind flow arrows.
    for i in sorted(range(len(times)), key=lambda i: times[i][1]):
        task = program.tasks[i]
        ready, start, end = times[i]
        op, core, data = task.op, task.core, task.detail
        lane = task.unit or "Control"
        name = data.get("name", op.removeprefix("linx."))
        if "buffer" in data:
            name += f" {data['buffer']}"
        if op == "PUT":
            lane = "PGAS PUT"
            name = f"{core} → {data['destination']} · {data['target']}"
        ends = lane_ends.setdefault((core, lane), [])
        slot = next((j for j, until in enumerate(ends) if until <= start), len(ends))
        if slot == len(ends):
            ends.append(end)
        else:
            ends[slot] = end
        loc = track(core, lane if slot == 0 else f"{lane} {slot + 1}")
        span(
            loc,
            name,
            start,
            end,
            {
                "id": i,
                "ready": ready,
                "wait_cycles": start - ready,
                "predecessors": task.deps,
                **data,
            },
        )
        positions[i] = loc
    # Only observed transfers consume port cycles. FIFO stalls appear as gaps.
    ports = ("north", "east", "south", "west", "write", "ack")
    for tick, node, side, task, offset, size, reply, tail in program.engine.flits():
        name = ports[side] if side >= 4 else ("reply" if reply else "data")
        span(
            track(node, "NoC " + ports[side]),
            name,
            tick,
            tick + 1,
            {
                "task": task,
                "port": ports[side],
                "offset": offset,
                "size": size,
                "reply": reply,
                "tail": tail,
            },
        )

    for i, task in enumerate(program.tasks):
        for dep in task.deps:
            if (
                positions[dep] == positions[i]
                or times[dep][2] == times[dep][1]
                or times[i][2] == times[i][1]
            ):
                continue
            key = len(events)
            for index, phase, tick in (
                (dep, "s", times[dep][2] - 0.001),
                (i, "f", times[i][1] + 0.001),
            ):
                pid, tid = positions[index]
                flow = {
                    "pid": pid,
                    "tid": tid,
                    "ph": phase,
                    "name": "dependency",
                    "cat": "flow",
                    "ts": tick,
                    "id": key,
                }
                if phase == "f":
                    flow["bp"] = "e"
                events.append(flow)
    path.write_text(json.dumps({"traceEvents": events}, ensure_ascii=False) + "\n")
