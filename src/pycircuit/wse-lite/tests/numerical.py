"""Independent NumPy references for the Linx workloads."""

import os
from pathlib import Path

import numpy as np
from tile.inputs import inputs_for


def check_outputs(plan, inputs, outputs):
    """Compute expected values from original operands, independent of the schedule."""
    if "A" in inputs:
        # Core 1 receives A from core 0 and adds its own C before forwarding.
        received = inputs["A"][0]
        result = received + inputs["C"][1]
        np.testing.assert_array_equal(outputs["B"][1], received)
        np.testing.assert_array_equal(outputs["D"][1], result)
        np.testing.assert_array_equal(outputs["E"][2], result)
        return

    y = inputs["X"] @ inputs["W"]
    np.testing.assert_array_equal(outputs["Y"], y)
    if "G" in plan["buffers"]:
        # Every receiver gets the same columns in source rank order.
        gathered = np.concatenate(y, axis=1)
        expected = np.broadcast_to(gathered, (len(y), *gathered.shape))
        np.testing.assert_array_equal(outputs["G"], expected)
        np.testing.assert_array_equal(outputs["Z"], gathered @ inputs["V"])


def check_softmax(profile):
    from tile.program import Program

    ir = Path(os.environ["PTOAS_ROOT"]) / "test/lit/pto/linx/softmax.pto"
    plan = {
        "mesh": [1, 1],
        "buffers": {"X": [0, 7, 13, 1], "Y": [512, 7, 13, 1]},
        "initial": ["X"],
        "tasks": [{"core": 0, "call": "softmax_tail", "args": ["X", "Y"]}],
    }
    inputs = inputs_for(plan)
    # A large shift in each row exercises the subtraction before exponentiation.
    inputs["X"] += np.linspace(-128, 128, 7, dtype=np.float32)[:, None]
    x = inputs["X"].astype(np.float64)
    weights = np.exp(x - x.max(axis=-1, keepdims=True))
    expected = weights / weights.sum(axis=-1, keepdims=True)
    program = Program(ir, plan, profile)
    program.run(inputs=inputs)
    np.testing.assert_allclose(program.outputs["Y"], expected, rtol=1e-5, atol=1e-7)
    print("PASS Linx softmax_tail against NumPy")
