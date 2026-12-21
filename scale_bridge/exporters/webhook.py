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

    async def send(self, m: Measurement) -> None:
        payload = {
            "id": m.id,
            "measured_at": m.measured_at.isoformat(timespec="seconds"),
            "weight_kg": m.weight_kg,
            "profile_id": m.profile_id,
        }
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.post(self.url, json=payload, headers=self.headers) as r:
                if not 200 <= r.status < 300:
                    raise RuntimeError(f"HTTP {r.status}: {(await r.text())[:200]}")
