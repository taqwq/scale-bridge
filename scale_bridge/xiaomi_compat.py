"""xiaomi-ble がまだ知らない S200 の製品 ID を足す。

xiaomi-ble 1.26.0 の S200 は 0x45C9 / 0x4C04 / 0x4DCB だけ。
手元の個体（2026-12 に実機で確認）は 0x4DCC を名乗るので、同じ S200 として登録する。
上流が対応したら、この足し算は何もしなくなる。
"""

from xiaomi_ble.devices import DEVICE_TYPES, DeviceEntry

S200_MODEL = "MJTZC02YM"
EXTRA_S200_IDS = (0x4DCC,)

for _pid in EXTRA_S200_IDS:
    DEVICE_TYPES.setdefault(_pid, DeviceEntry(name="Smart Scale S200", model=S200_MODEL))

S200_PRODUCT_IDS = frozenset(pid for pid, d in DEVICE_TYPES.items() if d.model == S200_MODEL)
