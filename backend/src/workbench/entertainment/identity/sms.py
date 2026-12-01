"""SMS sending. Tests only ever use ``FakeSender``; the real one is ``tencent_sms.py``.

Off unless ``sms_sender`` is set. Logs carry the challenge id and a masked number only.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("workbench.entertainment.identity.sms")


@dataclass(frozen=True)
class SendResult:
    ok: bool
    code: str  # program code only, never provider text


def mask(e164: str) -> str:
    digits = e164[-11:]
    return digits[:3] + "****" + digits[-4:]


class DisabledSender:
    name = "disabled"

    def send_code(self, phone_e164: str, code: str, *, purpose: str) -> SendResult:
        return SendResult(False, "sms_sender_disabled")


class FakeSender:
    """Keeps sent codes in memory (tests) and optionally appends to a local dev file."""

    name = "fake"

    def __init__(self, path: Path | None = None):
        self.path = path
        self.outbox: list[dict] = []
        self._lock = threading.Lock()
        self.fail_next = False

    def send_code(self, phone_e164: str, code: str, *, purpose: str) -> SendResult:
        with self._lock:
            if self.fail_next:
                self.fail_next = False
                return SendResult(False, "fake_failure")
            self.outbox.append({"phone": phone_e164, "code": code, "purpose": purpose})
        if self.path is not None:
            # Local development only (never with a public origin): the developer reads the code.
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(f"{mask(phone_e164)} {purpose} {code}\n")
            self.path.chmod(0o600)
        return SendResult(True, "sent")

    def last_code(self, phone_e164: str) -> str | None:
        with self._lock:
            for item in reversed(self.outbox):
                if item["phone"] == phone_e164:
                    return item["code"]
        return None


def make_sender(settings: dict, data_root: Path, *, public: bool):
    kind = settings.get("sms_sender", "disabled")
    if kind == "fake":
        if public:
            raise ValueError("sms_fake_sender_forbidden_on_public_origin")
        return FakeSender(Path(data_root) / "dev-sms.log")
    if kind == "tencent":
        from workbench.execution.credentials import project_credentials

        from .tencent_sms import TencentSender

        load = project_credentials().load
        return TencentSender(
            load("tencent-id").value,
            load("tencent-key").value,
            app_id=settings.get("tencent_sms_app_id"),
            sign_name=settings.get("tencent_sms_sign_name"),
            template_id=settings.get("tencent_sms_template_id"),
            region=settings.get("tencent_sms_region", "ap-guangzhou"),
            template_params=settings.get("tencent_sms_template_params", "code"),
        )
    if kind != "disabled":
        log.warning("unknown sms_sender setting; sending disabled")
    return DisabledSender()
