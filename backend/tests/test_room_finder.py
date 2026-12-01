"""Finding live rooms: off by default, only on request, and never above the limits."""

import asyncio
import importlib.util
import json
import socket
from pathlib import Path

import httpx
import pytest

from workbench.entertainment.api import create_app
from workbench.entertainment.demo import DemoLiveProviders, DemoProviders
from workbench.entertainment.room_finder import (
    DAY,
    HOUR,
    KEYWORDS,
    USAGE_FILE,
    Budget,
    LimitReached,
    RoomFinder,
    anchor_rows,
)
from workbench.entertainment.service import ServiceError
from workbench.entertainment.tikhub_live import ENDPOINTS, TikHubLiveProviders
from workbench.entertainment.workspace_reset import bind_lease, capture_lease

ROOT = Path(__file__).resolve().parents[2]
BASE = "http://127.0.0.1:8899"
API = "/api/entertainment"

spec = importlib.util.spec_from_file_location("boban_run", ROOT / "scripts" / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


@pytest.fixture(autouse=True)
def no_outgoing_connections(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("outgoing connection attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


class Source:
    """Invented search results: even uids are live."""

    def __init__(self, count=20):
        self.calls, self.offline, self.fail, self.count = [], set(), None, count

    def _call(self, name):
        self.calls.append(name)
        if self.fail == name:
            raise OSError("invented failure")

    async def search_anchors(self, keyword, page):
        self._call("search")
        return {
            "authors": [
                {"attribute_datas": {"core_user_id": str(1000 + i), "nick_name": f"演示主播{i}"}}
                for i in range(self.count)
            ]
        }

    async def live_status_by_uid(self, uid):
        self._call("status")
        live = int(uid) % 2 == 0 and uid not in self.offline
        return {"status": "live" if live else "offline", "room_id": "50000" + uid if live else None}

    async def room_snapshot(self, account, room_id):
        self._call("room")
        return {"online": 12, "ended": False}

    async def profile_by_uid(self, uid):
        self._call("profile")
        return {"uid": uid, "sec_uid": "MS4wLjABAAAA" + "x" * 20 + uid}


def finder(tmp_path, source, clock, **limits):
    settings = {"room_finder": "on"}
    settings.update({f"room_finder_{name}_limit": value for name, value in limits.items()})
    return RoomFinder(settings, source, tmp_path, clock)


# -- switched off ---------------------------------------------------------


def test_it_needs_its_own_switch_and_live_rooms():
    key = {"TIKHUB_API_KEY": "k"}
    assert run.auto_settings({})["room_finder"] == "off"
    assert run.auto_settings({**key, "LIVE_CONNECTOR": "on"})["room_finder"] == "off"
    assert run.auto_settings({**key, "ROOM_FINDER": "on"})["room_finder"] == "off"
    both = {**key, "LIVE_CONNECTOR": "on", "ROOM_FINDER": "on"}
    on = run.auto_settings(both)
    assert on["room_finder"] == "on"
    assert (on["room_finder_hourly_limit"], on["room_finder_daily_limit"]) == (30, 100)
    for bad in ("", "-1", "many", "1.5", "²"):
        with pytest.raises(SystemExit):
            run.auto_settings({**both, "ROOM_FINDER_DAILY_LIMIT": bad})
    assert "room_finder" not in run.DEMO_SETTINGS


def test_off_or_without_a_search_source_nothing_is_called(tmp_path):
    source = Source()
    assert RoomFinder({}, source, tmp_path).enabled() is False
    assert RoomFinder({"room_finder": True}, source, tmp_path).enabled() is False
    assert RoomFinder({"room_finder": "on"}, object(), tmp_path).enabled() is False
    for bad in (-1, 1.5, True, "30", 10**9):
        with pytest.raises(ValueError):
            finder(tmp_path, source, Clock(), hourly=bad)

    async def main():
        app = create_app(
            tmp_path.resolve(), port=8899,
            settings={**run.DEMO_SETTINGS, "room_finder": "on"},
            provider_factory=DemoProviders, live_provider_factory=DemoLiveProviders,
        )
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url=BASE, headers={"Origin": BASE}
            ) as client:
                session = await client.get(f"{API}/session")
                assert session.json()["features"]["onboarding_trial_enabled"] is False
                client.headers["X-Workspace-Epoch"] = session.headers["X-Workspace-Epoch"]
                assert (await client.get(f"{API}/trial/rooms")).status_code == 404
                start = await client.post(f"{API}/trial/start", json={"room_id": "dy-1000"})
                lookup = await client.post(f"{API}/trial/lookup", json={"query": "demo"})
                assert (start.status_code, lookup.status_code) == (404, 404)

    asyncio.run(main())
    assert source.calls == [] and not list(tmp_path.rglob(USAGE_FILE))


def test_there_is_no_built_in_list():
    assert KEYWORDS == ("唱歌", "舞蹈", "聊天", "才艺")
    assert ENDPOINTS["dy_anchor_search"] == "/api/v1/douyin/xingtu_v2/search_anchor"
    assert hasattr(TikHubLiveProviders, "search_anchors")
    assert not hasattr(DemoLiveProviders, "search_anchors")


# -- limits ---------------------------------------------------------------


def test_limits_cover_any_hour_and_any_day_and_survive_a_restart(tmp_path):
    clock, path = Clock(), tmp_path / USAGE_FILE
    budget = Budget(path, 3, 5, clock)
    budget.spend(3)
    with pytest.raises(LimitReached):
        budget.spend(1)
    assert Budget(path, 3, 5, clock).left() == 0  # a restart does not reset the count
    clock.now += HOUR + 1
    with pytest.raises(LimitReached):
        budget.spend(3)  # only two are left today: nothing is counted half-way
    budget.spend(2)
    clock.now += HOUR + 1
    assert budget.left() == 0
    clock.now += DAY
    assert budget.left() == 3


def test_requests_never_exceed_the_limit(tmp_path):
    for limit in range(0, 12):
        folder, source, clock = tmp_path / str(limit), Source(), Clock()
        folder.mkdir()
        one = finder(folder, source, clock, hourly=limit, daily=100)
        for _ in range(4):
            result = asyncio.run(one.rooms())
            clock.now += 601
        assert len(source.calls) <= limit
        assert result["limited"] is True


def test_an_unreadable_count_stops_every_request(tmp_path):
    for content in ("broken", "{}", '["text"]', "[true]"):
        (tmp_path / USAGE_FILE).write_text(content)
        source = Source()
        with pytest.raises(ServiceError) as error:
            asyncio.run(finder(tmp_path, source, Clock()).rooms())
        assert error.value.code == "room_finder_usage" and source.calls == []


def test_the_list_is_shared_and_a_failure_is_not_repeated_at_once(tmp_path):
    source, clock = Source(), Clock()
    one = finder(tmp_path, source, clock, hourly=1000, daily=1000)

    async def together():
        return await asyncio.gather(*(one.rooms() for _ in range(5)))

    answers = asyncio.run(together())
    assert all(len(answer["rooms"]) == 6 for answer in answers)
    assert source.calls.count("search") == 1 and len(source.calls) <= 25
    assert len(json.loads((tmp_path / USAGE_FILE).read_text())) == len(source.calls)

    clock.now += 601
    source.calls, source.fail = [], "search"
    with pytest.raises(ServiceError):
        asyncio.run(one.rooms())
    assert asyncio.run(one.rooms())["rooms"] == []
    assert source.calls == ["search"]


# -- picking a room -------------------------------------------------------


def test_picking_checks_again_and_counts_every_request_first(tmp_path):
    source, clock = Source(count=1), Clock()
    one = finder(tmp_path, source, clock, hourly=7, daily=100)
    asyncio.run(one.rooms())
    assert source.calls == ["search", "status", "room"]

    async def lookup(sec_uid):
        assert sec_uid.startswith("MS4w")
        return {"id": "dy-1000", "uid": "1000"}

    def pick(key):
        return asyncio.run(one.verified(key, lookup, 2))

    with pytest.raises(ServiceError) as error:
        pick("dy-999")
    assert error.value.status == 404 and len(source.calls) == 3
    assert pick("dy-1000")["uid"] == "1000"
    assert source.calls[3:] == ["status", "profile"] and one.budget.left() == 0
    with pytest.raises(ServiceError) as error:
        pick("dy-1000")
    assert error.value.status == 429 and len(source.calls) == 5

    clock.now += HOUR + 1
    source.offline.add("1000")
    with pytest.raises(ServiceError) as error:
        pick("dy-1000")
    assert error.value.code == "trial_room_offline"


def test_another_account_is_refused(tmp_path):
    one = finder(tmp_path, Source(), Clock(), hourly=100, daily=100)
    asyncio.run(one.rooms())

    async def someone_else(_sec_uid):
        return {"id": "dy-1", "uid": "1"}

    with pytest.raises(ServiceError) as error:
        asyncio.run(one.verified("dy-1000", someone_else, 2))
    assert error.value.code == "trial_lookup_failed"


def test_only_one_found_account_is_kept_and_no_analysis_starts(tmp_path):
    async def main():
        app = create_app(
            tmp_path.resolve(), port=8899,
            settings={**run.DEMO_SETTINGS, "room_finder": "on"},
            provider_factory=DemoProviders, live_provider_factory=DemoLiveProviders,
        )
        trial = app.state.trial
        trial.finder.provider = Source()
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url=BASE, headers={"Origin": BASE}
            ) as client:
                session = await client.get(f"{API}/session")
                assert session.json()["features"]["onboarding_trial_enabled"] is True
                client.headers["X-Workspace-Epoch"] = session.headers["X-Workspace-Epoch"]
                assert len((await client.get(f"{API}/trial/rooms")).json()["rooms"]) == 6
                picked = []
                for query in ("甲", "乙"):
                    found = await client.post(
                        f"{API}/resolve", json={"platform": "douyin", "query": query}
                    )
                    body = {
                        "candidate_id": found.json()["candidates"][0]["id"],
                        "confirmed": True,
                        "platform": "douyin",
                        "trial": True,
                    }
                    answer = await client.post(f"{API}/confirm", json=body)
                    assert answer.status_code == 200, answer.text
                    assert answer.json()["account_source"] == "system_pick"
                    picked.append(answer.json()["id"])
                workspace = (await client.get(f"{API}/workspace")).json()
                assert [account["id"] for account in workspace["accounts"]] == picked[1:]
                assert app.state.service.tasks == {}

                store = app.state.store
                with store.connection() as db:
                    owner = db.execute(
                        "SELECT owner FROM documents WHERE kind='account' AND id=?", (picked[0],)
                    ).fetchone()[0]
                with bind_lease(capture_lease(store, owner)):
                    replaced = store.get(owner, "account", picked[0])
                    assert replaced["replaced_at"]
                    old = "2000-01-01T00:00:00+00:00"
                    store.put(owner, "account", picked[0], {**replaced, "replaced_at": old})
                assert (await client.get(f"{API}/trial/rooms")).status_code == 200
                with app.state.store.connection() as db:
                    left = db.execute("SELECT id FROM documents WHERE kind='account'").fetchall()
                assert [row[0] for row in left] == picked[1:]

    asyncio.run(main())


def test_search_results_are_cleaned():
    rows = [
        {"attribute_datas": {"core_user_id": "12", "nick_name": " 演示\n主播 "}},
        {"attribute_datas": {"core_user_id": "12", "nick_name": "重复"}},
        {"attribute_datas": {"core_user_id": "1/2", "nick_name": "坏编号"}},
        {"attribute_datas": {"core_user_id": "13", "nick_name": ""}},
        {"attribute_datas": None},
        None,
    ]
    assert anchor_rows({"authors": rows}) == [{"uid": "12", "nickname": "演示主播"}]
    for value in (None, [], {}, {"authors": "text"}):
        assert anchor_rows(value) == []
