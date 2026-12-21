"""体重計にたまった記録の読み取りと取り込みを、偽の体重計で確かめる。"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import struct
from datetime import datetime, timedelta

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from scale_bridge import offline as of
from scale_bridge.models import Measurement
from scale_bridge.store import Store

TOKEN = bytes(range(12))
RECORDS = "13,1,1,7260,0,1797876313_14,1,1,7260,0,1797876452_15,1,1,7280,0,1797876957_16,1,1,7300,0,1797888122"


class FakeScale:
    """実機とのやりとりの順番をまねる。記録は 40 バイトずつに分けて返す。"""

    def __init__(self, token=TOKEN, records=RECORDS):
        self.token, self.records = token, records
        self.cb, self.step, self.seq, self.commands, self.queue = {}, None, 0, [], []

    async def start_notify(self, uuid, cb):
        self.cb[uuid] = cb

    def notify(self, uuid, data):
        self.cb[uuid](None, bytearray(data))

    def queue_message(self, plain):
        q = struct.pack("<H", self.seq)
        self.seq += 1
        self.queue.append(q + AESCCM(self.k[:16], tag_length=4).encrypt(
            self.k[32:36] + bytes(4) + q + bytes(2), plain, None))

    def next_message(self):
        if self.queue:
            m = self.queue.pop(0)
            self.frames = [m[i:i + 40] for i in range(0, len(m), 40)]
            self.notify(of.RX, bytes(4) + struct.pack("<H", len(self.frames)))

    async def write_gatt_char(self, uuid, d, response=False):
        if uuid == of.AUTH:
            if d == bytes.fromhex("0000000b0100"):
                self.step = "key"
                self.notify(of.AUTH, of.RDY)
            elif self.step == "key":
                app, dev = d[2:], secrets.token_bytes(16)
                self.k = HKDF(hashes.SHA256(), 64, app + dev, b"mible-login-info").derive(self.token)
                self.proof = hmac.digest(self.k[:16], dev + app, hashlib.sha256)
                self.step = "proof"
                self.notify(of.AUTH, of.OK)
                self.notify(of.AUTH, b"\0\0\2\x0d" + dev)
            elif self.step == "proof" and d == of.ACK:
                self.notify(of.AUTH, b"\0\0\2\x0c" + self.proof)
                self.step = "wait"
            elif d == bytes.fromhex("0000000a0100"):
                self.step = "info"
                self.notify(of.AUTH, of.RDY)
            elif self.step == "info":
                self.step = "done"
                self.notify(of.AUTH, of.OK)
        elif uuid == of.TX:
            if d == bytes.fromhex("000000000100"):
                self.notify(of.TX, of.RDY)
                return
            p = AESCCM(self.k[16:32], tag_length=4).decrypt(
                self.k[36:40] + bytes(4) + d[2:4] + bytes(2), d[4:], None)
            self.commands.append(p)
            self.notify(of.TX, of.OK)
            if p == of.CAPABILITY:
                self.queue_message(p)
            else:
                self.queue_message(bytes.fromhex("07200300060000"))
                v = self.records.encode()
                body = struct.pack("<HBBHBHH", 9, 7, 6, 1, 1, 1, 0xA000 | len(v)) + v
                self.queue_message(struct.pack("<H", 0x2000 | (len(body) + 2)) + body)
            self.next_message()
        elif uuid == of.RX:
            if d == of.RDY:
                for i, f in enumerate(self.frames):
                    self.notify(of.RX, struct.pack("<H", i + 1) + f)
            elif d == of.OK:
                self.next_message()


def test_reads_records_and_never_confirms():
    scale = FakeScale()
    got = of.parse_records(asyncio.run(of.read_offline(scale, TOKEN, wait=0.2)))
    assert [(m.weight_kg, m.profile_id, int(m.measured_at.timestamp())) for m in got] == [
        (72.6, 1, 1797876313), (72.6, 1, 1797876452), (72.8, 1, 1797876957), (73.0, 1, 1797888122)]
    assert scale.commands == [of.CAPABILITY, of.REQUEST_OFFLINE]


def test_no_records():
    assert of.parse_records(asyncio.run(of.read_offline(FakeScale(records=""), TOKEN, wait=0.2))) == []


def test_wrong_key_sends_no_command():
    scale = FakeScale(token=bytes(12))
    with pytest.raises(PermissionError):
        asyncio.run(of.read_offline(scale, TOKEN, wait=0.2))
    assert scale.commands == []


def test_describe_handles_truncated_event():
    truncated = bytes([0, 0, 0, 0, 7, 6, 1, 0, 2, 1, 0])  # 引数 2 個と宣言して途中で切れている
    out = of.describe(truncated)
    assert "siid=6" in out


def m(t, kg, frame=-1, who=1):
    return Measurement(measured_at=t, weight_kg=kg, profile_id=who, frame_counter=frame)


def test_only_missing_records_are_added(tmp_path):
    store = Store(tmp_path / "t.db")
    t = datetime.fromtimestamp(1797888122).astimezone()
    store.add_measurement(m(t - timedelta(seconds=1), 73.0, 183), ["x"], 90, 0.2)
    stored = [m(t - timedelta(hours=3), 72.8), m(t - timedelta(minutes=5), 72.9), m(t, 73.0),
              m(t, 73.0, who=2)]
    first = [store.add_stored(r, ["x"], 90, 0.2) for r in stored]
    assert [bool(r) for r in first] == [True, True, False, True]
    assert not any(store.add_stored(r, ["x"], 90, 0.2) for r in stored)  # 毎回同じものが返っても増えない
    assert store.add_measurement(m(t + timedelta(minutes=10), 73.0, 184), ["x"], 90, 0.2)
    assert len(store.due_deliveries("x")) == 5


def test_sync_runs_once_per_wake_and_retries(monkeypatch):
    for k, v in {"AFTER_WEIGHT_SEC": 0, "AFTER_WAKE_SEC": 0, "RETRY_SEC": 0}.items():
        monkeypatch.setattr(of, k, v)
    calls, got = [], []

    async def fetch():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("切れた")
        return ["r"]

    async def go():
        sync, stop = of.OfflineSync(fetch, got.append), asyncio.Event()
        task = asyncio.create_task(sync.run(stop))
        sync.saw_scale(weight=False)
        for _ in range(35):
            await asyncio.sleep(0.1)
            sync.saw_scale(weight=False)  # 起きている間の電波では、読み直さない
        assert (len(calls), len(got)) == (2, 1)
        sync.saw_scale(weight=True)
        await asyncio.sleep(1.2)
        stop.set()
        await task
    asyncio.run(go())
    assert (len(calls), len(got)) == (3, 2)
