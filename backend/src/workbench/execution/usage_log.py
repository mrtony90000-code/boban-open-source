"""One stderr line per outside call: provider, operation and outcome only."""

from __future__ import annotations

import io
import json
import re
import sys
import threading
import time
from collections import Counter, deque
from datetime import UTC, datetime, timedelta, timezone

PREFIX = "boban_provider_call "
# Product days follow Beijing time.
CN = timezone(timedelta(hours=8), "Asia/Shanghai")
_TOKEN = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
PROVIDERS = ("deepseek", "tikhub", "doubao")
# Recent calls of this process, for the ops monitor (error rate / 429 / timeouts): (monotonic,
# provider, operation, outcome). Bounded; nothing identifying, same fields as the log line.
RECENT_LIMIT = 50000
_RECENT: deque = deque(maxlen=RECENT_LIMIT)
_RECENT_LOCK = threading.Lock()


def recent(seconds: float, *, clock=time.monotonic) -> list[tuple[float, str, str, str]]:
    """This process's calls within the last ``seconds`` (oldest first)."""
    since = clock() - seconds
    with _RECENT_LOCK:
        items = list(_RECENT)  # copy under the lock; filter outside it
    return [item for item in items if item[0] >= since]


def _clean(value) -> str:
    text = str(value)
    return text if _TOKEN.fullmatch(text) else "other"


def record(provider: str, operation: str, outcome) -> None:
    """Emit one usage line. Never raises."""
    try:
        now = datetime.now(UTC)
        line = PREFIX + json.dumps(
            {
                "day": now.astimezone(CN).date().isoformat(),
                "at": now.isoformat(timespec="seconds"),
                "provider": _clean(provider),
                "operation": _clean(operation),
                "outcome": _clean(outcome),
            },
            separators=(",", ":"),
            sort_keys=True,
        )
        with _RECENT_LOCK:
            _RECENT.append((time.monotonic(), _clean(provider), _clean(operation), _clean(outcome)))
        print(line, file=sys.stderr, flush=True)
    except Exception:  # noqa: BLE001 - visibility must never break a provider call
        pass


def summarize(lines):
    """Return {day: {provider: {"calls": n, "operations": {op: n}, "outcomes": {o: n}}}}."""
    days: dict = {}
    for raw in lines:
        index = raw.find(PREFIX)
        if index < 0:
            continue
        try:
            item = json.loads(raw[index + len(PREFIX) :])
            day, provider = str(item["day"]), str(item["provider"])
            operation, outcome = str(item["operation"]), str(item["outcome"])
        except (ValueError, KeyError, TypeError):
            continue
        slot = days.setdefault(day, {}).setdefault(
            provider, {"calls": 0, "operations": Counter(), "outcomes": Counter()}
        )
        slot["calls"] += 1
        slot["operations"][operation] += 1
        slot["outcomes"][outcome] += 1
    return {
        day: {
            provider: {
                "calls": value["calls"],
                "operations": dict(value["operations"].most_common()),
                "outcomes": dict(value["outcomes"].most_common()),
            }
            for provider, value in sorted(providers.items())
        }
        for day, providers in sorted(days.items())
    }


def render(summary) -> str:
    rows = ["日期        " + "".join(f"{p:>10}" for p in PROVIDERS) + "   明细"]
    for day, providers in summary.items():
        counts = "".join(f"{providers.get(p, {}).get('calls', 0):>10}" for p in PROVIDERS)
        detail = "; ".join(
            f"{p}: " + ", ".join(f"{op}={n}" for op, n in list(v["operations"].items())[:4])
            for p, v in providers.items()
        )
        rows.append(f"{day}  {counts}   {detail}")
    return "\n".join(rows)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # journald output can carry stray non-UTF-8 bytes; never let one abort the summary.
    summary = summarize(io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace"))
    if "--json" in argv:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(render(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
