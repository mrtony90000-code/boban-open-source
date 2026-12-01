"""Per-account live statistics accumulated by 播伴 companion sessions (free, no authorization).

Feeds 功能4 (打赏能力、粉丝团占比、活跃时间) and 功能6 (直播粉、阶段). Viewer identities are
kept only as salted hashes, the same way the audience memory stores them.
"""

from collections import Counter

MAX_SESSIONS = 30
# Short test windows do not describe a real live audience.
MIN_SESSION_SECONDS = 600
MAX_VIEWERS = 20000


def empty():
    return {"version": 1, "sessions": [], "viewers": {}}


def record_session(doc, session):
    """Fold one finished session into the account document.

    session: {session_id, started_at, ended_at, online: [values], viewers: {hash: {...}},
              gifts: [{hash, value}], follows: int, chat_hours: {hour: n}}
    """
    doc = {**empty(), **(doc or {})}
    if any(s["session_id"] == session["session_id"] for s in doc["sessions"]):
        return doc
    viewers = dict(doc["viewers"])
    known = set(viewers)
    seen = session.get("viewers") or {}
    returning = sum(1 for h in seen if h in known)
    fanclub_new = 0
    for h, row in seen.items():
        old = viewers.get(h) or {"n": 0, "fc": 0, "g": 0}
        level = int(row.get("fanclub_level") or 0) or (1 if row.get("fanclub_joined") else 0)
        if row.get("fanclub_joined") and not old["fc"]:
            fanclub_new += 1
        viewers[h] = {
            "n": old["n"] + 1,
            "fc": max(old["fc"], level),
            "g": old["g"] + int(row.get("gift_events") or 0),
        }
    if len(viewers) > MAX_VIEWERS:
        keep = sorted(viewers.items(), key=lambda kv: (-kv[1]["n"], -kv[1]["g"]))[:MAX_VIEWERS]
        viewers = dict(keep)
    online = [v for v in session.get("online") or [] if isinstance(v, (int, float))]
    gifts = session.get("gifts") or []
    row = {
        "session_id": session["session_id"],
        "started_at": session.get("started_at"),
        "ended_at": session.get("ended_at"),
        "avg_online": round(sum(online) / len(online), 1) if online else None,
        "peak_online": max(online) if online else None,
        "viewers": len(seen),
        "returning_viewers": returning,
        "fanclub_seen": sum(
            1 for r in seen.values() if r.get("fanclub_level") or r.get("fanclub_joined")
        ),
        "fanclub_new": fanclub_new,
        "gifters": len({g.get("hash") for g in gifts if g.get("hash")}),
        "gift_value": sum(int(g.get("value") or 0) for g in gifts if g.get("value") is not None),
        "gift_events": len(gifts),
        "followers_gained": session.get("follows"),
        "chat_hours": session.get("chat_hours") or {},
    }
    doc["sessions"] = (doc["sessions"] + [row])[-MAX_SESSIONS:]
    doc["viewers"] = viewers
    return doc


def summary(doc):
    """Compact view for persona synthesis and stage judgement; None when nothing recorded."""
    if not doc or not doc.get("sessions"):
        return None
    sessions = doc["sessions"][-10:]
    viewers = doc.get("viewers") or {}
    live_fans = sum(1 for v in viewers.values() if v["n"] >= 2 or v["fc"] > 0 or v["g"] > 0)
    ratios = [s["returning_viewers"] / s["viewers"] for s in sessions if s.get("viewers")]
    hours = Counter()
    for s in sessions:
        hours.update({int(h): n for h, n in (s.get("chat_hours") or {}).items()})
    total = sum(hours.values())
    return {
        "sessions": sessions,
        "live_fans": live_fans,
        "returning_ratio": round(sum(ratios) / len(ratios), 2) if ratios else None,
        "fanclub_members": sum(1 for v in viewers.values() if v["fc"] > 0),
        "active_time": [
            {"name": f"{h:02d}:00-{(h + 1) % 24:02d}:00", "share": n / total}
            for h, n in hours.most_common(3)
        ]
        if total
        else [],
    }
