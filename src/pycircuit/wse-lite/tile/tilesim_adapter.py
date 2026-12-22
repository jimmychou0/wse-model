"""Temporary core model. Only this module depends on the TileSim snapshot."""

from core.backend.evaluation import DurationResult, EventEvaluator
from core.common.entity import CoreUnit
from core.common.tile_op_enum import TileOpCode
from core.frontend.ir.mir.event_view import Event, ResourceId

UNITS = {
    "TLSU": CoreUnit.AIC_MTE2,
    "CUBE": CoreUnit.CUBE,
    "VEC": CoreUnit.VEC,
    "TMU": CoreUnit.AIC_SCALAR,
}
OPCODES = {
    "linx.tload": TileOpCode.COPY,
    "linx.tstore": TileOpCode.COPY,
    "linx.tmatmul": TileOpCode.MMAD,
    "linx.tadd": TileOpCode.ADD,
    "linx.texp": TileOpCode.EXP,
    "linx.trowmax": TileOpCode.ROWMAX_SINGLE,
    "linx.trowsum": TileOpCode.ROWSUM_SINGLE,
    "linx.trowexpandsub": TileOpCode.SUB,
    "linx.trowexpanddiv": TileOpCode.DIV,
    "copy": TileOpCode.COPY,
    "publish": TileOpCode.SCALAR_AIC,
}


class Costs:
    def estimate(self, event):
        return event.attrs["cost"]


class TileSimCores:
    def __init__(self, cores):
        self.sim = EventEvaluator(cv_group_num=cores, duration_provider=Costs())
        self.events = {}

    def bind(self, index, task, latency):
        self.events[index] = Event(
            index,
            OPCODES[task.op],
            ResourceId(UNITS[task.unit], physical_core=task.core),
            attrs={"cost": DurationResult(latency=latency, cycles=latency)},
        )

    def reset(self):
        self.sim._reset_runtime_state()

    def schedule(self, index, ready):
        event = self.events[index]
        event.attrs["_schedule_not_before"] = ready
        self.sim._schedule_event(event)
        timing = self.sim._timings[index]
        return int(timing.start), int(timing.end)
