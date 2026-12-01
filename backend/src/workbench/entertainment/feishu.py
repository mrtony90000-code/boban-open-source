"""Optional messages to a Feishu custom bot: user feedback and server errors.

https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot
The webhook address works like a password: it is never logged, stored or sent to the page.
"""

from __future__ import annotations

import base64
import collections
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time

import httpx

from .brand import brand

log = logging.getLogger(__name__)
# These libraries log whole request addresses, and the webhook address is a secret.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

WEBHOOK_ENV, SECRET_ENV = "FEISHU_WEBHOOK_URL", "FEISHU_WEBHOOK_SECRET"
WEBHOOK = re.compile(r"https://open\.feishu\.cn/open-apis/bot/v2/hook/[A-Za-z0-9-]{8,80}")
MAX_BYTES = 18 * 1024  # Feishu allows 20 KB for the whole body
ALERTS_PER_HOUR = 6


def filled(value) -> str | None:
    return value if value and not value.startswith("your-") else None


def webhook(environment=None) -> str | None:
    """The configured bot address, or None. Only Feishu's own address is accepted."""
    value = filled((os.environ if environment is None else environment).get(WEBHOOK_ENV))
    if value is None:
        return None
    if not WEBHOOK.fullmatch(value):
        raise ValueError(f"{WEBHOOK_ENV} must be a Feishu custom bot address.")
    return value


def sign(secret: str, timestamp: int) -> str:
    """Feishu's rule: "timestamp\\nsecret" is the key and the message is empty."""
    key = f"{timestamp}\n{secret}".encode()
    return base64.b64encode(hmac.new(key, b"", hashlib.sha256).digest()).decode()


def plain(text: str) -> str:
    """Text that cannot mention anyone (``<at ...>``) and fits in one message."""
    text = text.replace("<", "＜").replace(">", "＞")
    return text.encode()[:MAX_BYTES].decode(errors="ignore")


def send(hook: str, text: str, *, secret=None, transport=None, clock=time.time):
    """(ok, short code). One request, no redirect and no retry; never raises."""
    body = {"msg_type": "text", "content": {"text": plain(text)}}
    secret = filled(os.environ.get(SECRET_ENV) if secret is None else secret)
    if secret:
        timestamp = int(clock())
        body = {"timestamp": str(timestamp), "sign": sign(secret, timestamp), **body}
    try:
        with httpx.Client(
            transport=transport, trust_env=False, follow_redirects=False, timeout=10
        ) as client:
            answer = client.post(
                hook,
                content=json.dumps(body, ensure_ascii=False).encode(),
                headers={"Content-Type": "application/json"},
            ).json()
        code = answer.get("code") if isinstance(answer, dict) else None
    except Exception:  # the exception text can carry the address: never kept
        return False, "feishu_unreachable"
    if type(code) is not int:
        return False, "feishu_response_invalid"
    return (True, "sent") if code == 0 else (False, f"feishu_{code}")


class ErrorAlerts(logging.Handler):
    """Server errors (5xx) as short messages: error code, trace id and route, nothing else."""

    def __init__(self, hook, *, post=send, clock=time.time):
        super().__init__(logging.INFO)
        self._hook, self._post, self.clock = hook, post, clock
        self.sent, self.skipped = collections.deque(), 0

    def emit(self, record):
        try:
            if not str(record.msg).startswith("BOBAN_ERR") or not record.args:
                return
            line = json.loads(record.args[0])
            if type(line.get("status")) is not int or line["status"] < 500:
                return
            text = self._message(line)
            if text:
                threading.Thread(target=self._send, args=(text,), daemon=True).start()
        except Exception:  # an alert must never break the request that failed
            pass

    def _message(self, line):
        moment = self.clock()
        while self.sent and moment - self.sent[0] > 3600:
            self.sent.popleft()
        if len(self.sent) >= ALERTS_PER_HOUR:
            self.skipped += 1
            return None
        self.sent.append(moment)
        skipped, self.skipped = self.skipped, 0
        text = (
            brand(f"【播伴AI 服务器错误】{line.get('code') or '-'}\n"
            f"追踪号：{line.get('rid') or '-'}\n"
            f"位置：{line.get('method') or '-'} {line.get('route') or '-'}")
        )
        return text + (f"\n另有 {skipped} 条未发送" if skipped else "")

    def _send(self, text):
        ok, outcome = self._post(self._hook, text)
        if not ok:
            log.warning("feishu alert not sent outcome=%s", outcome)


def install_alerts(logger_name="boban.errors", environment=None):
    """Add the alerts when a bot is configured. Returns the handler, or None."""
    hook = webhook(environment)
    if hook is None:
        return None
    logger = logging.getLogger(logger_name)
    for old in [item for item in logger.handlers if isinstance(item, ErrorAlerts)]:
        logger.removeHandler(old)
    handler = ErrorAlerts(hook)
    logger.addHandler(handler)
    return handler
