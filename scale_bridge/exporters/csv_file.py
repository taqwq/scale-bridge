"""CSV に 1 行ずつ足す。

[[exporters]]
type = "csv"
name = "csv"
path = "data/weights.csv"   # プロジェクトのフォルダからの相対パス、または絶対パス
"""

from __future__ import annotations

import asyncio
import csv
from pathlib import Path

from ..config import ROOT
from ..models import Measurement
from .base import Exporter, register

FIELDS = ["id", "measured_at", "weight_kg", "profile_id"]


@register("csv")
class CsvExporter(Exporter):
    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        p = Path(self.options.get("path", "data/weights.csv"))
        self.path = p if p.is_absolute() else ROOT / p

    async def send(self, m: Measurement) -> None:
        await asyncio.to_thread(self._append, m)

    def _append(self, m: Measurement) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = not self.path.exists()
        # Excel で文字化けしないよう BOM 付き UTF-8
        with self.path.open("a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(FIELDS)
            w.writerow([m.id, m.measured_at.isoformat(timespec="seconds"), f"{m.weight_kg:.2f}",
                        m.profile_id if m.profile_id is not None else ""])
