"""Tencent Cloud SMS (SendSms 2021-01-11) with TC3-HMAC-SHA256 request signing.

https://cloud.tencent.com/document/api/382/55981 and .../api/382/52072
One request, no retry: a repeated send could cost twice and confuse the user with two codes.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from datetime import UTC, datetime

import httpx

from .sms import SendResult

HOST = "sms.tencentcloudapi.com"
ACTION, VERSION, SERVICE = "SendSms", "2021-01-11", "sms"
REGIONS = ("ap-guangzhou", "ap-beijing", "ap-nanjing")
CONTENT_TYPE = "application/json; charset=utf-8"
ALGORITHM = "TC3-HMAC-SHA256"
CODE_MINUTES = "5"  # service.CODE_TTL
TEMPLATES = {"code": ("code",), "code,minutes": ("code", "minutes")}


def _hmac(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode(), hashlib.sha256).digest()


def signed_headers(secret_id, secret_key, region, body: bytes, timestamp: int) -> dict:
    date = datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d")
    names = "content-type;host;x-tc-action"
    canonical = "\n".join(
        (
            "POST",
            "/",
            "",
            f"content-type:{CONTENT_TYPE}\nhost:{HOST}\nx-tc-action:{ACTION.lower()}\n",
            names,
            hashlib.sha256(body).hexdigest(),
        )
    )
    scope = f"{date}/{SERVICE}/tc3_request"
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    to_sign = f"{ALGORITHM}\n{timestamp}\n{scope}\n{digest}"
    key = _hmac(_hmac(_hmac(("TC3" + secret_key).encode(), date), SERVICE), "tc3_request")
    signature = _hmac(key, to_sign).hex()
    return {
        "Authorization": f"{ALGORITHM} Credential={secret_id}/{scope}, "
        f"SignedHeaders={names}, Signature={signature}",
        "Content-Type": CONTENT_TYPE,
        "Host": HOST,
        "X-TC-Action": ACTION,
        "X-TC-Version": VERSION,
        "X-TC-Timestamp": str(timestamp),
        "X-TC-Region": region,
    }


def program_code(value) -> str:
    """Tencent's error name as a short program code; its message text is never kept."""
    text = value if isinstance(value, str) else ""
    return "tencent_" + (re.sub(r"[^A-Za-z0-9.]", "", text)[:60] or "unknown")


class TencentSender:
    name = "tencent"

    def __init__(
        self, secret_id, secret_key, *, app_id, sign_name, template_id,
        region=REGIONS[0], template_params="code", transport=None, clock=time.time,
    ):
        if region not in REGIONS:
            raise ValueError("tencent_sms_region must be one of: " + ", ".join(REGIONS))
        if template_params not in TEMPLATES:
            raise ValueError('tencent_sms_template_params must be "code" or "code,minutes"')
        if not all(
            isinstance(value, str) and value and not value.startswith("your-")
            for value in (secret_id, secret_key, app_id, sign_name, template_id)
        ):
            raise ValueError("tencent_sms_settings_missing")
        self._secret_id, self._secret_key = secret_id, secret_key
        self.app_id, self.sign_name, self.template_id = app_id, sign_name, template_id
        self.region, self.params = region, TEMPLATES[template_params]
        self.transport, self.clock = transport, clock

    def __repr__(self):  # never show the keys
        return f"TencentSender(region={self.region!r})"

    def send_code(self, phone_e164: str, code: str, *, purpose: str) -> SendResult:
        values = {"code": code, "minutes": CODE_MINUTES}
        body = json.dumps(
            {
                "PhoneNumberSet": [phone_e164],
                "SmsSdkAppId": self.app_id,
                "SignName": self.sign_name,
                "TemplateId": self.template_id,
                "TemplateParamSet": [values[name] for name in self.params],
            },
            ensure_ascii=False,
        ).encode()
        headers = signed_headers(
            self._secret_id, self._secret_key, self.region, body, int(self.clock())
        )
        try:
            with httpx.Client(
                transport=self.transport, trust_env=False, follow_redirects=False, timeout=10
            ) as client:
                response = client.post(f"https://{HOST}/", content=body, headers=headers)
            answer = response.json()["Response"]
            if answer.get("Error"):
                return SendResult(False, program_code(answer["Error"].get("Code")))
            (status,) = answer["SendStatusSet"]
            # A successful call can still carry a failed number: only "Ok" means accepted.
            if status.get("Code") == "Ok":
                return SendResult(True, "sent")
            return SendResult(False, program_code(status.get("Code")))
        except httpx.HTTPError:
            return SendResult(False, "tencent_unreachable")
        except (ValueError, KeyError, TypeError, AttributeError):
            return SendResult(False, "tencent_response_invalid")
