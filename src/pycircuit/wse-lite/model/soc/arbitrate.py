# ruff: noqa: F823, F841, N802
"""Shared per-output round-robin arbitration for both WSE-Lite networks."""

import pycircuit as ac


@ac.struct
class Routes:
    local: ac.u3
    north: ac.u3
    east: ac.u3
    south: ac.u3
    west: ac.u3


def matches(a: ac.u3, b: ac.u3) -> ac.u1:
    return 1 if a == b else 0


def active(grant: ac.u5) -> ac.u1:
    return 1 if grant != 0 else 0


@ac.module
def Arbitrate(routes: Routes, waiting: ac.u5, port: ac.u3, space: ac.u1) -> ac.u5:
    # Each FIFO head has exactly one XY destination. Independent arbiters
    # therefore cannot consume the same flit twice.
    priority: ac.u5 = 31
    candidates = ac.concat(
        matches(routes.west, port),
        matches(routes.south, port),
        matches(routes.east, port),
        matches(routes.north, port),
        matches(routes.local, port),
    )
    eligible = waiting & candidates
    preferred = eligible & priority
    choices = preferred if preferred != 0 else eligible
    grant = (choices & (~choices + 1)) if space else 0

    @ac.rule
    def rotate() -> None:
        if grant != 0:
            priority = ~(grant | (grant - 1))

    return grant


@ac.module
def Taken(n: ac.u5, e: ac.u5, s: ac.u5, w: ac.u5, local: ac.u5) -> ac.u5:
    return n | e | s | w | local
