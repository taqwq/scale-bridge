"""config.toml を読む。"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class ScaleConfig:
    mac: str
    bindkey: str
    token: bytes | None = None


@dataclass
class ScanConfig:
    mode: str = "passive"
    # 周りの BLE 機器の電波が何秒届かなければ、スキャンが止まったとみなして立て直すか
    silence_restart_sec: float = 300.0


@dataclass
class DedupConfig:
    # 同じ人のほぼ同じ体重がこの秒数以内に続いたら、同じ乗車として 1 件にまとめる
    window_sec: float = 90.0
    tolerance_kg: float = 0.2


@dataclass
class ExporterConfig:
    type: str
    name: str
    enabled: bool = True
    # 追加した送り先に、それより前の記録もさかのぼって送るか
    backfill: bool = False
    options: dict[str, Any] = field(default_factory=dict)


@dataclass
class Config:
    scale: ScaleConfig
    scan: ScanConfig
    dedup: DedupConfig
    exporters: list[ExporterConfig]
    sections: dict[str, Any]  # 送り先が自分の設定（[gmail] など）を引くため
    data_dir: Path
    log_dir: Path
    log_level: str = "INFO"


def load(path: Path | None = None) -> Config:
    path = path or ROOT / "config.toml"
    with path.open("rb") as f:
        raw = tomllib.load(f)

    scale = raw.get("scale", {})
    bindkey = scale.get("bindkey", "")
    if not scale.get("mac") or len(bindkey) != 32:
        raise ValueError("config.toml の [scale] に mac と 32 文字の bindkey が要ります")
    try:
        bytes.fromhex(bindkey)
    except ValueError as e:
        raise ValueError("config.toml の [scale].bindkey は 32 文字の 16 進文字列である必要があります") from e

    token: bytes | None = None
    if raw_token := scale.get("token"):
        try:
            token = bytes.fromhex(str(raw_token))
        except ValueError as e:
            raise ValueError("config.toml の [scale].token は 16 進文字列である必要があります") from e

    exporters = []
    for i, e in enumerate(raw.get("exporters", [])):
        e = dict(e)
        etype = e.pop("type")
        exporters.append(ExporterConfig(
            type=etype,
            name=e.pop("name", f"{etype}{i}"),
            enabled=e.pop("enabled", True),
            backfill=e.pop("backfill", False),
            options=e,
        ))
    names = [e.name for e in exporters]
    if len(names) != len(set(names)):
        raise ValueError(f"送り先の name が重なっています: {names}")

    paths = raw.get("paths", {})
    return Config(
        scale=ScaleConfig(mac=scale["mac"].upper(), bindkey=bindkey.lower(), token=token),
        scan=ScanConfig(**raw.get("scan", {})),
        dedup=DedupConfig(**raw.get("dedup", {})),
        exporters=exporters,
        sections=raw,
        data_dir=ROOT / paths.get("data_dir", "data"),
        log_dir=ROOT / paths.get("log_dir", "logs"),
        log_level=raw.get("log", {}).get("level", "INFO"),
    )
