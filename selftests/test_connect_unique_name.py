"""A scenario that creates Connect content must not reuse a fixed, shared name."""

from __future__ import annotations

from vip_tests.connect.conftest import unique_content_name


def test_unique_content_name_keeps_prefix_and_differs_each_call():
    names = {unique_content_name("vip-scheduled-test") for _ in range(50)}

    assert len(names) == 50
    assert all(n.startswith("vip-scheduled-test-") for n in names)
