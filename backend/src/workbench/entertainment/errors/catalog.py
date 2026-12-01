"""Public error codes: ``BB-<module>-<category><3 digits>``.

``catalog.json`` is the single source of truth; it is append-only (numbers are never changed or
reused) and regenerated with ``build_catalog``.  Lookup order at runtime:
explicit public code → (route module, legacy code) → ``BB-<module>-<category>000`` derived from
the HTTP status (logged as unregistered).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

CATALOG_PATH = Path(__file__).with_name("catalog.json")
MODULES = ("ACC", "PRO", "PRE", "LIVE", "REV", "AST", "SYS", "USR", "ADM")
PUBLIC_CODE = re.compile(r"BB-(?:ACC|PRO|PRE|LIVE|REV|AST|SYS|USR|ADM)-[1-9]\d{3}")

# Category -> (retryable, action, default user message).  Messages are short: one Chinese
# sentence, what happened + what to do next, no vendor or technical words.
CATEGORIES = {
    1: (False, "none", "填写的内容有误，请检查后再试。"),
    2: (False, "refresh", "内容已经变化，请刷新后再试。"),
    3: (False, "refresh", "请刷新页面后再试。"),
    4: (True, "wait", "操作太频繁，请稍等一会儿再试。"),
    5: (True, "retry", "服务暂时不可用，稍后自动恢复，也可以点重试。"),
    6: (True, "reconnect", "直播画面暂时拉不到，可以点「重连」再试。"),
    7: (True, "retry", "这次结果不完整，可以稍后重试。"),
    8: (True, "retry", "网络或页面出了点问题，请重试。"),
    9: (
        False,
        "contact",
        "系统出了点问题，已经记录，请稍后重试；一直这样可以在「问题反馈」里告诉我们。",
    ),
}
# Fixed SYS codes that are not legacy-code mappings.
UNCAUGHT = "BB-SYS-9000"
GATEWAY = "BB-SYS-5001"


# Reserved numbers: never handed out by build_catalog.
RESERVED = {
    "BB-SYS-2001": "workspace_resetting",
    "BB-SYS-5001": "gateway_unavailable",
    "BB-SYS-8001": "network_unavailable",
    "BB-SYS-8002": "response_unreadable",
    "BB-SYS-8003": "page_load_failed",
}
# Codes whose meaning the generic rules below get wrong (reviewed by hand).
CATEGORY_OVERRIDES = {
    # account lookup input (ProviderError defaults to 409, but the user can fix the input)
    "account_url_invalid": 1,
    "account_query_invalid": 1,
    "account_query_ambiguous": 1,
    "account_query_unreadable": 1,
    "account_share_not_profile": 1,
    "profile_identity_mismatch": 1,
    "profile_identity_unverified": 1,
    "account_lookup_incomplete": 7,
    "account_share_unexpanded": 7,  # 快手短链这次没打开：可以重试
    "live_parallel_limit": 4,
    "workspace_resetting": 2,
    # model output problems: not the streamer's input, worth a retry
    "agent_model_output_invalid": 7,
    "agent_model_source_invalid": 7,
    "live_media_unavailable": 6,
}
# Button overrides agreed with the frontend notice component (notice.ts LOCAL_ACTION): the
# workspace is being initialised and will be ready by itself -> wait, not refresh.
ACTION_OVERRIDES = {"BB-SYS-2001": (True, "wait")}
# Reserved codes that mean the same thing on every page.
GLOBAL_LEGACY = {legacy: public for public, legacy in RESERVED.items()}


def category_for_status(status: int) -> int:
    if status in (401, 403):
        return 3
    if status in (404, 409, 410, 412):
        return 2  # gone or changed: refresh
    if status == 429:
        return 4
    if status in (502, 503, 504):
        return 5
    if status == 405 or status >= 500:
        return 9  # a page/server mismatch, not something the user typed
    return 1


def category_for(code: str, status: int, module: str = "SYS") -> int:
    """Category for a legacy code: by explicit override or meaning, else by HTTP status."""
    if code in CATEGORY_OVERRIDES:
        return CATEGORY_OVERRIDES[code]
    if code.endswith("_disabled"):
        return category_for_status(status)  # a switched-off feature does not recover by itself
    if any(word in code for word in ("budget", "rate_limit", "too_many", "concurrency")):
        return 4
    if module == "LIVE" and (code.startswith(("media_", "stream_")) or "media_input" in code):
        return 6
    if (
        "_model_" in code
        or code.startswith(("model_", "public_"))
        or code.endswith(("_unavailable", "_timeout"))
        or "provider" in code
    ) and status not in (400, 401, 403, 404, 413, 415, 422):
        return 5
    if "incomplete" in code and status not in (400, 413, 422):
        return 7
    return category_for_status(status)


@dataclass(frozen=True)
class Entry:
    public_code: str
    module: str
    legacy: str
    category: int
    registered: bool

    @property
    def retryable(self) -> bool:
        return ACTION_OVERRIDES.get(self.public_code, CATEGORIES[self.category][:2])[0]

    @property
    def action(self) -> str:
        return ACTION_OVERRIDES.get(self.public_code, CATEGORIES[self.category][:2])[1]

    @property
    def default_message(self) -> str:
        return CATEGORIES[self.category][2]


@cache
def _table() -> dict[tuple[str, str], dict]:
    rows = json.loads(CATALOG_PATH.read_text()) if CATALOG_PATH.is_file() else []
    return {(r["module"], r["legacy"]): r for r in rows if not r.get("retired")}


def entries() -> list[dict]:
    return json.loads(CATALOG_PATH.read_text()) if CATALOG_PATH.is_file() else []


def _entry(row: dict, registered: bool = True) -> Entry:
    code = row["public_code"]
    return Entry(code, row["module"], row["legacy"], int(code.split("-")[2][0]), registered)


def lookup(module: str, legacy: str | None, status: int) -> Entry:
    module = module if module in MODULES else "SYS"
    by_pair = _table()
    if legacy in GLOBAL_LEGACY:
        return fixed(GLOBAL_LEGACY[legacy], legacy)
    if legacy:
        row = by_pair.get((module, legacy))
        if row:
            return _entry(row)
    category = category_for_status(status)
    return Entry(f"BB-{module}-{category}000", module, legacy or "", category, False)


def fixed(public_code: str, legacy: str = "") -> Entry:
    _, module, number = public_code.split("-")
    return Entry(public_code, module, legacy, int(number[0]), True)
