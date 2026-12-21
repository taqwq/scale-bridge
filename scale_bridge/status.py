"""トレイに出す今の状態（スキャンのスレッドとトレイのスレッドで共有）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass
class Status:
    scanner: str = "起動中"
    scan_starts: int = 0
    last_any_adv: datetime | None = None
    last_scale_adv: datetime | None = None
    key_failures: int = 0
