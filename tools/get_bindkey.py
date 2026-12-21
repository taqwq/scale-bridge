"""Xiaomi クラウドから S200 の bindkey（beaconkey）を取り、config.toml に書く。

    uv run tools/get_bindkey.py AA:BB:CC:DD:EE:FF             # QR コードでログイン（既定）
    uv run tools/get_bindkey.py AA:BB:CC:DD:EE:FF --password  # ID とパスワードでログイン

QR コードは画像が開くので、スマホの Xiaomi Home アプリ（ログイン済み）で読み取って
ログインを許可する。Google ボタンでログインしていて Xiaomi のパスワードがない
アカウントでも、この方法なら通る。

QR ログインの手順は Xiaomi-cloud-tokens-extractor（MIT, Piotr Machowski）に倣った。
ログイン後の機器探しと鍵の取得は xiaomi-ble の処理をそのまま使う。
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import re
import sys
import time
from pathlib import Path

import aiohttp
from xiaomi_ble.cloud import (
    SERVERS,
    XiaomiCloudConnector,
    XiaomiCloudInvalidPasswordException,
    XiaomiCloudInvalidUsernameException,
    XiaomiCloudTwoFactorAuthenticationException,
    format_mac_upper,
)

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config.toml"
QR_LOGIN_URL = "https://account.xiaomi.com/longPolling/loginUrl"


def write_scale(mac: str, bindkey: str) -> None:
    """config.toml の [scale] を書き換える（なければ見本から作る）。"""
    text = CONFIG.read_text("utf-8") if CONFIG.exists() else (
        ROOT / "config.example.toml").read_text("utf-8")
    text = re.sub(r'(?m)^mac\s*=.*$', f'mac = "{mac}"', text, count=1)
    text = re.sub(r'(?m)^bindkey\s*=.*$', f'bindkey = "{bindkey}"', text, count=1)
    CONFIG.write_text(text, "utf-8")


async def qr_login(session: aiohttp.ClientSession) -> XiaomiCloudConnector:
    """QR コードでログインし、API を呼べる状態の connector を返す。"""
    params = {
        "_qrsize": "480",
        "qs": "%3Fsid%3Dxiaomiio%26_json%3Dtrue",
        "callback": "https://sts.api.io.mi.com/sts",
        "_hasLogo": "false",
        "sid": "xiaomiio",
        "serviceParam": "",
        "_locale": "en_GB",
        "_dc": str(int(time.time() * 1000)),
    }
    async with session.get(QR_LOGIN_URL, params=params) as r:
        info = XiaomiCloudConnector.to_json(await r.text())
    if "qr" not in info:
        raise RuntimeError(f"QR コードを受け取れませんでした: {info}")

    async with session.get(info["qr"]) as r:
        png = await r.read()
    (ROOT / "logs").mkdir(exist_ok=True)
    qr_path = ROOT / "logs" / "xiaomi-login-qr.png"
    qr_path.write_bytes(png)
    os.startfile(qr_path)  # 既定の画像ビューアで開く
    print("QR コードの画像を開きました。スマホの Xiaomi Home アプリで読み取り、ログインを許可してください。")
    print(f"（画像が開かないとき: {qr_path}）")
    print(f"（スマホで直接開く URL: {info['loginUrl']}）\n読み取りを待っています（最長 5 分）…", flush=True)

    # Xiaomi はログインが済むまで 1 本の接続を返さずに待つ。途中で切ると、
    # その瞬間に来た返事を取りこぼすので、期限までつなぎっぱなしにする。
    deadline = time.time() + float(info.get("timeout", 300))
    data = None
    while (left := deadline - time.time()) > 0:
        try:
            async with session.get(info["lp"], timeout=aiohttp.ClientTimeout(total=left)) as r:
                text = await r.text()
            body = XiaomiCloudConnector.to_json(text) if r.status == 200 else {}
            if "ssecurity" in body and "location" in body:
                data = body
                break
            print(f"（ログインの返事がまだ使えません: HTTP {r.status} code={body.get('code')}"
                  f" {body.get('desc', '')}。待ち直します）", flush=True)
        except asyncio.TimeoutError:
            break
        except (aiohttp.ClientError, ValueError) as e:
            print(f"（接続が切れました: {type(e).__name__}。つなぎ直します）", flush=True)
        await asyncio.sleep(1)
    qr_path.unlink(missing_ok=True)
    if data is None:
        raise RuntimeError("時間内に読み取られませんでした。もう一度実行してください。")

    conn = XiaomiCloudConnector("", "", session)
    conn._cookies = {"sdkVersion": "accountsdk-18.8.15", "deviceId": conn._device_id}
    conn.userId = str(data["userId"])
    conn._ssecurity = data["ssecurity"]
    conn._cUserId = data["cUserId"]
    conn._passToken = data["passToken"]
    async with session.get(data["location"],
                           headers={"content-type": "application/x-www-form-urlencoded"}) as r:
        token = r.cookies.get("serviceToken")
        if r.status != 200 or token is None:
            raise RuntimeError("ログイン後のトークンを受け取れませんでした。")
        conn._serviceToken = token.value
    return conn


async def password_login(session: aiohttp.ClientSession) -> XiaomiCloudConnector:
    user = input("Xiaomi アカウント（メール / 電話 / ID）: ").strip()
    password = getpass.getpass("パスワード（表示されません）: ")
    conn = XiaomiCloudConnector(user, password, session)
    await conn.login()
    return conn


async def find_key(conn: XiaomiCloudConnector, mac: str) -> tuple[str, str, str] | None:
    """アカウント内の機器から MAC が一致する BLE 機器の beaconkey を探す。"""
    want = format_mac_upper(mac)
    seen: list[str] = []
    for server in SERVERS:
        homes: dict[str, str] = {}
        if (h := await conn.get_homes(server)) and h.get("result"):
            for home in h["result"].get("homelist") or []:
                homes[home["id"]] = conn.userId
        if (c := await conn.get_dev_cnt(server)) and c.get("result"):
            for home in (c["result"].get("share") or {}).get("share_family") or []:
                homes[home["home_id"]] = home["home_owner"]
        for home_id, owner in homes.items():
            devs = await conn.get_devices(server, home_id, owner)
            for d in ((devs or {}).get("result") or {}).get("device_info") or []:
                seen.append(f"  [{server}] {d.get('name')} {d.get('mac')} {d.get('model')}")
                if d.get("mac") != want or "blt" not in str(d.get("did")):
                    continue
                key = await conn.get_beaconkey(server, d["did"])
                beacon = ((key or {}).get("result") or {}).get("beaconkey")
                if beacon:
                    return d["name"], d["mac"], beacon
    if seen:
        print("アカウント内に見つかった機器:\n" + "\n".join(seen))
    return None


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mac")
    ap.add_argument("--password", action="store_true", help="ID とパスワードでログイン")
    args = ap.parse_args()

    async with aiohttp.ClientSession() as session:
        try:
            conn = await (password_login(session) if args.password else qr_login(session))
        except XiaomiCloudInvalidUsernameException:
            print("アカウント ID が通りませんでした。")
            return 1
        except XiaomiCloudInvalidPasswordException:
            print("パスワードが通りませんでした。--password を外して QR コードで試してください。")
            return 1
        except XiaomiCloudTwoFactorAuthenticationException as e:
            print("2 段階認証が要ります。次の URL を開いて認証し、もう一度実行してください。\n" + e.url)
            return 1
        except RuntimeError as e:
            print(e)
            return 1
        print("ログインできました。機器を探しています…", flush=True)
        found = await find_key(conn, args.mac)

    if found is None:
        print(f"{args.mac.upper()} の鍵は見つかりませんでした。上の一覧に体重計があるか、"
              "MAC が合っているかを確かめてください。")
        return 1
    name, mac, key = found
    write_scale(mac, key)
    print(f"取れました: {name} {mac}")
    print("config.toml に書きました。次は uv run tools/probe.py で体重計に乗ります。")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
