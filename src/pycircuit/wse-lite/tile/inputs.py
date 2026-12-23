"""Reproducible FP32 stimulus for deployments without an input archive."""

import math

import numpy as np


def inputs_for(plan):
    rng = np.random.default_rng(42)
    inputs = {}
    for name in plan["initial"]:
        root, _, part = name.partition(".")
        _, rows, cols, parts = plan["buffers"][root]
        shape = (math.prod(plan["mesh"]), rows, cols // parts if part else cols)
        # Multiples of one quarter keep the example products exactly representable.
        values = rng.integers(-3, 4, size=shape, dtype=np.int16)
        inputs[name] = values.astype(np.float32) * np.float32(0.25)
    return inputs
