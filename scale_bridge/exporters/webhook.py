"""任意の URL に JSON を POST する（Google Apps Script の doPost など）。

[[exporters]]
type = "webhook"
name = "sheet"
url = "https://script.google.com/macros/s/XXXX/exec"
# headers = { Authorization = "Bearer ..." }

送る中身: {"id": 1, "measured_at": "2026-12-22T07:12:00+09:00", "weight_kg": 72.8, "profile_id": 1}
2xx が返れば送れたとみなす。
"""

from __future__ import annotations

import aiohttp

from ..models import Measurement
from .base import Exporter, register


@register("webhook")
class WebhookExporter(Exporter):
    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        if not self.options.get("url"):
            raise ValueError(f"送り先 {self.name}: url が要ります")
        self.url = self.options["url"]
        self.headers = self.options.get("headers", {})
        self._session: aiohttp.ClientSession | None = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        return self._session

    async def send(self, m: Measurement) -> None:
        payload = {
            "id": m.id,
            "measured_at": m.measured_at.isoformat(timespec="seconds"),
            "weight_kg": m.weight_kg,
            "profile_id": m.profile_id,
        }
        session = self._get_session()
        async with session.post(self.url, json=payload, headers=self.headers) as r:
            if not 200 <= r.status < 300:
                raise RuntimeError(f"HTTP {r.status}: {(await r.text())[:200]}")

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None
