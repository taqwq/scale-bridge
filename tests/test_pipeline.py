"""合成した S200 の暗号化パケットで、復号 → 重複排除 → 送信と送り直し を確かめる。"""

from __future__ import annotations

import asyncio
import os
import struct
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

from scale_bridge.config import Config, DedupConfig, ExporterConfig, ScaleConfig, ScanConfig
from scale_bridge.decoder import MIBEACON_UUID, ScaleDecoder
from scale_bridge.dispatcher import Dispatcher
from scale_bridge.exporters import Exporter, build
from scale_bridge.exporters.gmail import format_mail
from scale_bridge.store import Store

MAC = "AA:BB:CC:DD:EE:FF"
KEY = os.urandom(16)


def frame(weight: float, counter: int, profile: int = 1, key: bytes = KEY, pid: int = 0x4DCC) -> bytes:
    hdr = struct.pack("<HHB", 0x5948, pid, counter)
    obj = struct.pack("<HB", 0x4E16, 9) + struct.pack("<BII", profile, round(weight * 100), 0)
    ext = b"\x06\x00\x00"
    nonce = bytes.fromhex(MAC.replace(":", ""))[::-1] + hdr[2:5] + ext
    ct = AESCCM(key, tag_length=4).encrypt(nonce, obj, b"\x11")
    return hdr + ct[:-4] + ext + ct[-4:]


IDLE = struct.pack("<HHB", 0x5910, 0x4DCC, 0) + bytes.fromhex(MAC.replace(":", ""))[::-1]
T0 = datetime(2026, 12, 22, 7, 0).astimezone()


def decode(dec: ScaleDecoder, data: bytes, t: datetime = T0, addr: str = MAC):
    return dec.decode(addr, -60, "Xiaomi Scale S200", {MIBEACON_UUID: data}, t)


def test_decode_s200_with_new_product_id():
    m = decode(ScaleDecoder(MAC, KEY.hex()), frame(72.8, 178))
    assert m.weight_kg == 72.8 and m.profile_id == 1 and m.frame_counter == 178


def test_ignores_idle_other_device_and_wrong_key():
    dec = ScaleDecoder(MAC, KEY.hex())
    assert decode(dec, IDLE) is None
    assert decode(dec, frame(72.8, 1), addr="AA:AA:AA:AA:AA:AA") is None
    assert decode(dec, frame(72.8, 1, key=os.urandom(16))) is None
    assert dec.key_failures == 1


def test_one_step_on_becomes_one_record(tmp_path: Path):
    dec = ScaleDecoder(MAC, KEY.hex())
    store = Store(tmp_path / "t.db")
    saved = []
    # 1 回の乗車で同じ電波が 6 回、そのあと 30 秒後に乗り直して同じ体重（別の番号）
    for i in range(6):
        m = decode(dec, frame(72.8, 178), T0 + timedelta(milliseconds=200 * i))
        saved.append(store.add_measurement(m, ["x"], 90, 0.2))
    m = decode(dec, frame(72.85, 179), T0 + timedelta(seconds=30))
    saved.append(store.add_measurement(m, ["x"], 90, 0.2))
    # 翌日はもちろん別の記録
    m = decode(dec, frame(72.6, 180), T0 + timedelta(days=1))
    saved.append(store.add_measurement(m, ["x"], 90, 0.2))
    assert [s.weight_kg for s in saved if s] == [72.8, 72.6]


def test_different_people_are_kept(tmp_path: Path):
    dec = ScaleDecoder(MAC, KEY.hex())
    store = Store(tmp_path / "t.db")
    a = store.add_measurement(decode(dec, frame(72.8, 10, profile=1)), ["x"], 90, 0.2)
    b = store.add_measurement(decode(dec, frame(72.8, 11, profile=2), T0 + timedelta(seconds=20)), ["x"], 90, 0.2)
    assert a and b


class Flaky(Exporter):
    def __init__(self, fails: int) -> None:
        super().__init__("flaky", {}, None)
        self.fails = fails
        self.sent: list[int] = []

    async def send(self, m):
        if self.fails:
            self.fails -= 1
            raise ConnectionError("ネットが切れている")
        self.sent.append(m.id)


def test_failed_send_stays_queued_and_is_retried(tmp_path: Path):
    dec = ScaleDecoder(MAC, KEY.hex())
    store = Store(tmp_path / "t.db")
    exp = Flaky(fails=1)
    m1 = store.add_measurement(decode(dec, frame(72.8, 1)), ["flaky"], 90, 0.2)
    m2 = store.add_measurement(decode(dec, frame(72.4, 2), T0 + timedelta(hours=12)), ["flaky"], 90, 0.2)
    d = Dispatcher(store, [exp])

    asyncio.run(d._drain(exp))
    assert exp.sent == []  # 1 件目で失敗し、順番を守って止まる
    assert store.summary()["pending"]["flaky"][0] == 2

    asyncio.run(d._drain(exp))
    assert exp.sent == []  # 30 秒の待ちの間は送らない

    store.retry_now()  # スリープ明け、または「今すぐ送り直す」
    asyncio.run(d._drain(exp))
    assert exp.sent == [m1.id, m2.id]
    assert store.summary()["pending"] == {}

    # 再起動しても、送ったものは送り直さない
    store.close()
    store2 = Store(tmp_path / "t.db")
    assert store2.due_deliveries("flaky") == []


def test_backfill_for_new_exporter(tmp_path: Path):
    dec = ScaleDecoder(MAC, KEY.hex())
    store = Store(tmp_path / "t.db")
    store.register_exporters({"a": False})
    store.add_measurement(decode(dec, frame(72.8, 1)), ["a"], 90, 0.2)
    store.register_exporters({"a": False, "old": False, "new": True})
    assert store.due_deliveries("old") == []
    assert len(store.due_deliveries("new")) == 1


def _config(tmp_path: Path) -> Config:
    return Config(scale=ScaleConfig(MAC, KEY.hex()), scan=ScanConfig(), dedup=DedupConfig(),
                  exporters=[], sections={}, data_dir=tmp_path, log_dir=tmp_path)


def test_csv_exporter(tmp_path: Path):
    dec = ScaleDecoder(MAC, KEY.hex())
    store = Store(tmp_path / "t.db")
    m = store.add_measurement(decode(dec, frame(72.8, 1)), ["csv"], 90, 0.2)
    exp = build(ExporterConfig("csv", "csv", options={"path": str(tmp_path / "w.csv")}), _config(tmp_path))
    asyncio.run(exp.send(m))
    asyncio.run(exp.send(m))
    lines = (tmp_path / "w.csv").read_text("utf-8-sig").splitlines()
    assert lines[0] == "id,measured_at,weight_kg,profile_id"
    assert lines[1].endswith(",72.80,1") and len(lines) == 3


def test_unknown_exporter_type(tmp_path: Path):
    with pytest.raises(ValueError):
        build(ExporterConfig("fax", "fax"), _config(tmp_path))


def test_mail_format():
    from scale_bridge.models import Measurement
    subject, body = format_mail(Measurement(T0, 72.8, 1, 5, id=3), "[体重]")
    assert subject == "[体重] 2026-12-22 07:00 72.80 kg"
    assert "体重: 72.80 kg" in body


def test_config_validates_bindkey_and_token(tmp_path: Path):
    from scale_bridge import config as config_mod

    ok = tmp_path / "ok.toml"
    ok.write_text(f'[scale]\nmac = "{MAC}"\nbindkey = "{KEY.hex()}"\ntoken = "00112233445566778899aabb"\n', "utf-8")
    cfg = config_mod.load(ok)
    assert cfg.scale.token == bytes.fromhex("00112233445566778899aabb")

    bad_token = tmp_path / "bad_token.toml"
    bad_token.write_text(f'[scale]\nmac = "{MAC}"\nbindkey = "{KEY.hex()}"\ntoken = "not-hex"\n', "utf-8")
    with pytest.raises(ValueError):
        config_mod.load(bad_token)

    bad_key = tmp_path / "bad_key.toml"
    bad_key.write_text(f'[scale]\nmac = "{MAC}"\nbindkey = "{"z" * 32}"\n', "utf-8")
    with pytest.raises(ValueError):
        config_mod.load(bad_key)


def test_store_transaction_rolls_back_on_error(tmp_path: Path):
    store = Store(tmp_path / "t.db")
    with pytest.raises(RuntimeError):
        with store._lock, store._tx():
            store._db.execute(
                "INSERT INTO measurements(measured_at, weight_kg, profile_id, frame_counter) "
                "VALUES (?, ?, ?, ?)", (T0.isoformat(), 70.0, 1, 1))
            raise RuntimeError("途中失敗")
    assert store.summary()["last"] is None
    store.close()


def test_dispatcher_drains_more_than_batch_limit_and_parallel(tmp_path: Path):
    dec = ScaleDecoder(MAC, KEY.hex())
    store = Store(tmp_path / "t.db")
    for i in range(25):
        m = decode(dec, frame(70.0 + i * 0.1, i), T0 + timedelta(minutes=i * 5))
        store.add_measurement(m, ["fast", "slow"], 90, 0.2)

    class SlowOrFast(Exporter):
        def __init__(self, name: str, delay: float) -> None:
            super().__init__(name, {}, None)
            self.delay = delay
            self.sent: list[int] = []

        async def send(self, m):
            if self.delay:
                await asyncio.sleep(self.delay)
            self.sent.append(m.id)

    fast, slow = SlowOrFast("fast", 0.0), SlowOrFast("slow", 0.005)
    d = Dispatcher(store, [fast, slow])

    async def go():
        stop = asyncio.Event()
        task = asyncio.create_task(d.run(stop))
        for _ in range(100):
            if len(fast.sent) == 25 and len(slow.sent) == 25:
                break
            await asyncio.sleep(0.02)
        stop.set()
        await asyncio.wait_for(task, 5)

    asyncio.run(go())
    assert len(fast.sent) == 25 and len(slow.sent) == 25
    assert store.summary()["pending"] == {}
    store.close()


def test_webhook_exporter_reuses_session_and_closes(tmp_path: Path, monkeypatch):
    from scale_bridge.exporters import webhook as wh_mod
    from scale_bridge.models import Measurement

    created = []

    class FakeResp:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

    class FakeSession:
        def __init__(self, **kw):
            self.closed = False
            self.posts = 0
            created.append(self)

        def post(self, *a, **kw):
            self.posts += 1
            return FakeResp()

        async def close(self):
            self.closed = True

    monkeypatch.setattr(wh_mod.aiohttp, "ClientSession", FakeSession)
    exp = build(ExporterConfig("webhook", "wh", options={"url": "https://example.test"}), _config(tmp_path))

    async def go():
        m = Measurement(T0, 72.8, 1, 1, id=1)
        await exp.send(m)
        await exp.send(m)
        await exp.close()

    asyncio.run(go())
    assert len(created) == 1 and created[0].posts == 2 and created[0].closed


def test_tray_refresh_skips_redundant_updates(tmp_path: Path):
    from scale_bridge.status import Status
    from scale_bridge.tray import Tray

    store = Store(tmp_path / "t.db")
    status = Status(scanner="受信中")
    tray = Tray(status, store, str(tmp_path / "a.log"), str(tmp_path), lambda: None, lambda: None)

    summary_calls = 0
    orig_summary = store.summary

    def counted_summary():
        nonlocal summary_calls
        summary_calls += 1
        return orig_summary()

    menu_updates = 0
    tray.store.summary = counted_summary

    def count_menu():
        nonlocal menu_updates
        menu_updates += 1

    tray.icon.update_menu = count_menu
    tray.refresh()
    tray.refresh()
    assert summary_calls == 2  # 各 refresh で 1 回だけ
    assert menu_updates == 1   # 状態が変わらない 2 回目は更新しない
    store.close()
