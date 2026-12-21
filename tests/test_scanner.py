"""スキャンの立て直しを、偽のスキャナで確かめる。"""

from __future__ import annotations

import asyncio

from scale_bridge import scanner as sc
from scale_bridge.status import Status


class FakeScanner:
    starts = 0
    fail_first = 0

    def __init__(self, cb, scanning_mode):
        self.cb = cb

    async def start(self):
        FakeScanner.starts += 1
        if FakeScanner.fail_first:
            FakeScanner.fail_first -= 1
            raise OSError("Bluetooth がオフ")

    async def stop(self):
        pass


def run_for(sec, monkeypatch, silence, fail_first=0):
    monkeypatch.setattr(sc, "BleakScanner", FakeScanner)
    monkeypatch.setattr(sc, "CHECK_EVERY_SEC", 0.05)
    FakeScanner.starts, FakeScanner.fail_first = 0, fail_first
    status = Status()
    sup = sc.ScanSupervisor("passive", silence, lambda *a: None, status, lambda: None)

    async def go():
        stop = asyncio.Event()
        task = asyncio.create_task(sup.run(stop))
        await asyncio.sleep(sec)
        stop.set()
        await asyncio.wait_for(task, 5)
    asyncio.run(go())
    return status


def test_restarts_when_no_adverts(monkeypatch):
    run_for(2.6, monkeypatch, silence=0.1)
    assert FakeScanner.starts >= 2


def test_keeps_running_when_quiet_is_short(monkeypatch):
    run_for(0.4, monkeypatch, silence=60)
    assert FakeScanner.starts == 1


def test_retries_when_start_fails(monkeypatch):
    async def fast(stop, sec):
        await asyncio.sleep(0.01)
    monkeypatch.setattr(sc, "_sleep_or_stop", fast)
    status = run_for(0.3, monkeypatch, silence=60, fail_first=2)
    assert FakeScanner.starts >= 3
