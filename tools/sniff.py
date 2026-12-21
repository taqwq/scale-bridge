"""周りの BLE の電波をすべて記録する（体重計が見えないときの切り分け用）。

    uv run tools/sniff.py --seconds 300
    uv run tools/sniff.py --report logs/sniff-XXXX.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from bleak import BleakScanner

ROOT = Path(__file__).resolve().parent.parent


async def sniff(seconds: int, mode: str) -> Path:
    (ROOT / "logs").mkdir(exist_ok=True)
    path = ROOT / "logs" / f"sniff-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
    with path.open("w", encoding="utf-8") as f:
        def cb(d, a):
            f.write(json.dumps({
                "t": time.time(), "address": d.address, "rssi": a.rssi,
                "name": a.local_name,
                "sd": {k: v.hex() for k, v in a.service_data.items()},
                "md": {str(k): v.hex() for k, v in a.manufacturer_data.items()},
                "uuids": a.service_uuids,
            }) + "\n")
            f.flush()
        s = BleakScanner(cb, scanning_mode=mode)
        await s.start()
        print(f"記録中 {seconds} 秒 ({mode}) → {path.name}", flush=True)
        await asyncio.sleep(seconds)
        await s.stop()
    return path


def report(path: Path) -> None:
    by = defaultdict(lambda: {"n": 0, "rssi": -999, "names": set(), "sd": set(), "md": set(), "first": None, "last": None})
    for line in path.open(encoding="utf-8"):
        r = json.loads(line)
        e = by[r["address"]]
        e["n"] += 1
        e["rssi"] = max(e["rssi"], r["rssi"])
        e["first"] = e["first"] or r["t"]
        e["last"] = r["t"]
        if r["name"]:
            e["names"].add(r["name"])
        e["sd"].update(r["sd"].keys())
        e["md"].update(r["md"].keys())
    for addr, e in sorted(by.items(), key=lambda kv: -kv[1]["rssi"]):
        f = datetime.fromtimestamp(e["first"]).strftime("%H:%M:%S")
        l = datetime.fromtimestamp(e["last"]).strftime("%H:%M:%S")
        sd = ",".join(u[4:8] for u in e["sd"])
        print(f"{addr} n={e['n']:>4} best_rssi={e['rssi']:>4} {f}-{l} "
              f"name={'/'.join(e['names']) or '-'} sd={sd or '-'} md={','.join(e['md']) or '-'}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=300)
    ap.add_argument("--active", action="store_true")
    ap.add_argument("--report")
    a = ap.parse_args()
    if a.report:
        report(Path(a.report))
    else:
        report(asyncio.run(sniff(a.seconds, "active" if a.active else "passive")))
