"""Bind verified Linx functions and a static placement to one event graph."""

from collections import defaultdict
from dataclasses import dataclass
from typing import Protocol

import tile_native


@dataclass(frozen=True)
class View:
    offset: int
    rows: int
    cols: int
    stride: int
    parts: tuple


def layout(buffers, window):
    """A view can also be addressed as independent column partitions."""
    views = {}
    occupied = []
    for name, spec in buffers.items():
        start, rows, cols, count = spec
        if "." in name or min(rows, cols, count) <= 0 or start < 0 or cols % count:
            raise ValueError(f"invalid buffer {name}")
        stride = cols * 4
        end = start + rows * stride
        if end > window or any(start < b and a < end for a, b in occupied):
            raise ValueError(f"overlap or window overflow for {name}")
        occupied.append((start, end))
        parts = tuple(f"{name}.{i}" for i in range(count)) if count > 1 else (name,)
        views[name] = View(start, rows, cols, stride, parts)
        if count == 1:
            continue
        for index, part in enumerate(parts):
            views[part] = View(
                start + index * (stride // count), rows, cols // count, stride, (part,)
            )
    return views


@dataclass
class Task:
    op: str
    core: int
    deps: list
    detail: dict
    unit: str | None = None


class CoreModel(Protocol):
    """The event queue resolves dependencies before requesting resource timing."""

    def bind(self, index: int, task: Task, latency: int) -> None: ...
    def reset(self) -> None: ...
    def schedule(self, index: int, ready: int) -> tuple[int, int]: ...


class Program:
    def __init__(self, ir, plan, machine, core_model: CoreModel | None = None):
        if machine["status"] != "assumed":
            raise ValueError("expected an explicitly assumed profile")
        if set(machine) != {"status", "window", "issue", "sync", "operations"}:
            raise ValueError("unexpected machine profile keys")
        self.profile = machine
        self.funcs = tile_native.read_linx(str(ir))
        rows, cols = plan["mesh"]
        self.cols = cols
        self.cores = rows * cols
        self.window = machine["window"]
        if not 0 < self.window <= 2**32:
            raise ValueError("PGAS offsets must fit 32 bits")
        self.views = layout(plan["buffers"], self.window)
        self.initial = set(plan["initial"])
        self.engine = tile_native.Engine(rows, cols, self.window)
        if core_model is None:
            from .tilesim_adapter import TileSimCores

            core_model = TileSimCores(self.cores)
        self.core_model = core_model
        self.tasks = []
        self.ids = {}
        self.readers = defaultdict(set)
        self.writers = {
            (core, part): None
            for core in range(self.cores)
            for name in self.initial
            for part in self.views[name].parts
        }
        for command in plan["tasks"]:
            self.bind(command)
        if not self.tasks:
            raise ValueError("empty program")

    def add(self, op, core, deps, detail, cost=0, put=()):
        if not 0 <= core < self.cores:
            raise ValueError(f"invalid physical core {core}")
        index = len(self.tasks)
        task = Task(op, core, sorted(set(deps)), detail)
        if op.startswith("linx.") or op in ("publish", "copy"):
            task.unit, latency = self.profile["operations"][op]
            if type(latency) is not int or latency < 0:
                raise ValueError(f"invalid cost for {op}")
            self.core_model.bind(index, task, latency)
            cost = -1
        elif cost < 0:
            raise ValueError("negative delay")
        self.engine.add(task.deps, cost, put)
        self.tasks.append(task)
        return index

    def keys(self, core, name):
        if not 0 <= core < self.cores:
            raise ValueError(f"invalid physical core {core}")
        return [(core, part) for part in self.views[name].parts]

    def dependencies(self, reads, writes, deps):
        """Read the current version. Protect previous readers and writers on reuse."""
        result = set(deps)
        for key in reads:
            if key not in self.writers:
                raise ValueError(f"read before delivery: {key}")
        for key in reads + writes:
            previous = self.writers.get(key)
            if previous is not None:
                result.add(previous)
        for key in writes:
            result.update(self.readers[key])
        return result

    def commit(self, reads, writes, reader, writer):
        for key in reads:
            self.readers[key].add(reader)
        for key in writes:
            self.readers[key].clear()
            self.writers[key] = writer

    def call(self, cmd, deps):
        core, args = cmd["core"], cmd["args"]
        arity, shapes, ops = self.funcs[cmd["call"]]
        if len(args) != arity or not ops:
            raise ValueError("wrong Linx argument count or empty function")
        operands = []
        for index, name in enumerate(args):
            view = self.views[name]
            if shapes[index] != (view.rows, view.cols):
                raise ValueError(f"shape mismatch for {name}")
            operands.append(self.keys(core, name))
        # Allocations are private to one invocation, including repeated calls.
        scope = len(self.tasks)
        operands.extend([(core, scope, i)] for i in range(arity, len(shapes)))
        completed = []
        gates = cmd.get("gates", {})
        if not set(gates) <= set(args):
            raise ValueError("unknown gated argument")
        for op, indices in ops:
            if op not in self.profile["operations"]:
                raise ValueError(f"unsupported operation {op}")
            reads = [key for i in indices[:-1] for key in operands[i]]
            writes = operands[indices[-1]]
            before = self.dependencies(reads, writes, deps)
            for i in indices:
                if i < arity and args[i] in gates:
                    before.add(self.ids[gates[args[i]]])
            if op != "linx.tload" or before:
                before = [self.add("issue", core, before, {}, self.profile["issue"])]
            detail = {
                "function": cmd["call"],
                "scope": scope,
                "operands": indices,
                "shapes": [shapes[i] for i in indices],
            }
            if op in ("linx.tload", "linx.tstore"):
                detail["buffer"] = args[indices[0 if op == "linx.tload" else -1]]
            run = self.add(op, core, before, detail)
            done = run
            if indices[-1] >= arity:
                done = self.add("publish", core, [run], {"tile": indices[-1]})
            self.commit(reads, writes, run, done)
            completed.append(done)
        return self.add("return", core, completed, {"function": cmd["call"]})

    def transfer(self, cmd, deps):
        src, source, dst, target = cmd["transfer"]
        a, b = self.views[source], self.views[target]
        if (a.rows, a.cols) != (b.rows, b.cols):
            raise ValueError("transfer shape mismatch")
        reads = self.keys(src, source)
        writes = self.keys(dst, target)
        before = self.dependencies(reads, writes, deps)
        address = dst * self.window + b.offset
        data = {
            "source": source,
            "target": target,
            "destination": dst,
            "src_address": src * self.window + a.offset,
            "address": address,
            "rows": a.rows,
            "row_bytes": a.cols * 4,
            "src_stride": a.stride,
            "dst_stride": b.stride,
        }
        if src == dst:
            if cmd.get("delay", 0):
                raise ValueError("tail delay applies only to remote writes")
            done = self.add("copy", src, before, data)
        else:
            put = [src, address, a.rows, a.cols * 4, b.stride]
            done = self.add("PUT", src, before, data, cmd.get("delay", 0), put)
        # The transfer holds its source view until its destination is visible.
        self.commit(reads, writes, done, done)
        return done

    def bind(self, cmd):
        deps = [self.ids[name] for name in cmd.get("after", [])]
        if len({"call", "transfer", "sync"} & cmd.keys()) != 1:
            raise ValueError("expected one call, transfer or sync")
        if "call" in cmd:
            done = self.call(cmd, deps)
        elif "transfer" in cmd:
            done = self.transfer(cmd, deps)
        else:
            done = self.add(
                "sync",
                cmd["core"],
                deps,
                {"name": cmd["id"]},
                self.profile["sync"][cmd["sync"]],
            )
        if "id" in cmd:
            if cmd["id"] in self.ids:
                raise ValueError("duplicate task id")
            self.ids[cmd["id"]] = done

    def run(self, *, inputs, capture=True):
        """Execute FP32 inputs stacked by physical core on a fresh network."""
        if set(inputs) != self.initial:
            raise ValueError(f"expected inputs {sorted(self.initial)}")
        self.core_model.reset()
        values = tile_native.Values(
            self.cores,
            self.window,
            self.views,
            self.tasks,
            inputs,
        )
        result = self.engine.run(self.core_model.schedule, capture, values)
        self.outputs = values.outputs
        return result
