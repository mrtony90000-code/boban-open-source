"""问题反馈。

主播在「帮助 → 问题反馈」或手机「我的 → 问题反馈」里写一段话、可选附一张截图，页面自动带上
当前页面名、前端版本号、最近几条错误码和追踪号。这里收下后：

1. 存一份到 ``<data_root>/feedback/<YYYY-MM>/<id>.json``（截图另存 ``<id>.<ext>``），只在服务器上；
2. 配置了飞书群机器人（``FEISHU_WEBHOOK_URL``，见 feishu.py）时，推送一条文字消息；
   没有配置就只存不推。

开关（settings）：
- ``feedback_enabled``（默认 true）：关掉后入口隐藏、接口回「暂时关闭」。
- ``feedback_notify_enabled``（默认 true）：关掉后只存不推。

防刷：同一个工作区 10 分钟最多 ``PER_10_MIN`` 条、一天最多 ``PER_DAY`` 条；同一个来源地址按
``IP_FACTOR`` 倍另算一份（匿名使用时，换个匿名工作区就能绕过工作区限频；公会办公室、手机
网络常常多人共用一个地址，所以放宽）；全站一小时最多存 ``SAVE_PER_HOUR`` 条（存满时回
「通道有点忙」，不说成这位主播提交太多）、一天最多存 ``IMAGE_BYTES_PER_DAY`` 字节截图，服务器
剩余空间低于 ``MIN_FREE_BYTES`` 时不存截图；全站一小时最多推送 ``NOTIFY_PER_HOUR`` 条，
超出的照存不推，群里下一条推送会带上「另有 N 条未推送」。推送在后台进行，不拖慢提交。

隐私：只收页面自己生成的字段（页面名、版本号、错误码、追踪号、时间）和主播自己写的描述；描述和
所有字段都过一遍 ``redact``（手机号、令牌、带签名的链接去掉）。群里只显示工作区编号的短哈希，
不显示群机器人地址、Cookie、账号凭据；日志里也不写描述原文。账号注销时，这个工作区的反馈（含截图）
在注销的文件删除一步里一起删掉（``purge_owner``）。推到群里的文字把尖括号换成全角，
防止描述里写的 ``<at user_id="all">`` 在群里 @所有人；描述每行加前缀，伪造不了字段行。
"""

from __future__ import annotations

import asyncio
import base64
import collections
import json
import logging
import os
import re
import secrets
import shutil
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.background import BackgroundTask

from . import feishu
from .errors.render import redact, short_hash
from .service import ServiceError

log = logging.getLogger(__name__)

PATH = "/api/entertainment/feedback"
MAX_TEXT = 1000
MAX_IMAGE = 2 * 1024 * 1024  # decoded screenshot bytes
MAX_BODY = MAX_IMAGE * 4 // 3 + 16 * 1024  # base64 + the rest of the form
PER_10_MIN = 3
PER_DAY = 10
# A source address is shared by a guild office or a mobile carrier: it only stops abuse.
IP_FACTOR = 4
NOTIFY_PER_HOUR = 30
SAVE_PER_HOUR = 120
IMAGE_BYTES_PER_DAY = 200 * 1024 * 1024
MIN_FREE_BYTES = 2 * 1024 * 1024 * 1024
MAX_KEYS = 5000
_BEIJING = timezone(timedelta(hours=8))
_CODE = r"^BB-[A-Z]{2,5}-\d{4}$"
_TRACE = r"^[A-Fa-f0-9]{6,32}$"
_IMAGE = re.compile(r"^data:image/(jpeg|png|webp);base64,([A-Za-z0-9+/=\s]+)$")
_MAGIC = {"jpeg": b"\xff\xd8\xff", "png": b"\x89PNG\r\n\x1a\n", "webp": b"RIFF"}
_EXT = {"jpeg": "jpg", "png": "png", "webp": "webp"}


class RecentError(BaseModel):
    model_config = ConfigDict(extra="ignore")
    code: str = Field(pattern=_CODE)
    trace_id: str = Field(pattern=_TRACE)
    at: str | None = Field(default=None, max_length=40)
    page: str | None = Field(default=None, max_length=40)


class FeedbackForm(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str = Field(max_length=MAX_TEXT)
    page: str | None = Field(default=None, max_length=40)
    version: str | None = Field(default=None, max_length=64)
    errors: list[RecentError] = Field(default_factory=list, max_length=5)
    screenshot: str | None = Field(default=None, max_length=MAX_BODY)


def enabled(settings) -> bool:
    return settings.get("feedback_enabled", True) is not False


def notify_enabled(settings) -> bool:
    return settings.get("feedback_notify_enabled", True) is not False


_BREAKS = re.compile(r"\r\n?|[\u2028\u2029\x85]")


def _clean(value: str | None, limit: int) -> str:
    if not value:
        return ""
    # Every line break becomes "\n" (the group message prefixes each line; a bare "\r" or
    # U+2028 would otherwise start an unprefixed line that looks like a field).
    value = _BREAKS.sub("\n", value)
    return redact(re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", value), limit=limit).strip()


def _one_line(value: str | None, limit: int) -> str:
    return re.sub(r"\s+", " ", _clean(value, limit))


def _image(value: str | None) -> tuple[str, bytes] | None:
    if not value:
        return None
    match = _IMAGE.match(value)
    if not match:
        raise ServiceError("feedback_image_invalid", "截图格式不对，请换一张截图再提交。", 400)
    try:
        data = base64.b64decode(re.sub(r"\s+", "", match.group(2)), validate=True)
    except ValueError:
        raise ServiceError(
            "feedback_image_invalid", "截图格式不对，请换一张截图再提交。", 400
        ) from None
    kind = match.group(1)
    if len(data) > MAX_IMAGE:
        raise ServiceError("feedback_image_too_large", "截图太大了，请截小一点的范围再提交。", 413)
    if not data.startswith(_MAGIC[kind]) or (kind == "webp" and data[8:12] != b"WEBP"):
        raise ServiceError("feedback_image_invalid", "截图格式不对，请换一张截图再提交。", 400)
    return _EXT[kind], data


class Limiter:
    """In-memory limits. Time is passed in (testable).

    - per key (``ws:<owner>`` and ``ip:<address>``, the latter ``IP_FACTOR`` times looser):
      ``PER_10_MIN`` / 10 min and ``PER_DAY`` / day;
    - site-wide saves per hour and screenshot bytes per day;
    - the group's hourly push cap.
    Keys are kept in least-recently-used order and capped at ``MAX_KEYS``.
    """

    def __init__(self):
        self.keys: collections.OrderedDict[str, collections.deque] = collections.OrderedDict()
        self.saved: collections.deque = collections.deque()
        self.images: collections.deque = collections.deque()  # (time, bytes)
        self.pushed: collections.deque = collections.deque()
        self.skipped = 0

    def _seen(self, key: str, now: float) -> collections.deque:
        seen = self.keys.get(key)
        if seen is None:
            seen = self.keys[key] = collections.deque()
            while len(self.keys) > MAX_KEYS:
                self.keys.popitem(last=False)
        else:
            self.keys.move_to_end(key)
        while seen and now - seen[0] > 86400:
            seen.popleft()
        return seen

    def allow(self, keys: list[str], now: float) -> str:
        """``"ok"`` when allowed (and counted); else ``"busy"`` (site-wide hourly cap, not this
        streamer's fault) or ``"frequent"`` (this workspace or this address)."""
        while self.saved and now - self.saved[0] > 3600:
            self.saved.popleft()
        if len(self.saved) >= SAVE_PER_HOUR:
            return "busy"
        lists = []
        for key in keys:
            factor = IP_FACTOR if key.startswith("ip:") else 1
            seen = self.keys.get(key)
            if seen is not None:
                seen = self._seen(key, now)
                if (
                    sum(1 for at in seen if now - at <= 600) >= PER_10_MIN * factor
                    or len(seen) >= PER_DAY * factor
                ):
                    return "frequent"
            lists.append(key)
        # Only an accepted submission creates keys (a refused one cannot evict others' counts).
        for key in lists:
            self._seen(key, now).append(now)
        self.saved.append(now)
        return "ok"

    def refund(self, keys: list[str], now: float) -> None:
        """A save that failed does not count against the streamer."""
        for key in keys:
            seen = self.keys.get(key)
            if seen and seen[-1] == now:
                seen.pop()
        if self.saved and self.saved[-1] == now:
            self.saved.pop()

    def refund_image(self, size: int, now: float) -> None:
        if self.images and self.images[-1] == (now, size):
            self.images.pop()

    def image_room(self, size: int, now: float) -> bool:
        while self.images and now - self.images[0][0] > 86400:
            self.images.popleft()
        if sum(item[1] for item in self.images) + size > IMAGE_BYTES_PER_DAY:
            return False
        self.images.append((now, size))
        return True

    def may_push(self, now: float) -> bool:
        while self.pushed and now - self.pushed[0] > 3600:
            self.pushed.popleft()
        if len(self.pushed) >= NOTIFY_PER_HOUR:
            self.skipped += 1
            return False
        self.pushed.append(now)
        return True


def _safe(value: str) -> str:
    """Group text: angle brackets to full width so ``<at ...>`` cannot mention anyone."""
    return value.replace("<", "＜").replace(">", "＞")


def _beijing(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone(_BEIJING).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return iso


def message_text(record: dict, skipped: int = 0) -> str:
    lines = [
        f"【问题反馈】{record['id']}",
        f"时间：{_beijing(record['received_at'])}（北京时间）",
        f"工作区：{record['owner_hash'] or '-'}",
        f"页面：{_safe(record['page'] or '-')}　版本：{_safe(record['version'] or '-')}",
    ]
    if record["errors"]:
        codes = "；".join(
            f"{item['code']} · {item['trace_id']}"
            + (f"（{_safe(item['page'])}）" if item["page"] else "")
            for item in record["errors"]
        )
        lines.append(f"最近的错误：{codes}")
    image = record["image"]
    if image:
        lines.append(f"截图：有，存在服务器 feedback/{image}")
    elif record.get("image_dropped"):
        lines.append("截图：主播附了，但服务器这次没有存（截图总量或剩余空间到了上限）")
    else:
        lines.append("截图：无")
    lines.append("描述（以下每行是主播写的原文）：")
    more = "…（全文存在服务器）" if len(record["text"]) > 600 else ""
    body = _safe(record["text"][:600] + more)
    lines.extend(f"│ {line}" for line in body.split("\n"))
    if skipped:
        lines.append(f"（这一小时另有 {skipped} 条反馈超过推送上限，只存在服务器上）")
    return "\n".join(lines)


def _write(folder: Path, name: str, data: bytes) -> None:
    """Whole file or nothing, and never over an existing one (``FileExistsError``)."""
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / f".{name}.{secrets.token_hex(4)}.tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.link(temp, folder / name)
    finally:
        temp.unlink(missing_ok=True)


def _taken(folder: Path, ident: str) -> bool:
    return any((folder / f"{ident}.{ext}").exists() for ext in ("json", *_EXT.values()))


def _month(record: dict) -> str:
    """Folder month, Beijing time like the id's date (``received_at`` itself stays UTC)."""
    return datetime.fromisoformat(record["received_at"]).astimezone(_BEIJING).strftime("%Y-%m")


def save(root: Path, record: dict, image: tuple[str, bytes] | None) -> None:
    """Screenshot first, then the record; a record that fails takes its screenshot with it (an
    orphan screenshot could never be found again by ``purge_owner``)."""
    folder = root / "feedback" / _month(record)
    if _taken(folder, record["id"]):
        raise FileExistsError(record["id"])
    shot = folder / f"{record['id']}.{image[0]}" if image else None
    if image:
        _write(folder, shot.name, image[1])
    try:
        _write(folder, f"{record['id']}.json", json.dumps(record, ensure_ascii=False).encode())
    except BaseException:
        if shot is not None:
            shot.unlink(missing_ok=True)
        raise


_RECORD = re.compile(r"^FB-\d{4}-[0-9A-F]{6}$")


def purge_owner(root: Path, owner: str) -> int:
    """Account deletion: remove every feedback record (and its screenshot) of ``owner``.

    Called from the deletion's file step (``WorkspacePurger.purge_files``) before it is marked
    complete, so a crash in between repeats it; repeating is harmless. Never follows a symlink
    and only removes ``<id>.json`` / ``<id>.<ext>`` names this module writes. Returns how many
    records were removed. Raises ``OSError`` when a matching file could not be removed.
    """
    base = Path(root) / "feedback"
    if not owner or not base.is_dir() or base.is_symlink():
        return 0
    removed = 0
    for month in sorted(base.iterdir()):
        if month.is_symlink() or not month.is_dir():
            continue
        for path in sorted(month.glob("FB-*.json")):
            if path.is_symlink() or not _RECORD.match(path.stem):
                continue
            try:
                record = json.loads(path.read_bytes())
            except (OSError, ValueError):
                continue
            if not isinstance(record, dict) or record.get("owner") != owner:
                continue
            for ext in _EXT.values():
                image = month / f"{path.stem}.{ext}"
                if image.is_symlink() or image.is_file():
                    image.unlink()
            path.unlink()
            removed += 1
    if removed:
        log.info("feedback purged for deleted account records=%d", removed)
    return removed


def push_target(settings) -> str | None:
    """The group robot address, or None when pushing is off or not configured."""
    return feishu.webhook() if notify_enabled(settings) else None


def push(hook: str, text: str) -> tuple[bool, str]:
    """Returns (ok, short code); never raises."""
    return feishu.send(hook, text)


def _client_address(request: Request) -> str:
    # Caddy (no trusted proxies configured) replaces any incoming X-Forwarded-For with the peer:
    # the last entry is the one our own proxy wrote.
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[-1].strip()[:64] or "-"
    return (request.client.host if request.client else "") or "-"


def _disk_free(root: Path) -> int:
    try:
        return shutil.disk_usage(root).free
    except OSError:
        return 0


async def _body(request: Request) -> bytes | None:
    declared = request.headers.get("content-length", "")
    if declared.isascii() and declared.isdigit() and int(declared) > MAX_BODY:
        return None
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def install_routes(app, root: Path, settings, *, clock=time.time) -> Limiter:
    limiter = Limiter()

    async def notify(hook: str, record: dict, skipped: int) -> None:
        ok, outcome = await asyncio.to_thread(push, hook, message_text(record, skipped))
        if not ok:
            limiter.skipped += skipped + 1  # this one and the earlier ones: told next time
        log.info("feedback push id=%s notified=%s outcome=%s", record["id"], ok, outcome)

    @app.post(PATH, status_code=201)
    async def feedback(request: Request):
        if not enabled(settings):
            raise ServiceError("feedback_disabled", "问题反馈暂时关闭了，请稍后再试。", 409)
        raw = await _body(request)
        if raw is None:
            raise ServiceError(
                "feedback_image_too_large", "截图太大了，请截小一点的范围再提交。", 413
            )
        try:
            form = FeedbackForm.model_validate_json(raw)
        except (ValueError, ValidationError):
            raise ServiceError(
                "feedback_invalid", "反馈内容没有读出来，请检查后再提交。", 400
            ) from None
        text = _clean(form.text, MAX_TEXT)
        if not text:
            raise ServiceError("feedback_empty", "请先写一句遇到了什么问题，再提交。", 400)
        image = _image(form.screenshot)
        owner = getattr(request.state, "owner", None) or ""
        now = clock()
        keys = [f"ws:{owner or '-'}", f"ip:{_client_address(request)}"]
        verdict = limiter.allow(keys, now)
        if verdict == "busy":
            raise ServiceError("feedback_busy", "反馈通道这会儿有点忙，请过一会儿再提交。", 429)
        if verdict != "ok":
            raise ServiceError(
                "feedback_too_frequent",
                "反馈提交得有点多了，我们已经收到前面几条，请过一会儿再提交。",
                429,
            )
        at = datetime.fromtimestamp(now, UTC)
        record = {
            "id": "",
            "received_at": at.isoformat(timespec="seconds"),
            "owner": owner or None,
            "owner_hash": short_hash("ws", owner) if owner else None,
            "page": _one_line(form.page, 40),
            "version": _one_line(form.version, 64),
            "errors": [
                {
                    "code": item.code,
                    "trace_id": item.trace_id.upper(),
                    "at": _one_line(item.at, 40),
                    "page": _one_line(item.page, 40),
                }
                for item in form.errors
            ],
            "text": text,
            "user_agent": _one_line(request.headers.get("user-agent"), 200),
            "image": None,
        }
        if image and (
            await asyncio.to_thread(_disk_free, root) < MIN_FREE_BYTES
            or not limiter.image_room(len(image[1]), now)
        ):
            image, record["image_dropped"] = None, True
        saved = False
        for _ in range(5):  # a taken id (same day, same 6 hex digits) gets a new one
            record["id"] = f"FB-{at.astimezone(_BEIJING):%m%d}-{secrets.token_hex(3).upper()}"
            if image:
                record["image"] = f"{_month(record)}/{record['id']}.{image[0]}"
            try:
                await asyncio.to_thread(save, root, record, image)
                saved = True
                break
            except FileExistsError:
                continue
            except OSError as error:
                log.warning(
                    "feedback save failed id=%s error=%s", record["id"], type(error).__name__
                )
                break
        if not saved:
            limiter.refund(keys, now)
            if image:
                limiter.refund_image(len(image[1]), now)
            raise ServiceError(
                "feedback_save_failed", "反馈这次没有存上，请稍后再提交一次。", 503
            ) from None
        hook = await asyncio.to_thread(push_target, settings)
        outcome, background = "no_target", None
        if hook:
            outcome = "queued"
            if limiter.may_push(now):
                skipped, limiter.skipped = limiter.skipped, 0
                # After the response is sent: a slow group robot never holds the streamer's dialog.
                background = BackgroundTask(notify, hook, record, skipped)
            else:
                outcome = "capped"
        log.info(
            "feedback received id=%s page=%s errors=%d image=%s dropped=%s outcome=%s",
            record["id"],
            record["page"] or "-",
            len(record["errors"]),
            bool(image),
            bool(record.get("image_dropped")),
            outcome,
        )
        return JSONResponse(
            {"id": record["id"], "received": True}, status_code=201, background=background
        )

    return limiter
