# ruff: noqa: N802
"""One NoC station. Physical rank is row-major, one burst per Tile."""

import pycircuit as ac


@ac.struct
class Request:
    node: ac.u16
    columns: ac.u16
    horizontal: ac.u1
    address: ac.u64
    window: ac.u64
    rows: ac.u32
    row_bytes: ac.u32
    payload: ac.u32
    hop: ac.u32
    write: ac.u32


@ac.struct
class Stage:
    next_node: ac.u16
    beats: ac.u32
    latency: ac.u32


@ac.module
def Hop(request: Request) -> Stage:
    node = request.node
    columns = request.columns if request.columns != 0 else 1
    window = request.window if request.window != 0 else 1
    payload = request.payload if request.payload != 0 else 1
    target = request.address // window
    dest = target[:16]
    x = node % columns
    dx = dest % columns
    y = node // columns
    dy = dest // columns
    horizontal = x != dx and (request.horizontal or y == dy)
    east_west = node + 1 if x < dx else node - 1
    north_south = node + columns if y < dy else node - columns
    neighbor = east_west if horizontal else north_south
    beats = request.rows * ((request.row_bytes - 1) // payload + 1)
    return Stage(
        next_node=node if node == dest else neighbor,
        beats=beats,
        latency=request.write if node == dest else request.hop,
    )
