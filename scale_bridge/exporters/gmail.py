"""Gmail で体重をメールする（既定は自分宛て）。Muse の Space はこのメールを読む。

[[exporters]]
type = "gmail"
name = "muse"
# to = "someone@example.com"     # 省略すると [gmail] の address（自分宛て）
# subject_prefix = "[体重]"
"""

from __future__ import annotations

import asyncio
import smtplib
from email.message import EmailMessage
from email.utils import make_msgid

from ..models import Measurement
from .base import Exporter, register


def format_mail(m: Measurement, prefix: str) -> tuple[str, str]:
    t = m.measured_at
    subject = f"{prefix} {t:%Y-%m-%d %H:%M} {m.weight_kg:.2f} kg"
    body = "\n".join([
        f"日時: {t:%Y-%m-%d %H:%M}",
        f"体重: {m.weight_kg:.2f} kg",
        f"人: {m.profile_id if m.profile_id is not None else '-'}",
        f"記録番号: {m.id}",
        "",
        "Xiaomi Smart Scale S200 から scale-bridge が自動で送ったメールです。",
    ])
    return subject, body


@register("gmail")
class GmailExporter(Exporter):
    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        g = self.config.sections.get("gmail", {})
        if not g.get("address") or not g.get("app_password"):
            raise ValueError("config.toml の [gmail] に address と app_password が要ります"
                             "（uv run tools/set_gmail.py で書けます）")
        self.address = g["address"]
        self.app_password = g["app_password"]
        self.to = self.options.get("to", self.address)
        self.prefix = self.options.get("subject_prefix", "[体重]")

    async def send(self, m: Measurement) -> None:
        subject, body = format_mail(m, self.prefix)
        msg = EmailMessage()
        msg["From"] = self.address
        msg["To"] = self.to
        msg["Subject"] = subject
        msg["Message-ID"] = make_msgid(idstring=f"scale-bridge-{m.id}")
        msg["X-Scale-Bridge-Id"] = str(m.id)
        msg.set_content(body)
        await asyncio.to_thread(self._send_sync, msg)

    def _send_sync(self, msg: EmailMessage) -> None:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
            s.login(self.address, self.app_password)
            s.send_message(msg)
