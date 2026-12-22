"""One port per station, with both routing orders."""

import pytest

from wse_model.noc.unicast import reserve, stations

pytestmark = pytest.mark.unit


def test_injection_waits_for_the_other_senders_forwarding():
    busy = set()
    assert stations(0, 3, 2) == [0, 1, 3]
    assert stations(0, 3, 2, False) == [0, 2, 3]
    assert reserve(busy, stations(0, 3, 2), 0, 32, 1) == 0
    assert reserve(busy, stations(1, 2, 2), 0, 32, 1) == 33
