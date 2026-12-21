"""体重計の中にたまっている記録を、手で読んで表示する。

    uv run tools/read_offline.py --key-only  # 接続用の鍵を取って config.toml に書く（QR コードでログイン）
    uv run tools/read_offline.py             # 体重計を待ち、つないで読む

読むだけで、記録（scale.db）にもメールにも体重計の中身にも触らない。
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys

import aiohttp
from bleak import BleakClient, BleakScanner

from fetch_history import find_device
from get_bindkey import CONFIG, qr_login
from scale_bridge.config import load
from scale_bridge.offline import parse_records, read_offline


async def get_token(mac: str) -> bytes | None:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
        found = await find_device(await qr_login(session), mac)
    token = str(found[1].get("token", "")) if found else ""
    if not re.fullmatch(r"[0-9a-fA-F]{24}", token):
        print(f"接続用の鍵が取れませんでした（体重計: {'あり' if found else 'なし'}、鍵の長さ: {len(token)}）。")
        return None
    text = CONFIG.read_text("utf-8")
    text = re.sub(r"(?m)^(bindkey\s*=.*)$", rf'\1\ntoken = "{token}"', text, count=1)
    CONFIG.write_text(text, "utf-8")
    print("接続用の鍵を config.toml に書きました。", flush=True)
    return bytes.fromhex(token)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--key-only", action="store_true")
    ap.add_argument("--minutes", type=float, default=10)
    args = ap.parse_args()
    cfg = load()
    saved = cfg.sections["scale"].get("token")
    token = bytes.fromhex(saved) if saved else await get_token(cfg.scale.mac)
    if token is None:
        return 1
    if args.key_only:
        return 0

    print("体重計の電波を待っています。体重計に乗ってください。", flush=True)
    dev = await BleakScanner.find_device_by_address(cfg.scale.mac, timeout=args.minutes * 60)
    if dev is None:
        print("時間内に見つかりませんでした。")
        return 1
    async with BleakClient(dev, timeout=20) as client:
        records = parse_records(await read_offline(client, token, print))
    for m in records:
        print(f"{m.measured_at:%Y-%m-%d %H:%M:%S} {m.weight_kg:.2f} kg（人 {m.profile_id}）")
    print(f"{len(records)} 件")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
