"""Gmail の送信設定を config.toml に書き、自分宛てに接続テストのメールを 1 通送る。

    uv run tools/set_gmail.py

聞くのは Gmail アドレスと「アプリ パスワード」（16 文字。Google アカウントの
通常のパスワードではない）。アプリ パスワードは config.toml にだけ保存する。
"""

from __future__ import annotations

import getpass
import re
import smtplib
import sys
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config.toml"


def set_section(text: str, name: str, body: str) -> str:
    block = f"[{name}]\n{body}\n"
    pattern = re.compile(rf"(?ms)^\[{re.escape(name)}\]\n.*?(?=^\[|\Z)")
    if pattern.search(text):
        return pattern.sub(block + "\n", text, count=1)
    return text.rstrip() + "\n\n" + block


def main() -> int:
    address = input("Gmail アドレス: ").strip()
    app_pw = getpass.getpass("アプリ パスワード 16 文字（表示されません）: ").replace(" ", "")
    if len(app_pw) != 16:
        print("アプリ パスワードは 16 文字です（空白は除いて数えます）。")
        return 1

    msg = EmailMessage()
    msg["From"] = msg["To"] = address
    msg["Subject"] = "[scale-bridge] 接続テスト"
    msg.set_content("scale-bridge から Gmail に送れることを確かめるメールです。")
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
            s.login(address, app_pw)
            s.send_message(msg)
    except smtplib.SMTPAuthenticationError:
        print("ログインできませんでした。アドレスとアプリ パスワードを確かめてください。")
        return 1

    text = CONFIG.read_text("utf-8") if CONFIG.exists() else (
        ROOT / "config.example.toml").read_text("utf-8")
    text = set_section(text, "gmail", f'address = "{address}"\napp_password = "{app_pw}"')
    CONFIG.write_text(text, "utf-8")
    print(f"送れました。{address} の受信トレイに「[scale-bridge] 接続テスト」が届きます。")
    print("config.toml に保存しました。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
