"""TileSim event adapter for two fixed Linx mm calls, with a PGAS boundary."""

from core.backend.evaluation import DurationResult, EventEvaluator
from core.common.entity import CoreUnit
from core.common.tile_op_enum import TileOpCode
from core.frontend.ir.mir.event_view import Event, PredecessorKind, ResourceId

# These are distinct TileSim resource identities. No Ascend cost model is used.
TLSU = CoreUnit.AIC_MTE2
CUBE = CoreUnit.CUBE
PUBLISH = CoreUnit.AIC_SCALAR


class AssumedCycles:
    def estimate(self, event):
        return event.attrs["assumed_cost"]


class TileCores:
    """One TileSim timeline shared by four physical cores. All times in cycles."""

    def __init__(self, config):
        for name, value in config.items():
            if name == "block_store_until_end":
                if type(value) is not bool:
                    raise ValueError(f"{name} must be boolean")
            elif type(value) is not int or value < 0:
                raise ValueError(f"{name} must be nonnegative integer cycles")
        self.cost = config
        self.sim = EventEvaluator(cv_group_num=4, duration_provider=AssumedCycles())
        self.sim._reset_runtime_state()
        self.events = []
        self.gates = {}
        self.outputs = []
        self.group = None
        self.weights = []

    def event(self, rank, name, duration, *deps, unit=None, earliest=0):
        """Keep the snapshot-specific EventEvaluator interface in this adapter."""
        resource = ResourceId(unit, physical_core=rank) if unit is not None else None
        opcode = {TLSU: TileOpCode.COPY, CUBE: TileOpCode.MMAD}.get(unit, TileOpCode.SCALAR_AIC)
        event = Event(
            len(self.events),
            opcode,
            resource,
            attrs={
                "name": name,
                "rank": rank,
                "assumed_cost": DurationResult(latency=duration, cycles=duration),
                "_schedule_not_before": earliest,
            },
        )
        for dep in deps:
            event.add_predecessor(
                dep, PredecessorKind.SYNC if unit is None else PredecessorKind.RAW
            )
        self.sim._schedule_event(event)
        self.events.append(event)
        return event.id

    @property
    def trace(self):
        """Materialize a detailed trace only when requested."""
        rows = []
        for event in self.events:
            timing = self.sim._timings[event.id]
            unit = event.resource.unit if event.resource else None
            rows.append(
                {
                    "id": event.id,
                    "rank": event.attrs["rank"],
                    "event": event.attrs["name"],
                    "deps": [dep.event_id for dep in event.predecessors],
                    "resource": {TLSU: "TLSU", CUBE: "CUBE", PUBLISH: "publish"}.get(unit),
                    "start": int(timing.start),
                    "end": int(timing.end),
                }
            )
        return rows

    def load(self, r, tensor, *deps):
        load = self.event(r, f"TLOAD {tensor}", self.cost["load"], *deps, unit=TLSU)
        return load, self.event(r, f"publish {tensor}", self.cost["publish"], load, unit=PUBLISH)

    def mm(self, r, a, b, output, *fence):
        issue = self.event(r, "issue MM", self.cost["issue"], a, b)
        mm = self.event(r, f"TMATMUL for {output}", self.cost["matmul"], issue, unit=CUBE)
        publish = self.event(r, "publish D", self.cost["publish"], mm, unit=PUBLISH)
        release = self.event(r, "issue store", self.cost["issue"], publish, *fence)
        return mm, self.event(r, f"TSTORE {output}", self.cost["store"], release, unit=TLSU)

    def produce(self):
        """Prepare Y, the local G contribution and prefetched V before launch."""
        ready = []
        for r in range(4):
            _, x = self.load(r, "X")
            _, w = self.load(r, "W")
            _, y = self.mm(r, x, w, "Y")
            own = self.event(r, "self copy", self.cost["self_copy"], y, unit=TLSU)
            _, v = self.load(r, "V", own)
            self.weights.append(v)
            ready.append(self.event(r, "ready", self.cost["ready_to_center"], own, v))
        launch = self.event(None, "BSP start", self.cost["start_distribution"], *ready)
        self.origin = int(self.sim._timings[launch].end)
        # The producer does not depend on a schedule. In this fixed-cost,
        # cache-off graph only predecessor times and resource availability cross S.
        self.ready_at_start = self.sim._resource_ready.copy()
        self.producer_times = self.sim._timings.copy()
        return self.origin

    def _consumers(self, receipts, end, group):
        self.group = group
        fence = self.event(None, "last write", 0, earliest=self.origin + end)
        self.fence = fence
        group_count = self.event(None, "group count", self.cost["count"], fence) if group else None
        for r in range(4):
            arrivals = []
            for src, tick in receipts[r]:
                gate = self.event(r, f"visible from {src}", 0, earliest=self.origin + tick)
                self.gates[r, src] = gate
                arrivals.append(gate)
            counts = (
                [group_count]
                if group
                else [self.event(r, "increment", self.cost["count"], a) for a in arrivals]
            )
            notice = self.event(r, "notify", self.cost["notify"], *counts)
            wait = self.event(r, "wait", self.cost["wait_consume"], notice)
            issue = self.event(r, "issue load", self.cost["issue"], wait, *arrivals)
            load, g = self.load(r, "G", issue)
            embargo = (fence,) if self.cost["block_store_until_end"] else ()
            matmul, store = self.mm(r, g, self.weights[r], "Z", *embargo)
            self.outputs.append((wait, load, matmul, store))

    def consume(self, receipts, end, group):
        """Reuse static dependencies, clearing TileSim timing and resources for every candidate."""
        if any(
            sorted(src for src, _ in receipts[r]) != [s for s in range(4) if s != r]
            for r in range(4)
        ):
            raise ValueError("each core needs all three remote tails")
        if self.group is None:
            self._consumers(receipts, end, group)
        else:
            if self.group != group:
                raise ValueError("new synchronization scope requires a new event graph")
            self.events[self.fence].attrs["_schedule_not_before"] = self.origin + end
            for r, writes in enumerate(receipts):
                for src, tick in writes:
                    self.events[self.gates[r, src]].attrs["_schedule_not_before"] = (
                        self.origin + tick
                    )
            self.sim._reset_runtime_state()
            self.sim._timings.update(self.producer_times)
            self.sim._resource_ready.update(self.ready_at_start)
            for event in self.events[self.fence :]:
                self.sim._schedule_event(event)

        times = self.sim._timings
        return [
            {
                "visible": max(t for _, t in receipts[r]),
                "wait": int(times[wait].end) - self.origin,
                "tload": int(times[load].start) - self.origin,
                "mm": int(times[mm].start) - self.origin,
                "store": int(times[store].start) - self.origin,
                "z": int(times[store].end) - self.origin,
            }
            for r, (wait, load, mm, store) in enumerate(self.outputs)
        ]
