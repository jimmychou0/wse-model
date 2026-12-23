"""Example compiler schedules. The simulator never imports this module."""

import argparse
import json
import sys
from pathlib import Path


def matmul(rows, cols):
    cores = range(rows * cols)
    return {
        "mesh": [rows, cols],
        "buffers": {
            "X": [0, 16, 64, 1],
            "W": [4096, 64, 16, 1],
            "Y": [8192, 16, 16, 1],
        },
        "initial": ["X", "W"],
        "tasks": [{"core": r, "call": "mm", "args": ["X", "W", "Y"]} for r in cores],
    }


def exchange(rows, cols, *, ring=False, batches=None, group=False, delay=0):
    plan = matmul(rows, cols)
    n = rows * cols
    if n < 2:
        raise ValueError("exchange requires peers")
    width = 16 * n
    plan["buffers"].update(
        G=[12288, 16, width, n],
        V=[12288 + 64 * width, width, 16, 1],
        Z=[12288 + 128 * width, 16, 16, 1],
    )
    plan["initial"].append("V")
    tasks = plan["tasks"]
    local = []
    for r in range(n):
        local.append(f"local-{r}")
        tasks.append({"id": local[-1], "transfer": [r, "Y", r, f"G.{r}"]})
    tasks.append({"id": "launch", "core": 0, "sync": "launch", "after": local})
    incoming = [[] for _ in range(n)]

    def send(src, dst, origin, after):
        name = f"{origin}-to-{dst}"
        source = "Y" if origin == src else f"G.{origin}"
        transfer = [src, source, dst, f"G.{origin}"]
        tasks.append({"id": name, "transfer": transfer, "after": [after]})
        incoming[dst].append(name)
        return name

    if batches:
        previous = "launch"
        for index, batch in enumerate(batches):
            sent = [send(s, d, s, previous) for s, d in batch]
            if delay and index == len(batches) - 1:
                tasks[-1]["delay"] = delay
            previous = f"batch-{index}"
            tasks.append({"id": previous, "core": 0, "sync": "join", "after": sent})
    else:
        # Circular shift order. A relay reads the received partition, so its
        # readiness comes from the predecessor's actual destination write.
        for step in range(1, n):
            for src in range(n):
                if ring:
                    send(src, (src + 1) % n, (src + 1 - step) % n, "launch")
                else:
                    send(src, (src + step) % n, src, "launch")
    tasks.append(
        {
            "id": "drain",
            "core": 0,
            "sync": "join",
            "after": [name for inbox in incoming for name in inbox],
        }
    )
    for r in range(n):
        notice = f"notify-{r}"
        tasks.append(
            {
                "id": notice,
                "core": r,
                "sync": "notify",
                "after": ["drain"] if group else incoming[r],
            }
        )
        tasks.append(
            {
                "id": f"result-{r}",
                "core": r,
                "call": "mm" if n == 4 else "consume",
                "args": ["G", "V", "Z"],
                "gates": {"G": notice, "Z": "drain"},
            }
        )
    return plan


def write_examples(directory, rows, cols):
    directory.mkdir(parents=True, exist_ok=True)
    ir = Path(__file__).with_name("matmul.pto").read_text()
    plans = {"matmul": matmul(rows, cols)}
    n = rows * cols
    if n > 1:
        if n != 4:
            # Emit the consumer with the actual concatenated K dimension.
            before, body = ir.split("module attributes")
            consumer = body[body.index("  func.func") : body.rfind("}")]
            names = ("A", "B", "D", "X", "W", "Y")
            aliases = before.replace("64xf32", f"{16 * n}xf32")
            aliases = aliases.replace("64x16x", f"{16 * n}x16x")
            for name in names:
                aliases = aliases.replace("!" + name, "!wide" + name)
                consumer = consumer.replace("!" + name, "!wide" + name)
            consumer = consumer.replace("@mm", "@consume")
            ir = aliases + ir[: ir.rfind("}")] + consumer + "}\n"
        if (rows, cols) == (2, 2):
            schedule = Path(__file__).with_name("allgather-batches.json")
            batches = json.loads(schedule.read_text())
            serial = [[pair] for batch in batches for pair in batch]
            paired = batches[:4] + [batches[4] + batches[5], batches[6] + batches[7]]
            plans["direct"] = exchange(rows, cols, batches=batches)
            plans["direct-serial"] = exchange(rows, cols, batches=serial)
            plans["direct-paired"] = exchange(rows, cols, batches=paired)
            plans["direct-group-wait"] = exchange(2, 2, batches=batches, group=True)
            plans["direct-delayed-write"] = exchange(2, 2, batches=batches, delay=2)
        else:
            plans["direct"] = exchange(rows, cols)
        plans["ring"] = exchange(rows, cols, ring=True)
    (directory / "compute.pto").write_text(ir)
    for name, plan in plans.items():
        (directory / f"{name}.json").write_text(json.dumps(plan, indent=2) + "\n")
    return list(plans)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--mesh", type=int, nargs=2, default=(12, 12))
    args = parser.parse_args()
    names = write_examples(args.directory, *args.mesh)
    sys.stdout.write("\n".join(names) + "\n")
