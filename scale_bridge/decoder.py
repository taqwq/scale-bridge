"""体重計の電波 1 件から、確定した体重を取り出す（復号は xiaomi-ble に任せる）。"""

from __future__ import annotations

import logging
from datetime import datetime

from home_assistant_bluetooth import BluetoothServiceInfo

from . import xiaomi_compat  # noqa: F401  0x4DCC を S200 として登録する
from .models import Measurement

from xiaomi_ble import XiaomiBluetoothDeviceData  # noqa: E402

log = logging.getLogger(__name__)

MIBEACON_UUID = "0000fe95-0000-1000-8000-00805f9b34fb"


def _key(device_key) -> str:
    k = device_key.key
    return getattr(k, "value", k)


class ScaleDecoder:
    def __init__(self, mac: str, bindkey_hex: str) -> None:
        self.mac = mac.upper()
        self._bindkey = bytes.fromhex(bindkey_hex)
        self.key_failures = 0  # 鍵が合わない（復号できない）回数。トレイに出す

    def decode(self, address: str, rssi: int | None, name: str | None,
               service_data: dict[str, bytes], received_at: datetime) -> Measurement | None:
        if address.upper() != self.mac:
            return None
        data = service_data.get(MIBEACON_UUID)
        if not data or len(data) < 5:
            return None
        frctrl = int.from_bytes(data[0:2], "little")
        has_object = bool(frctrl & 0x0040)
        if not has_object:
            return None  # 待機中の電波

        # 前の電波の値を持ち越さないよう、物の入った電波ごとに新しく読む
        parser = XiaomiBluetoothDeviceData(self._bindkey)
        info = BluetoothServiceInfo(name or address, address, rssi or 0, {},
                                    {MIBEACON_UUID: data}, [MIBEACON_UUID], "scale-bridge")
        update = parser.update(info)
        if not parser.bindkey_verified:
            self.key_failures += 1
            log.warning("復号できませんでした（鍵が違う可能性）: %s", data.hex())
            return None
        self.key_failures = 0

        values = {_key(k): v.native_value for k, v in update.entity_values.items()}
        flags = {_key(k): v.native_value for k, v in update.binary_entity_values.items()}
        weight = values.get("mass")
        if weight is None or not flags.get("stabilized"):
            log.debug("体重以外の物、または未確定: %s %s", values, flags)
            return None

        profile = values.get("profile_id")
        return Measurement(
            measured_at=received_at,
            weight_kg=round(float(weight), 2),
            profile_id=int(profile) if profile is not None else None,
            frame_counter=data[4],
            rssi=rssi,
            raw_hex=data.hex(),
        )
