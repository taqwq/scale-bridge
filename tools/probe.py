"""S200 の疎通テスト。

鍵なし:  体重計が電波を出しているか、MAC アドレスは何かを確かめる。
鍵あり:  config.toml の bindkey で体重が復号できるかを確かめる。

    uv run tools/probe.py              # 3 分スキャン（体重計に乗る）
    uv run tools/probe.py --seconds 60 --active

受け取った生のパケットは logs/probe-*.jsonl に残す（あとでテストの材料にする）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import tomllib
from datetime import datetime
from pathlib import Path

from bleak import BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from home_assistant_bluetooth import BluetoothServiceInfo
from scale_bridge.xiaomi_compat import S200_PRODUCT_IDS  # 先に読み込む
from xiaomi_ble import XiaomiBluetoothDeviceData
from xiaomi_ble.devices import DEVICE_TYPES

ROOT = Path(__file__).resolve().parent.parent
MIBEACON_UUID = "0000fe95-0000-1000-8000-00805f9b34fb"


def load_config() -> dict:
    path = ROOT / "config.toml"
    if not path.exists():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def _k(device_key) -> str:
    key = device_key.key
    return getattr(key, "value", key)


def header(data: bytes) -> dict:
    """MiBeacon の先頭（暗号化されていない部分）を読む。"""
    frctrl = int.from_bytes(data[0:2], "little")
    info = {
        "product_id": int.from_bytes(data[2:4], "little"),
        "version": frctrl >> 12,
        "encrypted": bool(frctrl & 0x0008),
        "has_mac": bool(frctrl & 0x0010),
        "has_object": bool(frctrl & 0x0040),
        "counter": data[4] if len(data) > 4 else None,
    }
    if info["has_mac"] and len(data) >= 11:
        info["mac_in_payload"] = ":".join(f"{b:02X}" for b in reversed(data[5:11]))
    return info


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=180)
    ap.add_argument("--active", action="store_true", help="アクティブスキャンにする")
    ap.add_argument("--all", action="store_true", help="S200 以外の Xiaomi 機器も表示")
    args = ap.parse_args()

    cfg = load_config().get("scale", {})
    mac = (cfg.get("mac") or "").upper()
    key_hex = cfg.get("bindkey") or ""
    parser = XiaomiBluetoothDeviceData(bytes.fromhex(key_hex)) if key_hex else None

    (ROOT / "logs").mkdir(exist_ok=True)
    raw_path = ROOT / "logs" / f"probe-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
    raw = raw_path.open("a", encoding="utf-8")

    mode = "active" if args.active else "passive"
    print(f"スキャン開始（{mode}, {args.seconds} 秒）。体重計に乗ってください。")
    print(f"鍵: {'あり（' + mac + '）' if parser else 'なし（MAC を探すだけ）'}")
    print(f"生データ: {raw_path.relative_to(ROOT)}\n")

    seen: dict[str, int] = {}
    last_weight: float | None = None

    def on_adv(device: BLEDevice, adv: AdvertisementData) -> None:
        nonlocal last_weight
        data = adv.service_data.get(MIBEACON_UUID)
        if not data or len(data) < 5:
            return
        h = header(data)
        is_s200 = h["product_id"] in S200_PRODUCT_IDS
        if not is_s200 and not args.all:
            return

        raw.write(json.dumps({
            "t": time.time(), "address": device.address, "rssi": adv.rssi,
            "name": adv.local_name, "data": data.hex(),
        }) + "\n")
        raw.flush()

        addr = device.address.upper()
        seen[addr] = seen.get(addr, 0) + 1
        model = DEVICE_TYPES.get(h["product_id"])
        label = model.model if model else f"0x{h['product_id']:04X}"
        line = (f"{datetime.now():%H:%M:%S} {addr} rssi={adv.rssi:>4} {label} "
                f"v{h['version']} {'暗号' if h['encrypted'] else '平文'} "
                f"{'物あり' if h['has_object'] else '待機'} #{h['counter']}")

        if parser and addr == mac:
            info = BluetoothServiceInfo.from_advertisement(device, adv, "probe")
            update = parser.update(info)
            vals = {_k(k): v.native_value for k, v in update.entity_values.items()}
            bins = {_k(k): v.native_value for k, v in update.binary_entity_values.items()}
            if h["has_object"]:
                line += f"  鍵OK={parser.bindkey_verified}"
            if "mass" in vals:
                line += f"  体重={vals['mass']} kg 安定={bins.get('stabilized')} 人={vals.get('profile_id')}"
                last_weight = vals["mass"]
        print(line, flush=True)

    scanner = BleakScanner(on_adv, scanning_mode=mode)
    await scanner.start()
    try:
        await asyncio.sleep(args.seconds)
    finally:
        await scanner.stop()
        raw.close()

    print("\n--- 結果 ---")
    if not seen:
        print("S200 の電波は見えませんでした。--active を付けて、乗ってから表示が消えるまで待ってもう一度。")
        return 1
    for addr, n in seen.items():
        print(f"{addr}: {n} 回受信")
    if parser:
        print(f"最後に復号できた体重: {last_weight} kg" if last_weight else
              "体重は復号できませんでした（鍵か MAC が違う可能性）。")
    else:
        print("次は tools/get_bindkey.py でこの MAC の bindkey を取ります。")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
