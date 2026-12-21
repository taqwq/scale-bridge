"""SQLite への記録と、送り先ごとの送信待ちの列。

measurements: 確定した体重 1 件 = 1 行
deliveries:   (記録, 送り先) ごとに 1 行。pending → done。失敗したら次に試す時刻を延ばす
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from .models import Measurement

SCHEMA = """
CREATE TABLE IF NOT EXISTS measurements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    measured_at TEXT NOT NULL,
    weight_kg REAL NOT NULL,
    profile_id INTEGER,
    frame_counter INTEGER NOT NULL,
    rssi INTEGER,
    raw_hex TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE TABLE IF NOT EXISTS deliveries (
    measurement_id INTEGER NOT NULL REFERENCES measurements(id),
    exporter TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending / done
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL,
    last_error TEXT,
    delivered_at TEXT,
    PRIMARY KEY (measurement_id, exporter)
);
CREATE INDEX IF NOT EXISTS measurements_measured_at ON measurements(measured_at);
CREATE INDEX IF NOT EXISTS deliveries_due ON deliveries(status, next_attempt_at);
CREATE INDEX IF NOT EXISTS deliveries_exporter_status ON deliveries(exporter, status);
CREATE TABLE IF NOT EXISTS exporters_seen (
    name TEXT PRIMARY KEY,
    first_seen_at TEXT NOT NULL
);
"""


def _now() -> datetime:
    return datetime.now().astimezone()


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def _tx(self):
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        else:
            self._db.execute("COMMIT")

    # --- 送り先の登録 ---------------------------------------------------------

    def register_exporters(self, names_backfill: dict[str, bool]) -> None:
        """設定にある送り先を覚える。新しく足された送り先は、backfill なら過去分も積む。"""
        with self._lock, self._tx():
            for name, backfill in names_backfill.items():
                cur = self._db.execute(
                    "INSERT OR IGNORE INTO exporters_seen(name, first_seen_at) VALUES (?, ?)",
                    (name, _now().isoformat()))
                if cur.rowcount and backfill:
                    self._db.execute(
                        "INSERT OR IGNORE INTO deliveries(measurement_id, exporter, next_attempt_at) "
                        "SELECT id, ?, ? FROM measurements", (name, _now().isoformat()))

    # --- 記録 -----------------------------------------------------------------

    def add_measurement(self, m: Measurement, exporters: list[str],
                        window_sec: float, tolerance_kg: float) -> Measurement | None:
        """重複でなければ保存し、送り先ごとの送信待ちを積む。重複なら None。"""
        since = (m.measured_at - timedelta(seconds=window_sec)).isoformat()
        with self._lock, self._tx():
            recent = self._db.execute(
                "SELECT frame_counter, weight_kg, profile_id FROM measurements "
                "WHERE measured_at >= ? ORDER BY measured_at DESC", (since,)).fetchall()
            for r in recent:
                if r["frame_counter"] == m.frame_counter:
                    return None
                if r["profile_id"] == m.profile_id and abs(r["weight_kg"] - m.weight_kg) <= tolerance_kg:
                    return None
            return self._insert(m, exporters)

    def _insert(self, m: Measurement, exporters: list[str]) -> Measurement:
        cur = self._db.execute(
            "INSERT INTO measurements(measured_at, weight_kg, profile_id, frame_counter, rssi, raw_hex) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (m.measured_at.isoformat(), m.weight_kg, m.profile_id, m.frame_counter, m.rssi, m.raw_hex))
        now = _now().isoformat()
        self._db.executemany(
            "INSERT INTO deliveries(measurement_id, exporter, next_attempt_at) VALUES (?, ?, ?)",
            [(cur.lastrowid, name, now) for name in exporters])
        return Measurement(**{**m.__dict__, "id": cur.lastrowid})

    def add_stored(self, m: Measurement, exporters: list[str],
                   window_sec: float, tolerance_kg: float) -> Measurement | None:
        """体重計にたまっていた記録を保存する。その時刻の前後に同じ人の同じ体重があれば None。"""
        t = m.measured_at.timestamp()
        # タイムゾーン差を考慮して前後 1 日の余裕を持たせ、インデックスで粗く絞ってから厳密比較する
        margin = timedelta(seconds=window_sec + 86400)
        lo = (m.measured_at - margin).isoformat()
        hi = (m.measured_at + margin).isoformat()
        with self._lock, self._tx():
            for r in self._db.execute(
                    "SELECT measured_at, weight_kg FROM measurements "
                    "WHERE measured_at BETWEEN ? AND ? AND profile_id IS ?",
                    (lo, hi, m.profile_id)):
                if (abs(datetime.fromisoformat(r["measured_at"]).timestamp() - t) <= window_sec
                        and abs(r["weight_kg"] - m.weight_kg) <= tolerance_kg):
                    return None
            return self._insert(m, exporters)

    # --- 送信待ち ---------------------------------------------------------------

    def due_deliveries(self, exporter: str, limit: int = 20) -> list[Measurement]:
        """古い順の未送信のうち、送ってよいもの。古いものが送り直し待ちなら、後ろも待たせる。"""
        now = _now().isoformat()
        with self._lock:
            rows = self._db.execute(
                "SELECT m.*, d.next_attempt_at FROM deliveries d "
                "JOIN measurements m ON m.id = d.measurement_id "
                "WHERE d.exporter = ? AND d.status = 'pending' "
                "ORDER BY m.measured_at, m.id LIMIT ?", (exporter, limit)).fetchall()
        due = []
        for r in rows:
            if r["next_attempt_at"] > now:
                break
            due.append(_row_to_measurement(r))
        return due

    def mark_done(self, measurement_id: int, exporter: str) -> None:
        with self._lock, self._tx():
            self._db.execute(
                "UPDATE deliveries SET status='done', delivered_at=?, attempts=attempts+1, last_error=NULL "
                "WHERE measurement_id=? AND exporter=?", (_now().isoformat(), measurement_id, exporter))

    def mark_failed(self, measurement_id: int, exporter: str, error: str,
                    base_sec: float = 30, max_sec: float = 3600) -> float:
        """失敗を記録し、次に試すまでの秒数（30 秒から倍々、最大 1 時間）を返す。"""
        with self._lock, self._tx():
            row = self._db.execute(
                "SELECT attempts FROM deliveries WHERE measurement_id=? AND exporter=?",
                (measurement_id, exporter)).fetchone()
            attempts = (row["attempts"] if row else 0) + 1
            delay = min(max_sec, base_sec * 2 ** (attempts - 1))
            self._db.execute(
                "UPDATE deliveries SET attempts=?, last_error=?, next_attempt_at=? "
                "WHERE measurement_id=? AND exporter=?",
                (attempts, error[:500], (_now() + timedelta(seconds=delay)).isoformat(),
                 measurement_id, exporter))
        return delay

    def retry_now(self) -> None:
        """待ち時間を無視して、未送信を全部すぐ試す（スリープ復帰後やトレイの操作から）。"""
        with self._lock, self._tx():
            self._db.execute("UPDATE deliveries SET next_attempt_at=? WHERE status='pending'",
                             (_now().isoformat(),))

    # --- 状態 -----------------------------------------------------------------

    def summary(self) -> dict:
        with self._lock:
            last = self._db.execute(
                "SELECT * FROM measurements ORDER BY measured_at DESC LIMIT 1").fetchone()
            pending = self._db.execute(
                "SELECT exporter, COUNT(*) n, MAX(last_error) err FROM deliveries "
                "WHERE status='pending' GROUP BY exporter").fetchall()
        return {
            "last": _row_to_measurement(last) if last else None,
            "pending": {r["exporter"]: (r["n"], r["err"]) for r in pending},
        }


def _row_to_measurement(r: sqlite3.Row) -> Measurement:
    return Measurement(
        measured_at=datetime.fromisoformat(r["measured_at"]),
        weight_kg=r["weight_kg"],
        profile_id=r["profile_id"],
        frame_counter=r["frame_counter"],
        rssi=r["rssi"],
        raw_hex=r["raw_hex"] or "",
        id=r["id"],
    )
