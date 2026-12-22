# ruff: noqa: F823, F841, N802
"""Two direct PGAS streams on a 2x2 patch. A capacity breach is terminal."""

from program import Boot, Startup

import pycircuit as ac


@ac.struct
class Profile:
    columns: ac.u4
    horizontal: ac.u1
    capacity: ac.u2
    payload: ac.u7
    hop: ac.u8
    write: ac.u8
    stride: ac.u15
    event_mode: ac.u1


@ac.struct
class Put:
    src: ac.u2
    base: ac.u32  # PGAS window + G offset
    tail_delay: ac.u8


@ac.struct
class Batch:
    first: Put
    second: Put
    dual: ac.u1
    last: ac.u1


@ac.struct
class Stream:
    inject: ac.u4
    forward: ac.u4
    eject: ac.u4
    src_offset: ac.u10
    address: ac.u32
    size: ac.u7
    tail: ac.u1
    finished: ac.u1
    tail_age: ac.u16
    next_node: ac.u2
    dest: ac.u2


def mask(node: ac.u2) -> ac.u4:
    return ac.four_state("0001") << node


def row_parts(width: ac.u16, payload: ac.u16) -> ac.u16:
    return (width - 1) // payload + 1


def target_address(base: ac.u32, src: ac.u32, row: ac.u32, stride: ac.u32, off: ac.u32) -> ac.u32:
    return base + src * 64 + row * stride + off


def stream(p: Profile, task: Put, age: ac.u16, active: ac.u1) -> Stream:
    # Adjacent ranks have at most one turn. No path comes from the task image.
    window = task.base[15:20]
    columns: ac.u5 = p.columns
    y: ac.u1 = 1 if window >= columns else 0
    x = window - columns if window >= columns else window
    dest = ac.concat(y, x[:1])
    src = task.src
    turn = (src ^ dest) == 3
    corner = ac.concat(src[1:2], dest[:1]) if p.horizontal else ac.concat(dest[1:2], src[:1])
    first = corner if turn else dest

    # Under constant-rate, no-queue assumptions each stage carries one contiguous
    # train. A fragment's ordinal is its local age minus that stage's flight time.
    payload: ac.u16 = p.payload
    hop: ac.u16 = p.hop
    write: ac.u16 = p.write
    delay: ac.u16 = task.tail_delay
    parts = row_parts(64, payload if payload != 0 else 1)
    count = parts * 16
    flight = hop * 2 if turn else hop
    write_start = flight + write
    seq = age - write_start
    last = write_start + count - 1 + delay
    injecting = active and age < count
    forwarding = active and turn and age >= hop and age - hop < count
    ejecting = active and age >= flight and age - flight < count
    tail = active and age == last
    visible = tail or (active and age >= write_start and seq < count - 1)
    beat = count - 1 if tail else seq
    row = beat // parts
    offset = (beat % parts) * payload
    length = 64 - offset if offset + payload > 64 else payload
    target = target_address(task.base, src, row, p.stride, offset)
    return Stream(
        inject=mask(src) if injecting else 0,
        forward=mask(corner) if forwarding else 0,
        eject=mask(dest) if ejecting else 0,
        src_offset=ac.concat(row[:4], offset[:6]) if visible else 0,
        address=target if visible else 0,
        size=length[:7] if visible else 0,
        tail=1 if tail else 0,
        finished=1 if age >= last else 0,
        tail_age=last,
        next_node=first,
        dest=dest,
    )


def link_overlap(a: Stream, b: Stream) -> ac.u1:
    # Same origin AND next station. Opposite directions are independent.
    return (
        1
        if (
            ((a.inject & b.inject) != 0 and a.next_node == b.next_node)
            or ((a.inject & b.forward) != 0 and a.next_node == b.dest)
            or ((a.forward & b.inject) != 0 and a.dest == b.next_node)
            or ((a.forward & b.forward) != 0 and a.dest == b.dest)
        )
        else 0
    )


def next_event(age: ac.u16, hop: ac.u16, dual: ac.u1, a: Stream, b: Stream) -> ac.u16:
    # Each stage holds a fixed set of nodes/links for a contiguous burst.
    # Demand can only rise on a stage start: 0, hop or (for a turn) 2*hop.
    # Even on a single stream we must visit its actual write-visible tail.
    earlier_b = dual and not b.finished and (a.finished or b.tail_age < a.tail_age)
    tail = b.tail_age if earlier_b else a.tail_age
    turn = a.next_node != a.dest or b.next_node != b.dest
    second = hop * 2 if dual and turn and age < hop * 2 and hop * 2 < tail else tail
    return hop if dual and age < hop else second


@ac.module
def AllGather(
    boot: Boot, profile: Profile, data: Batch
) -> tuple[ac.u4, Stream, Stream, ac.u4, ac.u1, ac.u1, ac.u16]:
    running, traffic, load = Startup(boot)
    config: Profile = Profile()
    program: ac.table[16, Batch] = 0
    batch: ac.u4 = 0
    age: ac.u16 = 0
    first_cycle: ac.u16 = 1
    stopped: ac.u1 = 0

    @ac.rule
    def preload() -> None:
        if load:
            program[boot.address[:4]] = data
            config = profile

    current = program[batch]
    active = running & ~stopped
    a = stream(config, current.first, age, active)
    b = stream(config, current.second, age, active & current.dual)
    shared = (a.inject | a.forward | a.eject) & (b.inject | b.forward | b.eject)
    over = shared if config.capacity == 1 else 0
    link = link_overlap(a, b)
    tick = first_cycle + age
    jump = next_event(age, config.hop, current.dual, a, b)
    finished = a.finished and (not current.dual or b.finished)
    done = active and finished and current.last and over == 0 and not link

    @ac.rule
    def advance() -> None:
        if active:
            if over != 0 or link or done:
                stopped = 1
            elif finished:
                first_cycle = tick + 1
                age = 0
                batch = batch + 1
            else:
                age = jump if config.event_mode else age + 1

    return batch, a, b, over, link, 1 if done else 0, tick
