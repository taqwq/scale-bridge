"""Windows にサインインしたとき、scale-bridge をコンソールなしで起動するようにする。

    uv run tools/autostart.py on      # スタートアップにショートカットを置き、今すぐ起動する
    uv run tools/autostart.py off     # ショートカットを消す（動いているものは止めない）
    uv run tools/autostart.py status

ショートカットの場所: shell:startup（%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Startup）
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHONW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
LINK = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup/scale-bridge.lnk"


def make_link() -> None:
    ps = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LINK);"
        "$s.TargetPath = $env:TARGET; $s.Arguments = '-m scale_bridge';"
        "$s.WorkingDirectory = $env:WORKDIR; $s.Description = 'scale-bridge';"
        "$s.Save()"
    )
    env = {**os.environ, "LINK": str(LINK), "TARGET": str(PYTHONW), "WORKDIR": str(ROOT)}
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, env=env)


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "on":
        if not PYTHONW.exists():
            print(f"{PYTHONW} がありません。先に uv sync を実行してください。")
            return 1
        make_link()
        subprocess.Popen([str(PYTHONW), "-m", "scale_bridge"], cwd=ROOT,
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
        print("自動起動を入れ、起動しました。タスクトレイに青い四角のアイコンが出ます。")
    elif cmd == "off":
        LINK.unlink(missing_ok=True)
        print("自動起動を外しました。動いているものは、トレイのアイコンの「終了」で止まります。")
    else:
        print("自動起動: " + ("入っている" if LINK.exists() else "入っていない"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
