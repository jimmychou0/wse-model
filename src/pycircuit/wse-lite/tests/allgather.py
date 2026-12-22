"""Run the generated direct network, then verify and replay it through TileSim."""

import argparse
import csv
import json
import subprocess
from pathlib import Path

from analysis.allgather_batch import DEVICE, score
from analysis.allgather_tiles import TileCores
from analysis.allgather_trace import export_trace
from loader.allgather import image

from wse_model.noc.direct import WINDOW, Network, reference

FIXTURE = Path("workloads/allgather")
FIELDS = ["inject", "forward", "eject", "src_offset", "address", "size", "tail"]
HEADER = [
    "cycle",
    "batch",
    *(f"{lane}_{f}" for lane in "ab" for f in FIELDS),
    "overloaded_nodes",
    "link_conflict",
    "done",
]


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def capture(path, net, batches, delay):
    boot = image(net, batches, delay)
    path.with_suffix(".image").write_text(boot)
    run = subprocess.run([DEVICE], input=boot, text=True, capture_output=True)
    if run.returncode not in (0, 2):
        raise RuntimeError(run.stderr or f"simulator exited {run.returncode}")
    path.write_text(",".join(HEADER) + "\n" + run.stdout)
    clock = subprocess.run([DEVICE, "--clock-only"], input=boot, text=True, capture_output=True)
    rows = [tuple(map(int, line.split(","))) for line in run.stdout.splitlines()]
    assert clock.returncode == run.returncode and int(clock.stdout) == rows[-1][0]
    assert run.returncode == (0 if rows[-1][-1] else 2)
    events = subprocess.run(
        [DEVICE, "--batch-events"], input=boot, text=True, capture_output=True, check=True
    )
    retained = [row for row in rows if row[8] or row[15] or any(row[-3:])]
    assert [tuple(map(int, line.split(","))) for line in events.stdout.splitlines()] == retained
    for sample, expected in zip(rows, reference(net, batches, delay), strict=True):
        assert sample == expected, (path, sample, expected)


def replay(path, net, batches, cores, group):
    """Recover receipts only from recorded writes. Validate every source byte."""
    receipts = [[] for _ in range(4)]
    arrivals = set()
    flits = hops = 0
    first_offsets = {}
    with path.open() as f:
        for record in csv.DictReader(f):
            row = {key: int(value) for key, value in record.items()}
            t = row["cycle"]
            if row["overloaded_nodes"] or row["link_conflict"]:
                nodes = [n for n in range(4) if row["overloaded_nodes"] & (1 << n)]
                demand = {
                    str(divmod(n, 2)): [
                        f"{lane}:{stage}"
                        for lane in "ab"
                        for stage in FIELDS[:3]
                        if row[f"{lane}_{stage}"] == 1 << n
                    ]
                    for n in nodes
                }
                return {
                    "status": "conflict",
                    "cycle": t,
                    "flows": batches[row["batch"]],
                    "nodes": [divmod(n, 2) for n in nodes],
                    "demand": demand,
                    "capacity": net.node_capacity,
                    "link_conflict": bool(row["link_conflict"]),
                }
            for lane, (src, dst) in zip("ab", batches[row["batch"]], strict=False):
                hops += bool(row[lane + "_inject"]) + bool(row[lane + "_forward"])
                size = row[lane + "_size"]
                if not size:
                    continue
                flits += 1
                offset = row[lane + "_src_offset"]
                addr = row[lane + "_address"]
                if offset == 0:
                    first_offsets[f"{src}->{dst}"] = addr % WINDOW
                y, x = divmod(addr // WINDOW, net.columns)
                assert (y, x) == divmod(dst, 2)
                line, col = divmod(addr % WINDOW - net.g_base, net.g_stride)
                assert (line, col) == (offset // 64, 64 * src + offset % 64)
                assert offset % 64 + size <= 64 and offset + size <= 1024
                for byte in range(addr, addr + size):
                    assert byte not in arrivals
                    arrivals.add(byte)
                if row[lane + "_tail"]:
                    assert offset + size == 1024
                    receipts[dst].append((src, t))
    assert row["done"] and len(arrivals) == 12288
    for r, writes in enumerate(receipts):
        assert sorted(s for s, _ in writes) == [i for i in range(4) if i != r]
    assert max(tick for writes in receipts for _, tick in writes) == t
    ranks = cores.consume(receipts, t, group)
    for rank in ranks:
        assert rank["tload"] >= rank["wait"] >= rank["visible"]
    assert sum(e["event"].startswith(("TLOAD", "TMATMUL", "TSTORE")) for e in cores.trace) == 32
    return {
        "first_offsets": first_offsets,
        "status": "complete",
        "bytes": len(arrivals),
        "flits": flits,
        "hops": hops,
        "last_write": t,
        "ranks": ranks,
        "last_z": max(r["z"] for r in ranks),
    }


def acceptance(results):
    serial = results["12-batches-serial"]
    local = results["8-batches-local-wait"]
    fault = results["6-batches-local-wait"]
    group = results["8-batches-group-wait"]
    late = results["8-batches-delayed-write"]
    for r in (serial, local, group, late):
        assert r["first_offsets"]["2->1"] == 4224
        assert (r["bytes"], r["flits"], r["hops"]) == (12288, 384, 512)
    assert (serial["last_write"], local["last_write"]) == (412, 276)
    assert (serial["last_z"], local["last_z"], group["last_z"]) == (436, 300, 300)
    assert fault["status"] == "conflict" and fault["cycle"] == 138
    assert fault["nodes"] == [(0, 0), (0, 1)] and not fault["link_conflict"]
    assert all(len(d) == 2 for d in fault["demand"].values())
    assert [r["visible"] for r in local["ranks"]] == [241, 276, 206, 171]
    assert [r["tload"] for r in local["ranks"]] == [245, 280, 210, 175]
    assert [r["mm"] for r in local["ranks"]] == [255, 290, 220, 185]
    assert [r["tload"] for r in group["ranks"]] == [280] * 4
    assert (late["last_write"], late["ranks"][1]["tload"], late["last_z"]) == (278, 282, 302)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile", type=Path, help="override assumptions, skip fixed-cycle goldens"
    )
    parser.add_argument("--batches", type=Path, help="run a single custom list of batches")
    parser.add_argument("--out", type=Path, default=Path("build/allgather/results"))
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("verification requires Python assertions")
    cfg = json.loads((args.profile or FIXTURE / "assumptions.json").read_text())
    if cfg["status"] != "assumed":
        raise ValueError("expected an explicit assumed profile")
    net = Network(**cfg["network"])
    plan = json.loads((args.batches or FIXTURE / "batches.json").read_text())
    if args.batches:
        cases = [("custom", plan, 0, False)]
    else:
        serial = [[pair] for batch in plan for pair in batch]
        # Pair the last four diagonal transfers. The ordered source/destination
        # pairs stay identical, only the batch boundaries change.
        merged = plan[:4] + [plan[4] + plan[5], plan[6] + plan[7]]
        cases = [
            ("12-batches-serial", serial, 0, False),
            ("8-batches-local-wait", plan, 0, False),
            ("6-batches-local-wait", merged, 0, False),
            ("8-batches-group-wait", plan, 0, True),
            ("8-batches-delayed-write", plan, cfg["delay_last_write"], False),
        ]
    args.out.mkdir(parents=True, exist_ok=True)
    results = {}
    for name, batches, delay, group in cases:
        cores = TileCores(cfg["tile"])
        start = cores.produce()
        path = args.out / ("8-batches-local-wait.csv" if group else name + ".csv")
        if not group:
            capture(path, net, batches, delay)
        result = replay(path, net, batches, cores, group)
        result.update(
            {
                "batches": batches,
                "S": start,
                "capture": path.name,
                "wait_scope": "group" if group else "local",
            }
        )
        results[name] = result
        tiles = cores.trace
        save(args.out / (name + ".tiles.json"), tiles)
        export_trace(args.out / (name + ".trace.json"), path, result, tiles)
        if result["status"] == "complete":
            loads = [r["tload"] for r in result["ranks"]]
            print(
                name, "last_write", result["last_write"], "TLOAD", loads, "last_Z", result["last_z"]
            )
        else:
            print(name, "conflict", result["cycle"], result["demand"])
    if not args.profile and not args.batches:
        acceptance(results)
        # Reset across a fault and replay a different graph input in one process.
        batch_scores, _, _ = score([serial, merged, plan], cfg)
        assert batch_scores[0]["ranks"] == results["12-batches-serial"]["ranks"]
        assert batch_scores[1]["conflict"] == results["6-batches-local-wait"]["cycle"]
        assert batch_scores[2]["ranks"] == results["8-batches-local-wait"]["ranks"]
    save(args.out / "summary.json", {"assumptions": cfg, "results": results})
    print("PASS", args.out / "summary.json")


if __name__ == "__main__":
    main()
