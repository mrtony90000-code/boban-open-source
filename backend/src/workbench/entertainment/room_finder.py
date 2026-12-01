"""Find Douyin streamers who are live now. Off by default; there is no built-in list.

Nothing runs in the background: a search only happens when someone opens the list. Every paid
request is counted on disk before it is sent, so the hourly and daily limits also hold after a
restart. If the count cannot be read or saved, nothing is sent.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from uuid import uuid4

from .providers import ProviderError
from .service import ServiceError
from .store import SEC_UID

KEYWORDS = ("唱歌", "舞蹈", "聊天", "才艺")
HOUR, DAY = 3600, 24 * 3600
LIST_SECONDS = 600  # an answer is reused this long
ROOMS_MAX = 6
USAGE_FILE = "room-finder-usage.json"
FAILURES = (ProviderError, TimeoutError, OSError, ValueError)


class LimitReached(Exception):
    pass


def whole(settings, key, default, high):
    value = settings.get(key, default)
    if type(value) is not int or not 0 <= value <= high:
        raise ValueError(f"{key} must be a whole number from 0 to {high}")
    return value


class Budget:
    """At most ``hourly`` requests in any hour and ``daily`` in any 24 hours."""

    def __init__(self, path, hourly, daily, clock=time.time):
        self.path, self.hourly, self.daily, self.clock = path, hourly, daily, clock

    def _used(self):
        if not self.path.exists():
            return []
        used = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(used, list) or any(type(at) not in (int, float) for at in used):
            raise ValueError("room_finder_usage_unreadable")
        oldest = self.clock() - DAY
        return [at for at in used if at > oldest]

    def left(self):
        used, moment = self._used(), self.clock()
        in_hour = sum(at > moment - HOUR for at in used)
        return max(0, min(self.hourly - in_hour, self.daily - len(used)))

    def spend(self, count):
        """Count ``count`` requests now, before any of them is sent."""
        try:
            if self.left() < count:
                raise LimitReached
            used = [*self._used(), *[self.clock()] * count]
            part = self.path.with_name(f".{self.path.name}.{uuid4().hex}")
            part.write_text(json.dumps(used), encoding="utf-8")
            part.replace(self.path)
        except (OSError, ValueError):
            raise ServiceError(
                "room_finder_usage", "找直播间的用量记录没法读写，为避免多花钱，已停止查找。", 503
            ) from None


def anchor_rows(data):
    """Public uid and nickname of each search result."""
    authors = data.get("authors") if isinstance(data, dict) else None
    rows = {}
    for author in authors if isinstance(authors, list) else []:
        values = author.get("attribute_datas") if isinstance(author, dict) else None
        values = values if isinstance(values, dict) else {}
        uid = str(values.get("core_user_id") or "")
        name = re.sub(r"[\x00-\x1f\x7f]", "", str(values.get("nick_name") or "")).strip()[:40]
        if re.fullmatch(r"[1-9][0-9]{0,31}", uid) and name:
            rows.setdefault(uid, {"uid": uid, "nickname": name})
    return list(rows.values())


class RoomFinder:
    def __init__(self, settings, provider, root, clock=time.time):
        self.on = settings.get("room_finder", "off") == "on"
        self.provider, self.clock = provider, clock
        self.lock = asyncio.Lock()
        self.found, self.checked_at, self.cursor = {}, None, 0
        if self.on:
            hourly = whole(settings, "room_finder_hourly_limit", 30, 1000)
            daily = whole(settings, "room_finder_daily_limit", 100, 10000)
            self.budget = Budget(root / USAGE_FILE, hourly, daily, clock)

    def enabled(self):
        return self.on and hasattr(self.provider, "search_anchors")

    async def _paid(self, call, *args):
        self.budget.spend(1)
        return await asyncio.wait_for(call(*args), 30)

    async def _live_now(self, row):
        """(room id, viewers) when this streamer is live, else None. Two requests at most."""
        status = await self._paid(self.provider.live_status_by_uid, row["uid"])
        if status.get("status") != "live" or not status.get("room_id"):
            return None
        account = {"id": "dy-" + row["uid"], "platform": "douyin", "uid": row["uid"]}
        room = await self._paid(self.provider.room_snapshot, account, status["room_id"])
        return None if room.get("ended") else (status["room_id"], room.get("online"))

    async def rooms(self):
        """Streamers found live in the last few minutes, and whether a limit stopped the search."""
        async with self.lock:
            moment, limited = self.clock(), False
            if self.checked_at is None or moment - self.checked_at >= LIST_SECONDS:
                found = {}
                keyword = KEYWORDS[self.cursor % len(KEYWORDS)]
                page = 1 + self.cursor // len(KEYWORDS) % 3
                try:
                    data = await self._paid(self.provider.search_anchors, keyword, page)
                    self.cursor += 1
                    for row in anchor_rows(data)[: 2 * ROOMS_MAX]:
                        try:
                            live = await self._live_now(row)
                        except ServiceError:
                            raise
                        except FAILURES:
                            continue  # this streamer could not be checked; the spend counts
                        if live:
                            found["dy-" + row["uid"]] = {
                                **row, "tag": keyword, "online": live[1], "at": self.clock()
                            }
                        if len(found) == ROOMS_MAX:
                            break
                except LimitReached:
                    limited = True
                except ServiceError:
                    raise
                except FAILURES:
                    raise ServiceError(
                        "room_finder_unavailable", "这次没能找到直播间，请稍后再试。", 502
                    ) from None
                finally:
                    # Also after a failure: reopening the list must not repeat the spend at once.
                    self.found, self.checked_at = found, moment
            moment = self.clock()
            return {
                "rooms": [
                    {
                        "id": key,
                        "nickname": item["nickname"],
                        "tag": item["tag"],
                        "online": item["online"],
                        "online_age_seconds": max(0, int(moment - item["at"])),
                    }
                    for key, item in self.found.items()
                ],
                "target": ROOMS_MAX,
                "limited": limited or self.budget_empty(),
            }

    def budget_empty(self):
        try:
            return self.budget.left() == 0
        except (OSError, ValueError):
            return True

    async def verified(self, key, lookup, lookup_cost):
        """The verified profile of a listed streamer who is still live."""
        row = self.found.get(key)
        if row is None:
            raise ServiceError(
                "trial_room_unknown", "这个直播间已经不在列表里了，请换一个。", 404
            )
        try:
            # All the requests this can take are counted first: never stopped half-way.
            self.budget.spend(2 + lookup_cost)
            status = await asyncio.wait_for(self.provider.live_status_by_uid(row["uid"]), 30)
            if status.get("status") != "live":
                self.found.pop(key, None)
                raise ServiceError(
                    "trial_room_offline", "这位主播刚下播了，换一个试试。", 409
                )
            public = await asyncio.wait_for(self.provider.profile_by_uid(row["uid"]), 30)
            if not SEC_UID.fullmatch(str(public.get("sec_uid") or "")):
                raise ProviderError("profile_identity_unverified")
            profile = await lookup(public["sec_uid"])
            if not profile or profile.get("id") != key or profile.get("uid") != row["uid"]:
                raise ProviderError("profile_identity_mismatch")
            return profile
        except LimitReached:
            raise ServiceError(
                "room_finder_limit", "已达到部署者设置的调用上限，请稍后再试。", 429
            ) from None
        except ServiceError:
            raise
        except FAILURES:
            raise ServiceError(
                "trial_lookup_failed", "暂时没读到这个主播的主页，请换一个或稍后再试。", 502
            ) from None
