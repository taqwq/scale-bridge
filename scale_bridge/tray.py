"""タスクトレイのアイコンとメニュー（別スレッドで動く）。

アイコン: 体重計を上から見た形。ふだんは青、要確認のとき（スキャンが止まっている、
送れていない記録がある、鍵が合わない）は橙。
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable

import pystray
from PIL import Image, ImageDraw

from .status import Status
from .store import Store

BLUE = "#00428c"
ORANGE = "#d9730d"


def _icon(color: str) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rectangle((4, 4, 59, 59), fill=color)
    d.rectangle((20, 14, 43, 24), fill="white")  # 表示窓
    return img


class Tray:
    def __init__(self, status: Status, store: Store, log_path: str, folder: str,
                 on_retry: Callable[[], None], on_quit: Callable[[], None]) -> None:
        self.status = status
        self.store = store
        self.log_path = log_path
        self.folder = folder
        self.on_retry = on_retry
        self.on_quit = on_quit
        self._images = {BLUE: _icon(BLUE), ORANGE: _icon(ORANGE)}
        self._color = BLUE
        self._summary: dict = self.store.summary()
        self._last_state: tuple | None = None
        self.icon = pystray.Icon("scale-bridge", self._images[BLUE], "scale-bridge", menu=pystray.Menu(
            pystray.MenuItem(lambda _: self._last_text(), None, enabled=False),
            pystray.MenuItem(lambda _: f"受信: {self.status.scanner}", None, enabled=False),
            pystray.MenuItem(lambda _: self._pending_text(), None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("今すぐ送り直す", lambda: self.on_retry()),
            pystray.MenuItem("ログを開く", lambda: os.startfile(self.log_path)),
            pystray.MenuItem("フォルダを開く", lambda: os.startfile(self.folder)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("終了", self._quit),
        ))

    def _last_text(self, summary: dict | None = None) -> str:
        last = (summary or self._summary)["last"]
        if not last:
            return "記録: まだなし"
        return f"最後: {last.weight_kg:.2f} kg（{last.measured_at:%m/%d %H:%M}）"

    def _pending_text(self, summary: dict | None = None) -> str:
        pending = (summary or self._summary)["pending"]
        if not pending:
            return "未送信: なし"
        return "未送信: " + "、".join(f"{name} {n} 件" for name, (n, _) in pending.items())

    def refresh(self) -> None:
        """スキャンのスレッドから定期的に呼ぶ。アイコンの色と、指したときの文字を変える。"""
        s = self.store.summary()
        self._summary = s
        failing = {k: v for k, v in s["pending"].items() if v[1]}  # 送り直し待ちのもの
        scanner_text = self.status.scanner
        trouble = (scanner_text != "受信中" or bool(failing)
                   or self.status.key_failures >= 3)
        color = ORANGE if trouble else BLUE
        last_text = self._last_text(s)
        pending_text = self._pending_text(s)
        tip = last_text
        if trouble:
            tip += "\n要確認: " + (pending_text if failing else
                                  "鍵が合わない" if self.status.key_failures >= 3 else
                                  scanner_text)
        tip = tip[:127]
        state = (color, tip, scanner_text, pending_text)
        if state == self._last_state:
            return
        self._last_state = state
        if color != self._color:
            self._color = color
            self.icon.icon = self._images[color]
        self.icon.title = tip
        self.icon.update_menu()

    def _quit(self) -> None:
        self.on_quit()
        self.icon.stop()

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self.icon.run, name="tray", daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        try:
            self.icon.stop()
        except Exception:
            pass
