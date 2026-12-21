# scale-bridge

Xiaomi Smart Scale S200（MJTZC02YM）に乗ると、体重を PC に記録して Gmail で自分宛てに送る、
Windows の常駐プログラム。Xiaomi Home アプリは使わない。Muse の Space はこのメールを読む。

動作を確かめたのは、S200 が 1 台（`xiaomi.scales.ms114`、製品 ID 0x4DCC）と Windows 11 の PC 1 台だけ。
Xiaomi の公式のものではない。体重計とのやりとりは公開情報と実機の観察によるもので、
体重計のファームウェアや Xiaomi 側の変更で動かなくなることがある。

## 動き

1. 体重計は、体重が確定すると暗号化した電波（BLE の MiBeacon）を 1 秒ほど出す。
   PC はそれをペアリングなしで受け取り、bindkey で復号する（復号は xiaomi-ble）。
2. 1 回の乗車で同じ電波が 6 回ほど届くので、1 件にまとめる。
   同じ番号の電波、または 90 秒以内の同じ人の ±0.2 kg は同じ乗車とみなす。
3. まず `data/scale.db`（SQLite）に記録し、送り先ごとの送信待ちに積む。
4. 送り先に古い順に送る。送れなければ 30 秒、1 分、2 分…（最大 1 時間）と間を空けて送り直す。
   PC を再起動しても、送れていない分は残っていて送られる。
5. 周りの BLE の電波が 5 分届かない、スリープから戻った、Bluetooth がオフ、のどれかでは、
   スキャンを止めて立て直す。

PC がスリープ中や電源オフのあいだに乗った分は、体重計の中に残る。PC がついている間に体重計が起きると
（次に乗ったときなど）、つないで、残っている記録を測った時刻つきで拾う（`scale_bridge/offline.py`）。

- つなぐのは、体重を受けた 5 秒後か、体重が来ないまま起きて 30 秒後。
- すでに持っている記録（前後 90 秒以内の同じ人の ±0.2 kg）は足さない。
- 体重計には「受け取った」と返さないので、PC が拾っても記録は体重計に残る。

## 気をつけること

- **Xiaomi Home アプリは開いてよい。** PC がついているときに乗った分は、その場で PC に入っている。
- **PC を切っている間に乗ったら、PC が拾う前にアプリで同期しない。** アプリが同期すると記録が体重計から消え、
  PC では拾えなくなるとみられる。
- **アプリで体重計の画面を開いたまま乗らない。** 体重計がほかとつながっていると、PC に電波が届かない可能性がある
  （PC からつないでいる最中に乗った分が残らなかったことからの推測。アプリでは試していない）。
- **降りてすぐ（20 秒ほどの間）に乗り直さない。** PC が体重計につないでいる最中だと、その回は残らないことがある。
- PC をつけただけでは、たまった分は届かない。体重計が起きるのを待つ。
- 体重計が何件までためておけるかは確かめていない。

届かなかった分を取り戻したいときだけ、`uv run tools/fetch_history.py` を使う（ふだんは起動しない）。
Xiaomi Home に残っている記録を、QR コードでログインして `data/xiaomi-history.csv` に書き出す。Gmail には送らない。

## ふだん

- タスクトレイに青い四角のアイコンが出ていれば動いている。指すと最後の体重が出る。
- 橙になったら要確認（受信が止まっている、送れていない記録がある、鍵が合わない）。
  右クリックのメニューに理由が出る。「今すぐ送り直す」で待ちを飛ばして送る。
- ログ: `logs/scale-bridge.log`（1 MB ごとに 5 世代まで）。1 時間ごとに受信の件数を 1 行残す。

```powershell
uv run tools/autostart.py status
```
```powershell
uv run tools/autostart.py off
```

`on` でサインイン時に自動起動（スタートアップのショートカット）し、その場でも起動する。
止めるときはトレイのアイコンを右クリックして「終了」。

## 送り先を足す

`config.toml` に `[[exporters]]` を足して、トレイの「終了」→ `uv run tools/autostart.py on` で起動し直す。
用意してあるのは `gmail`、`csv`、`webhook`（Google Apps Script の doPost など）。書き方は `config.example.toml`。
`backfill = true` を付けると、足す前の記録もさかのぼって送る。

新しい種類は `scale_bridge/exporters/` に 1 ファイル足す。`send(m)` が例外を出さずに返れば送れたとみなされ、
例外を出せば送り直しになる。

```python
from ..models import Measurement
from .base import Exporter, register

@register("discord")
class DiscordExporter(Exporter):
    async def send(self, m: Measurement) -> None:
        ...  # self.options に config.toml の項目が入っている
```

そのあと `scale_bridge/exporters/__init__.py` の import に足す。

## はじめて入れるとき

1. 体重計の MAC を調べる: `uv run tools/sniff.py` で記録しながら乗り、名前が `Xiaomi Scale S200` の行を見る。
2. bindkey を取る: `uv run tools/get_bindkey.py <MAC>`。QR コードが開くので、スマホの Xiaomi Home アプリで読み取る。
3. 接続用の鍵を取る: `uv run tools/read_offline.py --key-only`（もう一度 QR コードで読み取る）。体重計にたまった記録を拾うのに使う。
   取り直すときは `config.toml` の `token` の行を消してから。
4. Gmail: Google アカウントのアプリ パスワードを作り、`uv run tools/set_gmail.py`。
5. 疎通: `uv run tools/probe.py` を動かして乗り、`鍵OK=True 体重=…` が出るのを見る。
   （常駐が動いていても、probe は別に受信できる）
6. 常駐: `uv run tools/autostart.py on`。

手元の個体は製品 ID が 0x4DCC で、xiaomi-ble 1.26.0 の表になかった。`scale_bridge/xiaomi_compat.py` で足している。

## 秘密の値

`config.toml` に bindkey、接続用の鍵、Gmail のアプリ パスワードが入る。`config.toml`、`data/`、`logs/` は git に入れない。

## テスト

```powershell
uv run pytest -q
```

合成した暗号化パケットで、復号、重複排除、送信失敗からの送り直し、スキャンの立て直し、たまった記録の読み取りを確かめる。

## ライセンスと参考にしたもの

MIT License（`LICENSE`）。

- 復号とクラウドの呼び出し: [xiaomi-ble](https://github.com/Bluetooth-Devices/xiaomi-ble)（Apache-2.0）を部品として使う
- QR ログインの手順: [Xiaomi-cloud-tokens-extractor](https://github.com/PiotrMachowski/Xiaomi-cloud-tokens-extractor)（MIT License、Copyright (c) 2020 Piotr Machowski）
- S200 へのつなぎ方: [esp32-mirror-weight-tracker](https://github.com/kfirmaymon84/esp32-mirror-weight-tracker)
- 命令の形: [miot-ble-sdk](https://github.com/MYHealer/miot-ble-sdk) の資料
- 過去の体重の窓口: [xiaomi-s400](https://github.com/jonathanmullerr/xiaomi-s400)、[mi-scale-exporter-scripts](https://github.com/bgzolab/mi-scale-exporter-scripts)
