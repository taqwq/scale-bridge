"""常駐の本体。スキャン → 復号 → 記録 → 送信 を 1 つのプロセスで回す。

    uv run python -m scale_bridge             # トレイに常駐（コンソールあり）
    .venv\\Scripts\\pythonw.exe -m scale_bridge # コンソールなし（自動起動はこちら）
    uv run python -m scale_bridge --no-tray   # トレイなし（ログを画面にも出す）
"""

from __future__ import annotations

import argparse
import asyncio
import faulthandler
import logging
import msvcrt
import sys
from logging.handlers import RotatingFileHandler
from typing import TextIO

from . import config as config_mod
from .config import ROOT, Config
from .decoder import ScaleDecoder
from .dispatcher import Dispatcher
from .exporters import build
from .offline import OfflineSync, fetch
from .status import Status
from .store import Store

log = logging.getLogger("scale_bridge")


def setup_logging(cfg: Config, console: bool) -> TextIO:
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.log_dir / "scale-bridge.log"
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(cfg.log_level)
    fh = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if console and sys.stderr:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    # 他のライブラリの細かいログは抑える
    for noisy in ("bleak", "xiaomi_ble", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # 復号に失敗した電波の警告は decoder 側で出すので、xiaomi_ble の分は抑える
    logging.getLogger("xiaomi_ble.parser").setLevel(logging.ERROR)
    # Python ごと落ちたときの手がかりを残す（呼び出し側で終了まで保持して閉じる）
    crash = (cfg.log_dir / "crash.log").open("a", encoding="utf-8")
    faulthandler.enable(crash)
    return crash


def single_instance(cfg: Config):
    """2 つ目が起動したら終わる（重複して記録・送信しないため）。"""
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    f = (cfg.data_dir / "scale-bridge.lock").open("a+")
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        f.close()
        return None
    return f


async def run(cfg: Config, use_tray: bool) -> None:
    from .scanner import ScanSupervisor

    status = Status()
    store = Store(cfg.data_dir / "scale.db")
    exporters = []
    for ec in cfg.exporters:
        if ec.enabled:
            exporters.append(build(ec, cfg))
    store.register_exporters({ec.name: ec.backfill for ec in cfg.exporters if ec.enabled})
    names = [e.name for e in exporters]
    log.info("起動。体重計 %s、送り先 %s", cfg.scale.mac, names or "なし")

    dispatcher = Dispatcher(store, exporters)
    decoder = ScaleDecoder(cfg.scale.mac, cfg.scale.bindkey)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def on_records(records):
        """体重計にたまっていた記録のうち、まだ持っていないものを足す。"""
        added = [s for m in records
                 if (s := store.add_stored(m, names, cfg.dedup.window_sec, cfg.dedup.tolerance_kg))]
        log.info("体重計にたまった記録: %d 件、うち新しいもの %d 件", len(records), len(added))
        for s in added:
            log.info("記録 %s: %.2f kg（人 %s、%s に計測）", s.id, s.weight_kg, s.profile_id,
                     f"{s.measured_at:%m/%d %H:%M}")
        if added:
            dispatcher.wake()

    offline = None
    if cfg.scale.token:
        token = cfg.scale.token
        offline = OfflineSync(lambda: fetch(cfg.scale.mac, token), on_records)

    def on_adv(address, rssi, name, service_data, received_at):
        addr = address.upper()
        if addr != cfg.scale.mac:
            return
        status.last_scale_adv = received_at
        m = decoder.decode(addr, rssi, name, service_data, received_at)
        status.key_failures = decoder.key_failures
        if offline:
            offline.saw_scale(weight=m is not None)
        if m is None:
            return
        saved = store.add_measurement(m, names, cfg.dedup.window_sec, cfg.dedup.tolerance_kg)
        if saved:
            log.info("記録 %s: %.2f kg（人 %s）", saved.id, saved.weight_kg, saved.profile_id)
            dispatcher.wake()

    def on_resume():
        store.retry_now()
        dispatcher.wake()

    def retry():
        store.retry_now()
        loop.call_soon_threadsafe(dispatcher.wake)

    tray = None
    if use_tray:
        from .tray import Tray
        tray = Tray(status, store, str(cfg.log_dir / "scale-bridge.log"), str(ROOT),
                    on_retry=retry, on_quit=lambda: loop.call_soon_threadsafe(stop.set))
        tray.start()

    scanner = ScanSupervisor(cfg.scan.mode, cfg.scan.silence_restart_sec, on_adv, status, on_resume)

    async def refresh_tray():
        while not stop.is_set():
            if tray:
                try:
                    tray.refresh()
                except Exception:
                    log.exception("トレイの更新で例外")
            try:
                await asyncio.wait_for(stop.wait(), 5)
            except asyncio.TimeoutError:
                pass

    async def keep_alive(name, factory):
        """部品が例外で抜けても、間を空けて動かし直す。"""
        while not stop.is_set():
            try:
                await factory()
            except Exception:
                log.exception("%s が例外で止まりました。10 秒後に動かし直します", name)
                try:
                    await asyncio.wait_for(stop.wait(), 10)
                except asyncio.TimeoutError:
                    pass

    try:
        await asyncio.gather(
            keep_alive("スキャン", lambda: scanner.run(stop)),
            keep_alive("送信", lambda: dispatcher.run(stop)),
            refresh_tray(),
            *([keep_alive("たまった記録の受け取り", lambda: offline.run(stop))] if offline else []),
        )
    finally:
        if tray:
            tray.stop()
        store.close()
        log.info("終了")


def main() -> int:
    ap = argparse.ArgumentParser(prog="scale_bridge")
    ap.add_argument("--no-tray", action="store_true")
    args = ap.parse_args()

    cfg = config_mod.load()
    crash = setup_logging(cfg, console=args.no_tray)
    lock = single_instance(cfg)
    if lock is None:
        log.info("すでに動いているので終わります")
        faulthandler.disable()
        crash.close()
        return 0
    try:
        asyncio.run(run(cfg, use_tray=not args.no_tray))
    except KeyboardInterrupt:
        pass
    except Exception:
        log.exception("起動できませんでした")
        return 1
    finally:
        lock.close()
        faulthandler.disable()
        crash.close()
    return 0
