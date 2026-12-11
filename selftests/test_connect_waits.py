"""Selftests for ConnectClient's ready-check waits (task long-poll, backoff).

No network: the client's httpx transport is a MockTransport and time.sleep /
time.time are patched so the tests are instant and deterministic.
"""

from __future__ import annotations

import httpx
import pytest

from vip.clients import connect as connect_mod
from vip.clients.connect import ConnectClient, _backoff


class _Clock:
    """Fake time: sleep advances the clock, and so can a mocked request."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(connect_mod.time, "time", c.time)
    monkeypatch.setattr(connect_mod.time, "sleep", c.sleep)
    return c


def _client(handler) -> ConnectClient:
    cc = ConnectClient("https://connect.example.com", api_key="k")
    cc._client.close()
    cc._client = httpx.Client(
        base_url="https://connect.example.com/__api__",
        transport=httpx.MockTransport(handler),
        timeout=30.0,
    )
    return cc


def test_backoff_doubles_and_caps():
    assert [_backoff(n) for n in range(6)] == [0.5, 1.0, 2.0, 4.0, 5.0, 5.0]
    assert _backoff(0, initial=0.25, cap=1.0) == 0.25
    assert _backoff(9, initial=0.25, cap=1.0) == 1.0


def test_get_task_raises_read_timeout_above_wait():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["timeout"] = request.extensions["timeout"]
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json={"finished": True})

    cc = _client(handler)
    cc.get_task("t", wait=20)
    assert seen["params"] == {"first": "0", "wait": "20"}
    assert seen["timeout"]["read"] >= 30.0


def test_wait_for_task_does_not_sleep_between_unfinished_polls(clock):
    waits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        waits.append(request.url.params["wait"])
        clock.now += 1  # the server held the request
        finished = len(waits) == 4
        return httpx.Response(200, json={"finished": finished, "output": ["x"] * len(waits)})

    task = _client(handler).wait_for_task("t", timeout=60)
    assert task["finished"] is True
    assert len(waits) == 4
    assert clock.sleeps == []
    assert all(1 <= int(w) <= 20 for w in waits)


def test_wait_for_task_long_poll_bounded_by_remaining_time(clock):
    waits: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        waits.append(int(request.url.params["wait"]))
        clock.now += waits[-1]
        return httpx.Response(200, json={"finished": False})

    task = _client(handler).wait_for_task("t", timeout=25)
    assert task == {"finished": False}
    assert waits[0] == 20  # capped at what Connect accepts
    assert waits[1] == 5  # then only what is left before the deadline
    assert clock.sleeps == []


def test_wait_for_task_backoff_grows_on_transient_errors_and_resets(clock):
    codes = [503, 502, 504, 200, 503, 200]
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        code = codes[calls["n"]]
        calls["n"] += 1
        if code != 200:
            return httpx.Response(code)
        return httpx.Response(200, json={"finished": calls["n"] == len(codes)})

    task = _client(handler).wait_for_task("t", timeout=60)
    assert task["finished"] is True
    # 0.5, 1, 2 for the first run of errors; a good poll resets to 0.5.
    assert clock.sleeps == [0.5, 1.0, 2.0, 0.5]


def test_wait_for_task_read_timeout_is_retried(clock):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json={"finished": True})

    assert _client(handler).wait_for_task("t", timeout=60)["finished"] is True
    assert clock.sleeps == [0.5]


def test_wait_for_task_non_transient_error_propagates(clock):
    cc = _client(lambda request: httpx.Response(500))
    with pytest.raises(httpx.HTTPStatusError):
        cc.wait_for_task("t", timeout=60)


def test_wait_for_task_deadline_respected_with_persistent_errors(clock):
    cc = _client(lambda request: httpx.Response(503))
    task = cc.wait_for_task("t", timeout=10)
    assert task == {}
    assert sum(clock.sleeps) < 10 + 3 * 5  # loop stops at the deadline; final fetch is bounded
    assert max(clock.sleeps) <= 5.0


def test_wait_for_system_check_backs_off_instead_of_fixed_sleep(clock):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"status": "done" if calls["n"] == 6 else "running"})

    check = _client(handler).wait_for_system_check("c", timeout=300)
    assert check["status"] == "done"
    assert clock.sleeps == [0.5, 1.0, 2.0, 4.0, 5.0]


def test_wait_for_system_check_deadline_and_final_error(clock):
    cc = _client(lambda request: httpx.Response(503))
    with pytest.raises(httpx.HTTPStatusError):
        cc.wait_for_system_check("c", timeout=5)
    assert max(clock.sleeps) <= 5.0


def test_delete_content_verified_settle_backs_off_up_to_cap(clock):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200)  # never gone

    cc = _client(handler)
    assert cc._delete_content_verified("g", retries=4, settle_seconds=0.6) is False
    assert clock.sleeps == [0.25, 0.5, 0.6]
