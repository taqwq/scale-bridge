from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Measurement:
    """1 回の乗車で確定した体重。"""

    measured_at: datetime  # 受信した時刻（ローカル時刻、タイムゾーン付き）
    weight_kg: float
    profile_id: int | None  # 体重計が判別した人（Xiaomi Home の利用者番号）
    frame_counter: int  # MiBeacon のフレーム番号（同じ乗車の重複を見分ける）
    rssi: int | None = None
    raw_hex: str = ""
    id: int | None = None  # 保存後に付く番号
