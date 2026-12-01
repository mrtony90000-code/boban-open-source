"""What the portrait analysis is doing right now, for the waiting page.

这一步反馈慢，要让客户愿意等、实时看到变化。Each step says what it does, how much has
been read so far, and roughly how long is left. Everything here is read from the job and the
saved collection; nothing is invented. The time estimate is a typical duration, labelled as
such, never a promise.
"""

from datetime import UTC, datetime

# (stage, title, what it does, typical seconds). Typical total ≈ 4.5 min, first version ≈ 33 s
# (portrait-v2 delivery).
STEPS = (
    ("snapshot", "看看你的粉丝和近况", "粉丝画像、近期增长和最新作品", 12),
    ("quick_portrait", "整理第一版画像", "把刚读到的资料整理成第一版", 21),
    ("deepening", "深读作品和评论", "多读一些作品、评论和你的回复", 100),
    ("media", "听一听、看一看代表作", "了解才艺、说话方式和画面", 80),
    ("deep_portrait", "补全画像", "用全部资料重写画像", 57),
)
ORDER = [s[0] for s in STEPS]
# Kuaishou has no account snapshot (the data service offers no fan statistics for
# it), so its first step only reads the newest works; each request is slower (about 5 s), so the
# bounded deep read takes longer. Typical seconds are estimates until timed on production.
KS_STEPS = (
    ("snapshot", "读你最新的作品", "最新一页公开作品", 10),
    ("quick_portrait", "整理第一版画像", "把刚读到的作品整理成第一版", 21),
    ("deepening", "深读作品和评论", "多读一些作品、评论和你的回复", 270),
    ("media", "听一听、看一看代表作", "了解才艺、说话方式和画面", 80),
    ("deep_portrait", "补全画像", "用全部资料重写画像", 57),
)


def steps_for(platform):
    return KS_STEPS if platform == "kuaishou" else STEPS


def _seconds(start, end=None):
    try:
        a = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
        b = datetime.fromisoformat(str(end).replace("Z", "+00:00")) if end else datetime.now(UTC)
        if a.tzinfo is None:
            a = a.replace(tzinfo=UTC)
        if b.tzinfo is None:
            b = b.replace(tzinfo=UTC)
        return max(0, int((b - a).total_seconds()))
    except (TypeError, ValueError):
        return None


def _title(text, size=22):
    text = " ".join(str(text or "").split())
    for mark in ("#", "@"):
        text = text.split(mark)[0].strip() or text
    return text[:size] + ("…" if len(text) > size else "")


def view(job, collection, evidence=(), *, sources=None, persona=None, now=None, platform=None):
    """Steps with status/detail, live counts, elapsed and a typical remaining time."""
    table = steps_for(platform or (job or {}).get("platform"))
    job = job or {}
    collection = collection or {}
    if not job.get("id") or job.get("stage") is None and job.get("status") != "running":
        return None
    running = job.get("status") == "running"
    stage = job.get("stage") or "snapshot"
    errors = job.get("stage_errors") or {}
    at = ORDER.index(stage) if stage in ORDER else (len(ORDER) if stage == "done" else 0)
    works = int(collection.get("works") or 0)
    comments = int(collection.get("comments") or 0)
    replies = int(collection.get("replies") or 0)
    media_total = int(collection.get("media_target_count") or 0)
    media_done = int(collection.get("media_analyzed") or 0)
    snapshot = ((sources or {}).get("snapshot") or {}).get("sources") or {}
    snapshot_ok = sum(1 for item in snapshot.values() if (item or {}).get("status") == "ok")
    first_ready = bool(job.get("quick_ready_at"))

    def detail(key):
        if key == "snapshot" and table is KS_STEPS:
            if errors.get("first_page"):
                return "作品这次没读到，深读时会再试"
            return f"读到 {works} 条作品" if works else "最新一页公开作品"
        if key == "snapshot":
            if errors.get("snapshot"):
                return "粉丝数据这次没取到，按未知处理"
            return (
                f"读到 {snapshot_ok} 项账号资料" if snapshot_ok else "粉丝画像、近期增长和最新作品"
            )
        if key == "quick_portrait":
            if first_ready:
                return "第一版已出，可以先看"
            if errors.get("quick_portrait"):
                return "第一版没整理成功，深读后会再试"
            return f"按已读的 {works} 条作品、{comments} 条评论整理"
        if key == "deepening":
            return f"{works} 条作品 · {comments} 条评论 · {replies} 条回复"
        if key == "media":
            if errors.get("media"):
                return "音画这次没处理成功，不影响其它结论"
            return (
                f"{media_done}/{media_total} 条代表作"
                if media_total
                else "了解才艺、说话方式和画面"
            )
        return job.get("message") or ""

    times = job.get("stage_times") or {}
    steps = []
    for index, (key, title, does, typical) in enumerate(table):
        status = (
            "done"
            if index < at or (stage == "done")
            else "current"
            if index == at and running
            # The job ended (failed / paused) while on this step: say so, not "pending".
            else "stopped"
            if index == at and stage != "done"
            else "pending"
        )
        if key == "quick_portrait" and first_ready:
            status = "done"
        if status != "pending" and any(k == key or k.startswith(key + "_") for k in errors):
            status = "partial" if status == "done" else status
        steps.append(
            {
                "key": key,
                "title": title,
                "does": does,
                "status": status,
                "detail": detail(key),
                "started_at": times.get(key),
                "typical_seconds": typical,
            }
        )
    elapsed = _seconds(job.get("started_at"), None if running else job.get("finished_at"))
    remaining = None
    slower = False
    if running and stage in ORDER:
        # estimated by step. Inside a step the time counts down; once the step runs
        # past its usual length the page says 比平时慢一些 instead of freezing on one number.
        in_step = _seconds(times.get(stage)) if times.get(stage) else 0
        typical = table[at][3]
        slower = (in_step or 0) > typical
        remaining = max(typical - (in_step or 0), 0) + sum(s[3] for s in table[at + 1 :])
    recent = []
    for item in sorted(
        (e for e in evidence if e.get("kind") == "work" and (e.get("text") or "").strip()),
        key=lambda e: str(e.get("sampled_at") or ""),
        reverse=True,
    )[:3]:
        recent.append(_title(item.get("text")))
    return {
        "job_id": job.get("id"),
        "running": running,
        "stage": stage,
        "steps": steps,
        "counts": {
            "works": works,
            "comments": comments,
            "replies": replies,
            "media_done": media_done,
            "media_total": media_total,
        },
        "first_version_ready": first_ready,
        "elapsed_seconds": elapsed,
        # Typical remaining time, not a promise; None once finished.
        "remaining_seconds": remaining,
        # The current step is taking longer than usual (the estimate cannot be trusted).
        "slower_than_usual": slower,
        "recent_works": recent,
        "entries_so_far": sum(
            1
            for e in (persona or {}).get("entries", [])
            if not str(e.get("id", "")).startswith("system-") and e.get("status") != "rejected"
        ),
    }
