"""Four adjacent ranks, direct PGAS puts. Independent per-fragment reference."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import permutations

WINDOW = 32768
ROWS = 16
WIDTH = 64


@dataclass(frozen=True)
class Network:
    """Experimental hardware profile. All values must be supplied explicitly."""

    columns: int
    horizontal_first: bool
    node_capacity: int
    payload: int
    hop: int
    write: int
    g_base: int
    g_stride: int

    def __post_init__(self):
        for name, lo, hi in (
            ("columns", 2, 15),
            ("node_capacity", 1, 2),
            ("payload", 1, WIDTH),
            ("hop", 1, 255),
            ("write", 1, 255),
            ("g_base", ROWS * WIDTH, WINDOW - 1),
            ("g_stride", 4 * WIDTH, WINDOW - 1),
        ):
            value = getattr(self, name)
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError(f"{name} must be in [{lo}, {hi}]")
        if type(self.horizontal_first) is not bool:
            raise ValueError("horizontal_first must be boolean")
        if self.g_base + (ROWS - 1) * self.g_stride + 4 * WIDTH > WINDOW:
            raise ValueError("G crosses the destination window")

    def address(self, dst: int) -> int:
        row, col = divmod(dst, 2)
        return (row * self.columns + col) * WINDOW + self.g_base


def validate(batches, delay):
    if sorted(tuple(pair) for batch in batches for pair in batch) != list(
        permutations(range(4), 2)
    ):
        raise ValueError("need each of the 12 remote contributions exactly once")
    for batch in batches:
        if not 1 <= len(batch) <= 2 or any(
            len(set(ids)) != len(batch) for ids in zip(*batch, strict=True)
        ):
            raise ValueError("one or two distinct sources and distinct destinations per batch")
    if type(delay) is not int or not 0 <= delay <= 255:
        raise ValueError("final transfer delay must fit u8")


def reference(net: Network, batches, delay=0):
    """Emit expected activity from paths, never used to drive the simulator."""
    validate(batches, delay)
    end = 0
    for index, batch in enumerate(batches):
        start = end + 1
        activity = defaultdict(lambda: [0] * 14)
        links = Counter()
        for lane, (src, dst) in enumerate(batch):
            r, c = divmod(src, 2)
            y, x = divmod(dst, 2)
            path = [src]
            if r != y and c != x:
                path.append(2 * r + x if net.horizontal_first else 2 * y + c)
            path.append(dst)
            t = start
            for row in range(ROWS):
                for off in range(0, WIDTH, net.payload):
                    size = min(net.payload, WIDTH - off)
                    tail = row == ROWS - 1 and off + size == WIDTH
                    for h, node in enumerate(path):
                        tick = t + h * net.hop
                        stage = 0 if not h else (2 if node == dst else 1)
                        activity[tick][7 * lane + stage] = 1 << node
                        if node != dst:
                            links[tick, node, path[h + 1]] += 1
                    visible = t + (len(path) - 1) * net.hop + net.write
                    if tail and index == len(batches) - 1 and lane == len(batch) - 1:
                        visible += delay
                    base = net.address(dst) + src * WIDTH + row * net.g_stride + off
                    activity[visible][7 * lane + 3 : 7 * lane + 7] = [
                        row * WIDTH + off,
                        base,
                        size,
                        int(tail),
                    ]
                    end = max(end, visible)
                    t += 1
        for t in range(start, end + 1):
            a = activity[t]
            nodes = [*a[:3], *a[7:10]]
            mask = sum(1 << n for n in range(4) if nodes.count(1 << n) > net.node_capacity)
            link = any(links[t, u, v] > 1 for u, v in permutations(range(4), 2))
            done = t == end and index == len(batches) - 1 and not (mask or link)
            yield (t, index, *a, mask, int(link), int(done))
            if mask or link:
                return
