"""BLE スキャンを動かし続ける。止まったら立て直す。

止まったとみなすのは次のとき:
- 周りの BLE 機器の電波が silence_restart_sec 秒届かない（Bluetooth スタックの不調）
- 時計が大きく飛んだ（スリープからの復帰）
- スキャンの開始で例外が出た（Bluetooth がオフ、アダプタが外れた）→ 間を空けて試し続ける
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import datetime

from bleak import BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from .status import Status

log = logging.getLogger(__name__)

AdvHandler = Callable[[str, int | None, str | None, dict[str, bytes], datetime], None]

CHECK_EVERY_SEC = 10
SLEEP_JUMP_SEC = 60  # 10 秒ごとの見回りで、時計がこれ以上進んでいたらスリープ明けとみなす
HEARTBEAT_SEC = 3600  # この間隔で受信の件数をログに残す


class ScanSupervisor:
    def __init__(self, mode: str, silence_restart_sec: float, on_adv: AdvHandler,
                 status: Status, on_resume: Callable[[], None]) -> None:
        self.mode = mode
        self.silence = silence_restart_sec
        self.on_adv = on_adv
        self.status = status
        self.on_resume = on_resume
        self._last_any = time.monotonic()
        self._count = 0
        self._beat = time.monotonic()

    def _callback(self, device: BLEDevice, adv: AdvertisementData) -> None:
        self._last_any = time.monotonic()
        self._count += 1
        self.status.last_any_adv = datetime.now().astimezone()
        try:
            self.on_adv(device.address, adv.rssi, adv.local_name, adv.service_data,
                        datetime.now().astimezone())
        except Exception:
            log.exception("電波の処理で例外")

    async def run(self, stop: asyncio.Event) -> None:
        backoff = 5.0
        while not stop.is_set():
            scanner = BleakScanner(self._callback, scanning_mode=self.mode)
            try:
                await scanner.start()
            except Exception as e:
                self.status.scanner = f"開始できない: {e}"
                log.warning("スキャンを開始できません（%s）。%d 秒後にもう一度", e, backoff)
                await _sleep_or_stop(stop, backoff)
                backoff = min(backoff * 2, 300)
                continue

            backoff = 5.0
            self._last_any = time.monotonic()
            self.status.scanner = "受信中"
            self.status.scan_starts += 1
            log.info("スキャン開始（%s）", self.mode)
            reason = await self._watch(stop)
            try:
                await asyncio.wait_for(scanner.stop(), 15)
            except Exception as e:
                log.warning("スキャンの停止で例外（無視して続ける）: %s", e)
            if reason:
                self.status.scanner = f"立て直し中（{reason}）"
                log.warning("スキャンを立て直します: %s", reason)
                await _sleep_or_stop(stop, 2)
        self.status.scanner = "停止"

    async def _watch(self, stop: asyncio.Event) -> str | None:
        """止まる理由が見つかるまで見回る。stop されたら None。"""
        wall = time.time()
        while not stop.is_set():
            await _sleep_or_stop(stop, CHECK_EVERY_SEC)
            now_wall = time.time()
            jumped = now_wall - wall - CHECK_EVERY_SEC
            wall = now_wall
            if jumped > SLEEP_JUMP_SEC:
                self.on_resume()
                return f"スリープ明け（{jumped:.0f} 秒の空白）"
            if time.monotonic() - self._beat >= HEARTBEAT_SEC:
                scale = self.status.last_scale_adv
                log.info("直近 %d 分の受信: %d 件（体重計の最後の電波: %s）",
                         HEARTBEAT_SEC // 60, self._count,
                         f"{scale:%m/%d %H:%M}" if scale else "なし")
                self._count = 0
                self._beat = time.monotonic()
            quiet = time.monotonic() - self._last_any
            if quiet > self.silence:
                return f"{quiet:.0f} 秒間どの電波も届かない"
        return None


async def _sleep_or_stop(stop: asyncio.Event, sec: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), sec)
    except asyncio.TimeoutError:
        pass
