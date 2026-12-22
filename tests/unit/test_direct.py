"""Four-core direct exchange at the common start boundary."""

import json
from pathlib import Path

import pytest

from wse_model.noc.direct import Network, reference

pytestmark = pytest.mark.unit
DATA = Path(__file__).resolve().parents[2] / "src/pycircuit/wse-lite/workloads/allgather"


def test_batches_and_shared_nodes():
    net = Network(**json.loads((DATA / "assumptions.json").read_text())["network"])
    plan = json.loads((DATA / "batches.json").read_text())
    flat = [pair for batch in plan for pair in batch]
    for batches, end in (([[p] for p in flat], 412), (plan, 276)):
        rows = list(reference(net, batches))
        assert rows[-1][0] == end and rows[-1][-1] == 1
        sizes = [row[i] for row in rows for i in (7, 14) if row[i]]
        assert (sum(sizes), len(sizes)) == (12288, 384)
    merged = plan[:4] + [flat[8:10], flat[10:]]
    fault = list(reference(net, merged))[-1]
    assert (fault[0], *fault[-3:]) == (138, 0b0011, 0, 0)
