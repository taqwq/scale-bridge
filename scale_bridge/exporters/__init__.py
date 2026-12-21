"""送り先。新しい送り先は、このフォルダに 1 ファイル足して @register("種類") を付ける。"""

from .base import EXPORTER_TYPES, Exporter, build, register
from . import csv_file, gmail, webhook  # noqa: F401  登録のために読み込む

__all__ = ["EXPORTER_TYPES", "Exporter", "build", "register"]
