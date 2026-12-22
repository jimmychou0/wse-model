"""Batch timing for fixed hardware, one TileSim event graph per wait scope."""

import subprocess
from pathlib import Path
from time import perf_counter_ns

from analysis.allgather_tiles import TileCores
from loader.allgather import image

from wse_model.noc.direct import Network

DEVICE = Path(__file__).resolve().parents[1] / "build/allgather/behavioral/wse-task"


def score(plans, config, *, events=True, group=False, reuse=True):
    """Return timings from the generated device and TileSim, in input order."""
    start = perf_counter_ns()
    if config["status"] != "assumed":
        raise ValueError("expected an explicit assumed profile")
    net = Network(**config["network"])
    boot = "".join(image(net, plan, 0) for plan in plans)
    cores = None
    mode = "--batch-events" if events else "--batch-cycles"
    launch = perf_counter_ns()
    run = subprocess.run([DEVICE, mode], input=boot, text=True, capture_output=True, check=True)
    captured = perf_counter_ns()
    scores = []
    receipts = [[] for _ in range(4)]
    tile_ns = 0
    for line in run.stdout.splitlines():
        tick, batch, *pins, mask, link, done = map(int, line.split(","))
        if mask or link:
            scores.append({"conflict": tick, "nodes": mask, "link": link})
        else:
            for lane, (src, dst) in enumerate(plans[len(scores)][batch]):
                if pins[7 * lane + 6]:
                    receipts[dst].append((src, tick))
            if not done:
                continue
            before = perf_counter_ns()
            if cores is None or not reuse:
                cores = TileCores(config["tile"])
                cores.produce()
            ranks = cores.consume(receipts, tick, group)
            tile_ns += perf_counter_ns() - before
            scores.append(
                {"last_write": tick, "ranks": ranks, "last_z": max(r["z"] for r in ranks)}
            )
        receipts = [[] for _ in range(4)]
    if len(scores) != len(plans):
        raise RuntimeError("incomplete device results")
    stats = {
        "steps": int(run.stderr.split()[-1]),
        "noc_ns": captured - launch,
        "tilesim_ns": tile_ns,
        "wall_ns": perf_counter_ns() - start,
    }
    return scores, stats, run.stdout
