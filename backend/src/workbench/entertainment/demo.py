"""Demo data source: everything here is invented. It makes no network request.

It is also the reference for writing a connector: same methods, same shapes.
"""

import asyncio
import hashlib

from .live_providers import LiveProviders, LiveStopped, stamp, until_stopped
from .providers import ProviderError, Providers

VIEWERS = ("演示观众甲", "演示观众乙", "演示观众丙", "演示观众丁")
SCRIPT = (
    ("enter", 0, ""),
    ("chat", 0, "主播晚上好，今天唱什么歌？"),
    ("enter", 1, ""),
    ("chat", 1, "第一次来，这里平时几点开播？"),
    ("like", 2, "收到点赞"),
    ("chat", 2, "刚才那首很好听"),
    ("chat", 3, "今天上班好累，来听会儿歌"),
    ("chat", 0, "能聊聊你为什么开始唱歌吗？"),
)


def demo_uid(query):
    """A stable made-up numeric id for whatever the user typed."""
    digest = hashlib.sha256(query.strip().encode()).hexdigest()
    return "9" + str(int(digest[:12], 16) % 10**9).zfill(9)


class DemoProviders(Providers):
    async def resolve(self, owner, platform, query):
        self.workspace_lease(owner)
        platform = platform or "douyin"
        uid = demo_uid(query)
        return [
            self.store.put(
                owner,
                "candidate",
                f"demo-{uid}",
                {
                    "id": f"demo-{uid}",
                    "platform": platform,
                    "uid": uid,
                    "sec_uid": f"demo-{uid}",
                    "handle": f"demo_{uid[-4:]}",
                    "nickname": f"演示主播（{query.strip()[:12]}）",
                    "bio": "这是虚构的演示账号，不对应任何真实主播。",
                    "avatar_url": None,
                    "followers": 1200,
                    "works_count": 0,
                },
            )
        ]

    async def public(self, owner, operation, query):
        raise ProviderError("public_not_connected")


class DemoLiveProviders(LiveProviders):
    interval = 4.0

    async def resolve(self, account):
        return {
            "platform": account["platform"],
            "account_uid": account["uid"],
            "room_id": "demo-room-" + account["id"],
            "status": "live",
            "nickname": account.get("nickname") or "演示主播",
            "title": "演示直播间（虚构内容）",
            "public_url": None,
        }

    async def capture(self, room, stop, media_dir):
        yield {"kind": "connection", "branch": "media", "status": "unavailable",
               "message": "演示模式没有直播画面和声音。"}
        await stop.wait()

    async def events(self, room, stop):
        yield {"kind": "connection", "branch": "events", "status": "connected"}
        index = 0
        while not stop.is_set():
            kind, viewer, text = SCRIPT[index % len(SCRIPT)]
            yield {
                "kind": kind,
                "source": "demo",
                "source_id": f"demo-{index}",
                "source_time": stamp(),
                "text": text,
                "nickname": VIEWERS[viewer],
                "user_id": f"demo-viewer-{viewer}",
            }
            index += 1
            try:
                await until_stopped(asyncio.sleep(self.interval), stop)
            except LiveStopped:
                return
