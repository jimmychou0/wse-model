"""XY unicast through a logical mesh with strided row payloads."""

import pytest

from wse_model.noc.unicast import fragments, stations

pytestmark = pytest.mark.unit


def test_xy_paths_and_partial_rows():
    assert stations(0, 3, 2) == [0, 1, 3]
    assert stations(3, 0, 2) == [3, 2, 0]
    assert list(fragments(2, 64, 52)) == [(0, 52), (52, 12), (64, 52), (116, 12)]
