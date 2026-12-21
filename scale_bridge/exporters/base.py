from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..config import Config, ExporterConfig
from ..models import Measurement

EXPORTER_TYPES: dict[str, type[Exporter]] = {}


def register(type_name: str):
    def deco(cls: type[Exporter]) -> type[Exporter]:
        EXPORTER_TYPES[type_name] = cls
        return cls
    return deco


class Exporter(ABC):
    """送り先 1 つ。send が例外を出さずに返れば送れたとみなす。

    例外を出せば、その記録は送信待ちに残り、間を空けて送り直される。
    同じ記録が 2 回届く可能性（送れた直後に落ちた場合）はゼロにはできないので、
    受け手側で measurement.id を使えば重複を見分けられる。
    """

    def __init__(self, name: str, options: dict[str, Any], config: Config) -> None:
        self.name = name
        self.options = options
        self.config = config

    @abstractmethod
    async def send(self, m: Measurement) -> None: ...

    async def close(self) -> None:
        pass


def build(ec: ExporterConfig, config: Config) -> Exporter:
    try:
        cls = EXPORTER_TYPES[ec.type]
    except KeyError:
        raise ValueError(f"送り先の種類 {ec.type!r} はありません（あるもの: {sorted(EXPORTER_TYPES)}）")
    return cls(ec.name, ec.options, config)
