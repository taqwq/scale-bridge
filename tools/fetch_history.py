"""Xiaomi Home に残っている過去の体重を取り出し、CSV にする。

    uv run tools/fetch_history.py

QR コードの画像が開くので、スマホの Xiaomi Home アプリで読み取ってログインを許可する。
できるもの（どちらも git に入らない）:
    data/xiaomi-history-raw.json   Xiaomi から返ってきたそのまま
    data/xiaomi-history.csv        日時, 体重, 利用者

取り出すだけで、記録（scale.db）にもメールにも触らない。
窓口の使い方は jonathanmullerr/xiaomi-s400 と bgzolab/mi-scale-exporter-scripts に倣った。
"""

from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import json
import sys
import time
from datetime import datetime

import aiohttp
from xiaomi_ble.cloud import SERVERS, XiaomiCloudConnector

from get_bindkey import qr_login
from scale_bridge.config import ROOT, load

PAGE = 20


def _signature(path: str, form: dict[str, str], signed: str) -> str:
    # xiaomi-ble の署名は URL を "com" で切るので、"/common/" を含む窓口では壊れる
    parts = ["POST", path, *(f"{k}={v}" for k, v in form.items()), signed]
    return base64.b64encode(hashlib.sha1("&".join(parts).encode()).digest()).decode()


def encrypted_form(conn: XiaomiCloudConnector, path: str, data: dict) -> tuple[dict[str, str], str]:
    nonce = conn.generate_nonce(round(time.time() * 1000))
    signed = conn.signed_nonce(nonce)
    form = {"data": json.dumps(data, separators=(",", ":"))}
    form["rc4_hash__"] = _signature(path, form, signed)
    form = {k: conn.encrypt_rc4(signed, v) for k, v in form.items()}
    form["signature"] = _signature(path, form, signed)
    form["_nonce"] = nonce
    return form, signed


async def call(conn: XiaomiCloudConnector, server: str, path: str, data: dict, model: str) -> list:
    form, signed = encrypted_form(conn, path, data)
    cookies = {"userId": conn.userId, "serviceToken": conn._serviceToken,
               "yetAnotherServiceToken": conn._serviceToken, "locale": "en_GB"}
    headers = {"User-Agent": conn._agent, "MIOT-REQUEST-MODEL": model, "Accept-Encoding": "identity"}
    async with conn._session.post(conn.get_api_url(server) + path, data=form,
                                  headers=headers, cookies=cookies) as r:
        text = await r.text()
        if r.status != 200:
            raise RuntimeError(f"HTTP {r.status}: {text[:200]}")
    body = json.loads(conn.decrypt_rc4(signed, text))
    if body.get("code") != 0:
        raise RuntimeError(f"Xiaomi からの返事: code={body.get('code')} {body.get('message')}")
    result = body.get("result")
    if result is not None and not isinstance(result, list):
        raise RuntimeError(f"思っていた形と違う返事です: {str(result)[:200]}")
    return result or []


async def find_device(conn: XiaomiCloudConnector, mac: str) -> tuple[str, dict] | None:
    for server in SERVERS:
        homes: dict = {}
        if (h := await conn.get_homes(server)) and h.get("result"):
            homes |= {x["id"]: conn.userId for x in h["result"].get("homelist") or []}
        if (c := await conn.get_dev_cnt(server)) and c.get("result"):
            shared = (c["result"].get("share") or {}).get("share_family") or []
            homes |= {x["home_id"]: x["home_owner"] for x in shared}
        for home_id, owner in homes.items():
            devs = await conn.get_devices(server, home_id, owner)
            for d in ((devs or {}).get("result") or {}).get("device_info") or []:
                if d.get("mac") == mac:
                    return server, d
    return None


async def fetch_all(conn: XiaomiCloudConnector, server: str, model: str) -> list[dict]:
    rows, seen, before = [], set(), int(time.time() * 1000)
    while True:
        if server == "cn":
            path = "/eco/scale/getData"
            data = {"param": {"endTime": 1, "beginTime": before}, "model": model,
                    "uid": conn.userId, "did": 0}
        else:
            path = "/eco/common/scale/getUserDataByPage"
            data = {"endTime": 1, "beginTime": before, "model": model,
                    "uid": conn.userId, "did": 0, "accountId": 0}
        page = await call(conn, server, path, data, model)
        for row in page:
            key = json.dumps(row, sort_keys=True)
            if key not in seen:
                seen.add(key)
                rows.append(row)
        times = [int(r["createTime"]) for r in page if r.get("createTime")]
        if len(page) < PAGE or not times or min(times) >= before:
            return rows
        before = min(times)
        print(f"  {len(rows)} 件…", flush=True)


def parse(row: dict) -> dict | None:
    data = row.get("data")
    data = json.loads(data) if isinstance(data, str) and data else data
    if not isinstance(data, dict) or not row.get("createTime"):
        return None
    try:
        weight = float(data["weight"])
    except (KeyError, TypeError, ValueError):
        return None
    ms = int(row["createTime"])
    t = datetime.fromtimestamp(ms / 1000 if ms > 10**11 else ms).astimezone()
    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    return {"measured_at": t.isoformat(timespec="seconds"), "weight_kg": f"{weight:.2f}",
            "user": user.get("name") or data.get("userType") or ""}


async def main() -> int:
    cfg = load()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
        try:
            conn = await qr_login(session)
            print("ログインできました。体重計を探しています…", flush=True)
            found = await find_device(conn, cfg.scale.mac)
            if not found:
                print("アカウントの中に体重計が見つかりませんでした。")
                return 1
            server, dev = found
            print(f"見つかりました: {dev.get('name')}（{dev.get('model')}、地域 {server}）", flush=True)
            rows = await fetch_all(conn, server, dev["model"])
        except (RuntimeError, aiohttp.ClientError) as e:
            print(f"取れませんでした: {e}")
            return 1

    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    (cfg.data_dir / "xiaomi-history-raw.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=1), "utf-8")
    items = sorted((p for p in map(parse, rows) if p), key=lambda p: p["measured_at"])
    if not items:
        print(f"体重の記録はありませんでした（返ってきた行: {len(rows)}）。")
        return 1
    out = cfg.data_dir / "xiaomi-history.csv"
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["measured_at", "weight_kg", "user"])
        w.writeheader()
        w.writerows(items)
    print(f"取れました: {len(items)} 件（{items[0]['measured_at'][:10]} 〜 {items[-1]['measured_at'][:10]}）")
    print(f"保存先: {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
