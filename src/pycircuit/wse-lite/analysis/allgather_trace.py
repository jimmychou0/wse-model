"""Export recorded AllGather events in WSE-Lite's Chrome trace format for Perfetto."""

import csv
import json
from itertools import groupby


def export_trace(path, capture, run, tiles):
    """One synthetic microsecond per cycle. No scheduling or timing prediction."""
    origin = run["S"]
    events = []
    with capture.open() as f:
        rows = [{k: int(v) for k, v in row.items()} for row in csv.DictReader(f)]

    def label(pid, tid, name):
        events.append(
            {
                "ph": "M",
                "name": "thread_name" if tid else "process_name",
                "pid": pid,
                "tid": tid,
                "args": {"name": name},
            }
        )

    def span(track, name, start, end, cat, **args):
        args.update(
            start_cycle=start,
            end_cycle=end,
            cycles=end - start,
            start_from_S=start - origin,
            end_from_S=end - origin,
        )
        event = {
            "pid": track // 100,
            "tid": track,
            "name": name,
            "ts": start,
            "cat": cat,
            "args": args,
        }
        if end == start:
            event.update(ph="i", s="t")
        else:
            event.update(ph="X", dur=end - start)
        events.append(event)

    def flow(src, dst, name):
        # Put arrow anchors 1 ns inside the intervals. The event times themselves
        # stay on cycle boundaries, including coincident visibility markers.
        if src[1] <= src[0] or dst[1] <= dst[0]:
            return
        key = len(events)
        for phase, tick, tid in (("s", src[1] - 0.001, src[2]), ("f", dst[0] + 0.001, dst[2])):
            event = {
                "ph": phase,
                "name": name,
                "cat": "dependency",
                "ts": tick,
                "pid": tid // 100,
                "tid": tid,
                "id": key,
            }
            if phase == "f":
                event["bp"] = "e"
            events.append(event)

    case = path.name.removesuffix(".trace.json").replace("-", " ")
    label(1, 0, f"{case} | 1 us = 1 cycle | S = {origin}")
    label(1, 101, "Milestones")
    label(1, 102, "NoC A")
    label(1, 103, "NoC B")
    label(2, 0, "TileSim | publish, issue and sync")
    label(3, 0, "NoC | shared node occupancy")
    for r in range(4):
        label(1, 110 + r, f"Core {r}")
        label(2, 210 + r, f"Core {r} control")
        label(3, 310 + r, f"Node ({r // 2},{r % 2})")
    span(101, "S | start", origin, origin, "bsp")
    puts = {}
    for index, group in groupby(rows, key=lambda row: row["batch"]):
        batch = list(group)
        for lane, (src, dst) in enumerate(run["batches"][index]):
            prefix = "ab"[lane] + "_"
            first = next(row["cycle"] for row in batch if row[prefix + "inject"])
            writes = [row for row in batch if row[prefix + "size"]]
            tail = next((row["cycle"] for row in writes if row[prefix + "tail"]), None)
            end = tail if tail is not None else batch[-1]["cycle"]
            start = origin + first - 1
            tid = 102 + lane
            span(
                tid,
                f"{src} → {dst}" + (" | stopped" if tail is None else ""),
                start,
                origin + end,
                "PGAS PUT",
                batch=index + 1,
                source=src,
                dest=dst,
                first_injection=first,
                first_write=writes[0]["cycle"] if writes else None,
                last_visible=tail,
                flits_written=len(writes),
                first_address=writes[0][prefix + "address"] if writes else None,
                bytes_written=sum(row[prefix + "size"] for row in writes),
            )
            if tail is not None:
                puts[dst, origin + tail] = (start, origin + tail, tid)

    # Coalesce consecutive samples only within the same batch and station role.
    for r in range(4):

        def use(row, rank=r):
            return (
                row["batch"],
                tuple(
                    f"{lane.upper()} {op}"
                    for lane in "ab"
                    for op in ("inject", "forward", "eject")
                    if row[f"{lane}_{op}"] & (1 << rank)
                ),
                bool(row["overloaded_nodes"] & (1 << rank)),
            )

        for (index, uses, fault), group in groupby(rows, key=use):
            if uses:
                block = list(group)
                span(
                    310 + r,
                    ("CONFLICT | " if fault else "") + " + ".join(uses),
                    origin + block[0]["cycle"] - 1,
                    origin + block[-1]["cycle"],
                    "NoC",
                    batch=index + 1,
                    demand=len(uses),
                    overloaded=fault,
                )

    slices = {}
    for e in tiles:
        r, name, start, end = e["rank"], e["event"], e["start"], e["end"]
        if r is None:
            tid = 101
        elif e["resource"] in ("TLSU", "CUBE"):
            tid = 110 + r
        else:
            tid = 210 + r
        slices[e["id"]] = (start, end, tid)
        span(
            tid,
            name,
            start,
            end,
            e["resource"] or "control",
            event_id=e["id"],
            predecessors=e["deps"],
        )
    for e in tiles:
        target = slices[e["id"]]
        if e["event"] == "group count":
            for put in puts.values():
                flow(put, target, "group completion")
        if e["event"] == "increment":
            visible = slices[e["deps"][0]][0]
            flow(puts[e["rank"], visible], target, "PUT to counter")
        for dep in e["deps"]:
            if slices[dep][2] != target[2]:
                flow(slices[dep], target, "tile dependency")

    if run["status"] == "conflict":
        t = origin + run["cycle"]
        span(
            101,
            "CONFLICT",
            t,
            t,
            "fault",
            nodes=str(run["nodes"]),
            capacity=run["capacity"],
            link_conflict=run["link_conflict"],
        )
    else:
        for r, rank in enumerate(run["ranks"]):
            span(110 + r, "Wait G", origin, origin + rank["visible"], "dependency")
            if run["wait_scope"] == "group" and rank["visible"] < run["last_write"]:
                span(
                    110 + r,
                    "Wait group",
                    origin + rank["visible"],
                    origin + run["last_write"],
                    "dependency",
                )
            output = next(e for e in tiles if e["rank"] == r and e["event"] == "TSTORE Z")
            store = tiles[output["deps"][0]]
            ready = tiles[store["deps"][0]]["end"]
            if ready < store["start"]:
                span(110 + r, "Wait write permit", ready, store["start"], "dependency")
        end = origin + run["last_z"]
        span(101, "Z visible | all cores", end, end, "done")
    path.write_text(
        json.dumps({"traceEvents": events, "displayTimeUnit": "us"}, ensure_ascii=False) + "\n"
    )
