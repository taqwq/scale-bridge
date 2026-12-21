"""送信待ちの列を、送り先ごとに古い順に送る。失敗したら間を空けて送り直す。"""

from __future__ import annotations

import asyncio
import logging

from .exporters import Exporter
from .store import Store

log = logging.getLogger(__name__)

IDLE_POLL_SEC = 30
SEND_TIMEOUT_SEC = 90


class Dispatcher:
    def __init__(self, store: Store, exporters: list[Exporter]) -> None:
        self.store = store
        self.exporters = exporters
        self._wake = asyncio.Event()

    def wake(self) -> None:
        """新しい記録が入ったときや、スリープ明けに呼ぶ。"""
        self._wake.set()

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            self._wake.clear()
            for exp in self.exporters:
                await self._drain(exp)
            waiter = asyncio.ensure_future(self._wake.wait())
            stopper = asyncio.ensure_future(stop.wait())
            await asyncio.wait({waiter, stopper}, timeout=IDLE_POLL_SEC,
                               return_when=asyncio.FIRST_COMPLETED)
            waiter.cancel()
            stopper.cancel()
        for exp in self.exporters:
            try:
                await exp.close()
            except Exception:
                log.exception("送り先 %s の後始末で例外", exp.name)

    async def _drain(self, exp: Exporter) -> None:
        for m in self.store.due_deliveries(exp.name):
            try:
                await asyncio.wait_for(exp.send(m), SEND_TIMEOUT_SEC)
            except Exception as e:
                err = f"{type(e).__name__}: {e}"
                delay = self.store.mark_failed(m.id, exp.name, err)
                log.warning("送り先 %s に記録 %s を送れませんでした（%s）。%d 秒後に送り直します",
                            exp.name, m.id, err, delay)
                return  # 順番を守るため、この送り先は次の回にまわす
            self.store.mark_done(m.id, exp.name)
            log.info("送り先 %s に記録 %s（%.2f kg）を送りました", exp.name, m.id, m.weight_kg)
