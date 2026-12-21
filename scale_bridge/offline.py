"""体重計の中にたまっている記録を、直接つないで拾う。

PC が切れていた間に乗った分は電波では受け取れないが、体重計の中には残っている。
体重計が起きているときに一度つなぎ、「たまった記録をくれ」（siid 6 / aiid 1）を送って受け取る。
「受け取った」（siid 6 / aiid 2）は送らないので、記録は体重計に残り、Xiaomi Home にもこれまでどおり入る。

つなぎ方は kfirmaymon84/esp32-mirror-weight-tracker の gatt_mi.py、
命令の形は MYHealer/miot-ble-sdk の docs/protocol.md に倣った。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import secrets
import struct
import time
from collections.abc import Callable
from datetime import datetime

from bleak import BleakClient
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .models import Measurement

logger = logging.getLogger(__name__)

AFTER_WEIGHT_SEC = 5   # 体重を受け取ってから、つなぐまで
AFTER_WAKE_SEC = 30    # 体重が来ないまま起きているとき（乗っている途中につながないため）
ASLEEP_SEC = 60        # 電波がこれだけ途切れたら、次の電波は新しく起きたものとみなす
RETRY_SEC = 10
TRIES = 3


def _uuid(n: int) -> str:
    return f"{n:08x}-0000-1000-8000-00805f9b34fb"


CTRL, AUTH, TX, RX, INFO = (_uuid(n) for n in (0x10, 0x19, 0x1A, 0x1B, 0x1C))
RDY, OK, ACK = (bytes.fromhex(h) for h in ("00000101", "00000100", "00000300"))

CAPABILITY = bytes.fromhex("05200200f0")
REQUEST_OFFLINE = bytes.fromhex("0820030005060100")  # 長さ8, tid 3, action, siid 6, aiid 1, 引数0


class Session:
    def __init__(self, client, token: bytes, log) -> None:
        self.c, self.token, self.log = client, token, log
        self.q: dict[str, asyncio.Queue] = {u: asyncio.Queue() for u in (CTRL, AUTH, TX, RX, INFO)}
        self.seq = 0

    async def _listen(self, uuid: str) -> None:
        def on(_, data: bytearray) -> None:
            self.q[uuid].put_nowait(bytes(data))
        await self.c.start_notify(uuid, on)

    async def _write(self, uuid: str, data: bytes) -> None:
        await self.c.write_gatt_char(uuid, data, response=False)

    async def _expect(self, uuid: str, *prefixes: bytes, timeout: float = 10.0) -> bytes:
        async with asyncio.timeout(timeout):
            while True:
                n = await self.q[uuid].get()
                if n.startswith(prefixes):
                    return n
                self.log(f"（読み飛ばし {uuid[6:8]}: {n.hex()}）")

    async def _parcel(self, uuid: str, kind: int, timeout: float = 10.0) -> bytes:
        """1 通で届く形と、分けて届く形の両方を受ける。"""
        head = await self._expect(uuid, bytes([0, 0, 2, kind]), bytes([0, 0, 0, kind]), timeout=timeout)
        if head[2] == 2:
            await self._write(uuid, ACK)
            return head[4:]
        await self._write(uuid, RDY)
        body = bytearray()
        async with asyncio.timeout(20):
            for i in range(1, int.from_bytes(head[4:6], "little") + 1):
                frame = await self.q[uuid].get()
                if int.from_bytes(frame[:2], "little") != i:
                    raise RuntimeError(f"分割の番号が合いません（{i} 番目に {frame[:2].hex()}）")
                body.extend(frame[2:])
        await self._write(uuid, OK)
        return bytes(body)

    async def login(self) -> None:
        for u in (RX, TX, INFO):
            await self._listen(u)
        for cmd in ("00", "01", "080100", "03"):  # アプリと同じ、機器情報の問い合わせ
            await self._write(INFO, bytes.fromhex(cmd))
            try:
                await asyncio.wait_for(self.q[INFO].get(), 2)
            except TimeoutError:
                pass
        await self._listen(AUTH)
        await self._write(CTRL, b"\xa4")
        try:
            n = await self._expect(AUTH, bytes.fromhex("00000400"), timeout=3)
            await self._write(AUTH, bytes.fromhex("00000500") + n[4:])
            n = await self._expect(AUTH, bytes.fromhex("00000401"), timeout=3)
            mirror = bytes.fromhex("00000501") + n[4:]
            for i in range(0, len(mirror), 20):
                await self._write(AUTH, mirror[i:i + 20])
        except TimeoutError:
            self.log("（長さの取り決めは省かれました）")
        await self._listen(CTRL)

        await self._write(CTRL, bytes.fromhex("24000000"))
        mine = secrets.token_bytes(16)
        await self._write(AUTH, bytes.fromhex("0000000b0100"))
        await self._expect(AUTH, RDY)
        await self._write(AUTH, b"\x01\x00" + mine)
        await self._expect(AUTH, OK)
        theirs = await self._parcel(AUTH, 0x0D)
        proof = await self._parcel(AUTH, 0x0C)

        k = HKDF(hashes.SHA256(), 64, mine + theirs, b"mible-login-info").derive(self.token)
        self.dev_key, self.app_key, self.dev_iv, self.app_iv = k[:16], k[16:32], k[32:36], k[36:40]
        self._dev_cipher = AESCCM(self.dev_key, tag_length=4)
        self._app_cipher = AESCCM(self.app_key, tag_length=4)
        if not hmac.compare_digest(proof, hmac.digest(self.dev_key, theirs + mine, hashlib.sha256)):
            raise PermissionError("接続用の鍵が体重計と合いません")
        await self._write(AUTH, bytes.fromhex("0000000a0100"))
        await self._expect(AUTH, RDY)
        await self._write(AUTH, b"\x01\x00" + hmac.digest(self.app_key, mine + theirs, hashlib.sha256))
        await self._expect(AUTH, OK)

    async def send(self, plain: bytes) -> None:
        nonce = self.app_iv + bytes(4) + struct.pack("<I", self.seq)
        ct = self._app_cipher.encrypt(nonce, plain, None)
        await self._write(TX, bytes.fromhex("000000000100"))
        await self._expect(TX, RDY)
        await self._write(TX, b"\x01\x00" + struct.pack("<H", self.seq) + ct)
        await self._expect(TX, OK)
        self.seq += 1

    async def receive(self, timeout: float) -> bytes:
        body = await self._parcel(RX, 0, timeout)
        nonce = self.dev_iv + bytes(4) + body[:2] + bytes(2)
        return self._dev_cipher.decrypt(nonce, body[2:], None)

    async def keepalive(self) -> None:
        while True:
            if await self.q[AUTH].get() == bytes.fromhex("000001050100"):
                await self._write(AUTH, bytes.fromhex("000005040100"))


def describe(p: bytes) -> str:
    """イベント（op 7）と action の返事（op 6）を読める形にする。ほかは 16 進のまま。"""
    if len(p) >= 7 and p[4] == 6:
        return f"action の返事: tid={p[2] | p[3] << 8} code={int.from_bytes(p[5:7], 'little', signed=True)} 残り={p[7:].hex()}"
    if len(p) >= 9 and p[4] == 7:
        out, i = [f"イベント siid={p[5]} eiid={p[6] | p[7] << 8}"], 9
        for _ in range(p[8]):
            if i + 4 > len(p):
                out.append(f"（途中で終了: {p[i:].hex()}）")
                break
            piid, tl = struct.unpack_from("<HH", p, i)
            kind, n = tl >> 12, tl & 0xFFF
            if i + 4 + n > len(p):
                out.append(f"piid={piid}（長さ不足: {p[i + 4:].hex()}）")
                break
            v = p[i + 4:i + 4 + n]
            out.append(f"piid={piid} " + (repr(v.decode("utf-8", "replace")) if kind == 10
                                            else str(int.from_bytes(v, "little"))))
            i += 4 + n
        return " / ".join(out)
    return p.hex()


async def read_offline(client, token: bytes, log: Callable[[str], None] = logger.debug,
                       wait: float = 6.0) -> list[bytes]:
    """つないだ client からたまった記録のイベントを受け取る。wait 秒なにも来なければ終わり。"""
    s = Session(client, token, log)
    await s.login()
    pong = asyncio.create_task(s.keepalive())
    got: list[bytes] = []
    try:
        await s.send(CAPABILITY)
        log("取り決めの返事: " + describe(await s.receive(10)))
        await s.send(REQUEST_OFFLINE)
        while True:
            try:
                p = await s.receive(wait)
            except TimeoutError:
                break
            got.append(p)
            log(describe(p))
    finally:
        pong.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pong
    reply = next((p for p in got if len(p) >= 7 and p[4] == 6), None)
    if reply is None or reply[5:7] != b"\0\0":
        raise RuntimeError(f"体重計が記録の求めに応じませんでした: {[p.hex() for p in got]}")
    return got


def parse_records(events: list[bytes]) -> list[Measurement]:
    """「番号,アカウント,人,体重x100,?,時刻」が _ でつながった文字列を記録にする。"""
    out = []
    for p in events:
        if len(p) < 13 or p[4:8] != bytes([7, 6, 1, 0]):  # siid 6 / eiid 1 だけ
            continue
        size = int.from_bytes(p[11:13], "little") & 0xFFF
        for rec in filter(None, p[13:13 + size].decode("ascii", "replace").split("_")):
            try:
                f = rec.split(",")
                out.append(Measurement(
                    measured_at=datetime.fromtimestamp(int(f[5])).astimezone(),
                    weight_kg=int(f[3]) / 100, profile_id=int(f[2]),
                    frame_counter=-1, raw_hex=rec))
            except (IndexError, ValueError, OSError):
                logger.warning("読めない記録が体重計にありました: %s", rec)
    return sorted(out, key=lambda m: m.measured_at)


async def fetch(mac: str, token: bytes) -> list[Measurement]:
    async with BleakClient(mac, timeout=20) as client:
        return parse_records(await read_offline(client, token))


class OfflineSync:
    """体重計が起きるたびに 1 回つなぎ、たまった記録を on_records に渡す。"""

    def __init__(self, fetch: Callable, on_records: Callable[[list[Measurement]], None]) -> None:
        self._fetch, self._on_records = fetch, on_records
        self._last_adv = float("-inf")
        self._due: float | None = None
        self._tries = 0
        self._wake = asyncio.Event()

    def saw_scale(self, weight: bool) -> None:
        now = time.monotonic()
        if weight:
            self._due, self._tries = now + AFTER_WEIGHT_SEC, 0
            self._wake.set()
        elif now - self._last_adv > ASLEEP_SEC:
            self._due, self._tries = now + AFTER_WAKE_SEC, 0
            self._wake.set()
        self._last_adv = now

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            self._wake.clear()
            if self._due is not None:
                delay = self._due - time.monotonic()
                if delay <= 0:
                    await self._once()
                    continue
                timeout: float | None = delay
            else:
                timeout = None
            waiter = asyncio.create_task(self._wake.wait())
            stopper = asyncio.create_task(stop.wait())
            try:
                await asyncio.wait({waiter, stopper}, timeout=timeout,
                                   return_when=asyncio.FIRST_COMPLETED)
            finally:
                for t in (waiter, stopper):
                    if not t.done():
                        t.cancel()
                await asyncio.gather(waiter, stopper, return_exceptions=True)

    async def _once(self) -> None:
        self._due = None
        self._tries += 1
        try:
            records = await asyncio.wait_for(self._fetch(), 90)
        except Exception as e:
            again = self._tries < TRIES and not isinstance(e, PermissionError)
            logger.warning("体重計にたまった記録を読めませんでした（%s: %s）。%s", type(e).__name__, e,
                           f"{RETRY_SEC} 秒後にもう一度" if again else "次に体重計が起きたときに読みます")
            if again and self._due is None:
                self._due = time.monotonic() + RETRY_SEC
            return
        finally:
            self._last_adv = time.monotonic()  # つないでいた間の途切れを、眠ったと数えない
        self._on_records(records)
