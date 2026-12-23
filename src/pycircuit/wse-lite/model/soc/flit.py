# ruff: noqa: F821, F823, F841, N802
"""PGAS flit station derived from PR #6's Router and tagged PGAS streams."""

from arbitrate import Arbitrate, Routes, Taken, active
from config import FIFO_DEPTH, LINK_LATENCY, PAYLOAD_BYTES

import pycircuit as ac


@ac.struct
class Command:
    valid: ac.u1
    id: ac.u32
    address: ac.u64
    rows: ac.u32
    row_bytes: ac.u32
    stride: ac.u32
    delay: ac.u16


@ac.struct
class Packet:
    id: ac.u32
    offset: ac.u32
    size: ac.u6
    address: ac.u64
    last: ac.u1
    reply: ac.u1
    src: ac.u16
    dst: ac.u16
    delay: ac.u16


@ac.struct
class Forward:
    valid: ac.u1
    packet: Packet


def empty_packet() -> Packet:
    return Packet(
        id=0,
        offset=0,
        size=0,
        address=0,
        last=0,
        reply=0,
        src=0,
        dst=0,
        delay=0,
    )


@ac.module
def NextHop(own: ac.u16, dest: ac.u16, columns: ac.u16) -> ac.u3:
    horizontal = 2 if dest % columns > own % columns else 4
    vertical = 1 if dest < own else (3 if dest > own else 5)
    return horizontal if dest % columns != own % columns else vertical


@ac.struct
class ChannelView:
    used: ac.u5
    take: ac.u1
    north: Packet
    east: Packet
    south: Packet
    west: Packet
    local: Packet


def select_packet(
    grant: ac.u5,
    local: Packet,
    north: Packet,
    east: Packet,
    south: Packet,
    west: Packet,
) -> Packet:
    packet = north if grant[1:2] else local
    packet = east if grant[2:3] else packet
    packet = south if grant[3:4] else packet
    return west if grant[4:5] else packet


@ac.module
def Channel(
    own: ac.u16,
    columns: ac.u16,
    reply: ac.u1,
    space: ac.u5,
    local: Packet,
    offer: ac.u1,
    north: Forward,
    east: Forward,
    south: Forward,
    west: Forward,
) -> tuple[ChannelView, ac.u4]:
    # Each ingress FIFO is the corresponding one-cycle directed link.
    n = ac.queue[Packet](
        depth=FIFO_DEPTH,
        latency=LINK_LATENCY,
        ready_policy="local_occupancy",
        in_valid=north.valid and north.packet.reply == reply,
        in_data=north.packet,
        out_ready=grant[1:2],
    )
    e = ac.queue[Packet](
        depth=FIFO_DEPTH,
        latency=LINK_LATENCY,
        ready_policy="local_occupancy",
        in_valid=east.valid and east.packet.reply == reply,
        in_data=east.packet,
        out_ready=grant[2:3],
    )
    s = ac.queue[Packet](
        depth=FIFO_DEPTH,
        latency=LINK_LATENCY,
        ready_policy="local_occupancy",
        in_valid=south.valid and south.packet.reply == reply,
        in_data=south.packet,
        out_ready=grant[3:4],
    )
    w = ac.queue[Packet](
        depth=FIFO_DEPTH,
        latency=LINK_LATENCY,
        ready_policy="local_occupancy",
        in_valid=west.valid and west.packet.reply == reply,
        in_data=west.packet,
        out_ready=grant[4:5],
    )
    ready = ac.concat(w.ready, s.ready, e.ready, n.ready)
    waiting = ac.concat(w.valid, s.valid, e.valid, n.valid, offer)
    pn = n.data
    pe = e.data
    ps = s.data
    pw = w.data
    routes = Routes(
        local=NextHop(own, local.dst, columns),
        north=NextHop(own, pn.dst, columns),
        east=NextHop(own, pe.dst, columns),
        south=NextHop(own, ps.dst, columns),
        west=NextHop(own, pw.dst, columns),
    )
    gn = Arbitrate(routes, waiting, 1, space[0:1])
    ge = Arbitrate(routes, waiting, 2, space[1:2])
    gs = Arbitrate(routes, waiting, 3, space[2:3])
    gw = Arbitrate(routes, waiting, 4, space[3:4])
    gl = Arbitrate(routes, waiting, 5, space[4:5])
    grant = Taken(gn, ge, gs, gw, gl)
    view = ChannelView(
        used=ac.concat(active(gl), active(gw), active(gs), active(ge), active(gn)),
        take=grant[0:1],
        north=select_packet(gn, local, pn, pe, ps, pw),
        east=select_packet(ge, local, pn, pe, ps, pw),
        south=select_packet(gs, local, pn, pe, ps, pw),
        west=select_packet(gw, local, pn, pe, ps, pw),
        local=select_packet(gl, local, pn, pe, ps, pw),
    )
    return view, ready


@ac.struct
class Endpoint:
    accepted: ac.u1
    injected: Forward
    delivered: Forward
    ack: Forward


def output(rsp: Packet, req: Packet, reply: ac.u1, request: ac.u1) -> Forward:
    return Forward(valid=reply | request, packet=rsp if reply else req)


@ac.module
def Station(
    own: ac.u16,
    columns: ac.u16,
    window: ac.u64,
    command: Command,
    north: Forward,
    east: Forward,
    south: Forward,
    west: Forward,
    n_space: ac.u2,
    e_space: ac.u2,
    s_space: ac.u2,
    w_space: ac.u2,
    sink_ready: ac.u1,
) -> tuple[Forward, Forward, Forward, Forward, ac.u8, Endpoint]:
    # One serializer and eight in-flight PUTs, matching the PR #6 slot count.
    outstanding: ac.u4 = 0
    sending: ac.u1 = 0
    saved: Command = Command(
        valid=0,
        id=0,
        address=0,
        rows=0,
        row_bytes=0,
        stride=0,
        delay=0,
    )
    row: ac.u32 = 0
    col: ac.u32 = 0
    remaining = saved.row_bytes - col
    size = PAYLOAD_BYTES if remaining > PAYLOAD_BYTES else remaining[:6]
    row_end = remaining <= PAYLOAD_BYTES
    tail = row_end and row + 1 == saved.rows
    destination = saved.address // window
    request = Packet(
        id=saved.id,
        offset=row * saved.row_bytes + col,
        size=size,
        address=saved.address
        + ac.concat(
            ac.four_state("00000000000000000000000000000000"),
            row * saved.stride + col,
        ),
        last=tail,
        reply=0,
        src=own,
        dst=destination[:16],
        delay=saved.delay if tail else 0,
    )
    accepted = command.valid and not sending and outstanding < 8

    # A write becomes visible after one cycle plus its explicit tail delay.
    writing: ac.u1 = 0
    write_packet: Packet = empty_packet()
    wait: ac.u16 = 0
    visible = writing and wait == 0 and sink_ready
    reply_pending: ac.u1 = 0
    reply_packet: Packet = empty_packet()
    # Reserve the single endpoint responder until the tail ACK is injected.
    write_available = not writing or (visible and not write_packet.last)
    receive_space = sink_ready and not reply_pending and write_available
    rsp_space = ac.concat(
        ac.four_state("1"),
        w_space[1:2],
        s_space[1:2],
        e_space[1:2],
        n_space[1:2],
    )
    req_space = ac.concat(
        receive_space,
        w_space[0:1],
        s_space[0:1],
        e_space[0:1],
        n_space[0:1],
    )
    rsp, rsp_credit = Channel(
        own,
        columns,
        1,
        rsp_space,
        reply_packet,
        reply_pending,
        north,
        east,
        south,
        west,
    )
    req, req_credit = Channel(
        own,
        columns,
        0,
        req_space & ~rsp.used,
        request,
        sending,
        north,
        east,
        south,
        west,
    )
    ack = rsp.used[4:5]
    landed = req.used[4:5]

    @ac.rule
    def produce() -> None:
        issued = ac.concat(ac.four_state("000"), accepted)
        retired = ac.concat(ac.four_state("000"), ack)
        outstanding = outstanding + issued - retired
        if accepted:
            saved = command
            sending = 1
            row = 0
            col = 0
        elif req.take:
            if tail:
                sending = 0
            elif row_end:
                row = row + 1
                col = 0
            else:
                col = col + PAYLOAD_BYTES

    @ac.rule
    def receive() -> None:
        if landed:
            writing = 1
            write_packet = req.local
            wait = req.local.delay
        elif visible:
            writing = 0
        elif writing and wait != 0:
            wait = wait - 1

    @ac.rule
    def respond() -> None:
        if visible and write_packet.last:
            reply_pending = 1
            reply_packet = Packet(
                id=write_packet.id,
                offset=write_packet.offset,
                size=0,
                address=write_packet.address,
                last=1,
                reply=1,
                src=own,
                dst=write_packet.src,
                delay=0,
            )
        elif rsp.take:
            reply_pending = 0

    status = Endpoint(
        accepted=accepted,
        injected=Forward(valid=req.take, packet=request),
        delivered=Forward(valid=visible, packet=write_packet),
        ack=Forward(valid=ack, packet=rsp.local),
    )
    return (
        output(rsp.north, req.north, rsp.used[0:1], req.used[0:1]),
        output(rsp.east, req.east, rsp.used[1:2], req.used[1:2]),
        output(rsp.south, req.south, rsp.used[2:3], req.used[2:3]),
        output(rsp.west, req.west, rsp.used[3:4], req.used[3:4]),
        ac.concat(rsp_credit, req_credit),
        status,
    )
