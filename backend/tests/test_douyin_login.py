"""Douyin login: off by default, own account and own room only, and the login never leaks."""

import asyncio
import importlib.util
import json
import socket
import stat
import zipfile
from pathlib import Path

import httpx
import pytest

from workbench.entertainment.api import create_app
from workbench.entertainment.creator_data_provider import CreatorDataProvider
from workbench.entertainment.demo import DemoLiveProviders, DemoProviders
from workbench.entertainment.live_gift_auth import OwnerGiftAuth, login_cookie_header
from workbench.entertainment.live_login import check_login, login_choice
from workbench.entertainment.platform_connection_extension import (
    FILES,
    build_extension,
    extension_id,
    load_extension,
    make_public_key,
    prepare_login,
)
from workbench.entertainment.platform_connection_models import (
    CONSENT_VERSION,
    EXTENSION_VERSION,
    INGEST_PATH,
    PROTOCOL,
    SCOPE_VERSION,
    ConnectionError,
)
from workbench.entertainment.workspace_archive import copy_owner_rows
from workbench.entertainment.workspace_reset import bind_lease, capture_lease

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "extensions" / "boban-douyin"
BASE = "http://127.0.0.1:8899"
API = "/api/entertainment"
SECRET = "invented-session-value"
COOKIE = f"sessionid={SECRET}; ttwid=invented-visitor; analytics=invented-tracking"
ROOM = {
    "platform": "douyin",
    "status": "live",
    "identity_verified": True,
    "identity_source": "uid_live_status_and_room_owner",
    "room_id": "1000000",
}

spec = importlib.util.spec_from_file_location("boban_run", ROOT / "scripts" / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


@pytest.fixture(autouse=True)
def no_outgoing_connections(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("outgoing connection attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


class Identity:
    """Stands in for Douyin's "who is logged in" request."""

    configured = True

    def __init__(self):
        self.uid, self.seen, self.error = None, [], None

    async def resolve(self, cookie, lease):
        self.seen.append(cookie)
        if self.error:
            raise ConnectionError(self.error, 409)
        return {"uid": self.uid}


class Site:
    """One running installation with a demo account and the login feature switched on."""

    def __init__(self, tmp_path, *, on=True):
        tmp_path = tmp_path.resolve()
        self.data, self.identity = tmp_path / "data", Identity()
        self.settings = dict(run.DEMO_SETTINGS)
        if on:
            self.settings["douyin_login"] = "on"
            prepare_login(
                self.settings, origin=BASE, source=TEMPLATE,
                target=tmp_path / "extension", secret_root=tmp_path / "secret",
            )
        self.app = create_app(
            self.data, port=8899, settings=self.settings, connection_identity=self.identity,
            provider_factory=DemoProviders, live_provider_factory=DemoLiveProviders,
        )
        self.service = self.app.state.service
        self.connections = self.service.connections

    async def __aenter__(self):
        self.lifespan = self.app.router.lifespan_context(self.app)
        await self.lifespan.__aenter__()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url=BASE, headers={"Origin": BASE}
        )
        first = await self.client.get(f"{API}/session")
        self.client.headers["X-Workspace-Epoch"] = first.headers["X-Workspace-Epoch"]
        found = await self.client.post(
            f"{API}/resolve", json={"platform": "douyin", "query": "小测试"}
        )
        chosen = {"candidate_id": found.json()["candidates"][0]["id"], "confirmed": True}
        self.account_id = (await self.client.post(f"{API}/confirm", json=chosen)).json()["id"]
        with self.app.state.store.connection() as db:
            self.owner, payload = db.execute(
                "SELECT owner,payload FROM documents WHERE kind='account' AND id=?",
                (self.account_id,),
            ).fetchone()
        self.account = json.loads(payload)
        self.identity.uid = self.account["uid"]
        self.url = f"{API}/accounts/{self.account_id}/connections/douyin"
        return self

    async def __aexit__(self, *error):
        await self.client.aclose()
        await self.lifespan.__aexit__(*error)

    def lease(self):
        return bind_lease(capture_lease(self.app.state.store, self.owner))

    async def view(self):
        return (await self.client.get(self.url)).json()

    async def start(self):
        view = await self.view()
        fence = view["connection"]["fence_revision"] if view["connection"]["id"] else None
        created = await self.client.post(
            self.url + "/attempts",
            json={
                "expected_account_revision": view["account"]["revision"],
                "expected_fence_revision": fence,
                "extension_version": EXTENSION_VERSION,
            },
        )
        assert created.status_code == 200, created.text
        return created.json()["submission"]

    async def upload(self, ticket, **changes):
        body = {
            "protocol": PROTOCOL,
            "extension_version": EXTENSION_VERSION,
            "scope_version": SCOPE_VERSION,
            "consent_version": CONSENT_VERSION,
            "attempt_id": ticket["attempt_id"],
            "capability": ticket["capability"],
            "preview": {
                "nickname": "演示", "handle": self.account.get("handle"), "profile_url": None
            },
            "cookie": COOKIE,
            **changes.pop("body", {}),
        }
        headers = {
            "Origin": "chrome-extension://" + self.connections.extension.extension_id,
            "Content-Type": "application/json",
            **changes,
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url=BASE
        ) as extension:
            return await extension.post(
                INGEST_PATH, content=json.dumps(body).encode(), headers=headers
            )

    async def connect(self):
        ticket = await self.start()
        response = await self.upload(ticket)
        assert response.status_code == 202, response.text
        for _ in range(200):
            view = await self.view()
            if view["attempt"]["state"] != "validating":
                return ticket, view
            await asyncio.sleep(0.01)
        raise AssertionError("verification did not finish")

    async def disconnect(self):
        current = (await self.view())["connection"]
        return await self.client.post(
            self.url + "/disconnect",
            json={
                "expected_connection_id": current["id"],
                "expected_fence_revision": current["fence_revision"],
                "expected_credential_revision": current["credential_revision"],
            },
        )


def use(tmp_path, scenario, **options):
    async def main():
        async with Site(tmp_path, **options) as site:
            await scenario(site)

    asyncio.run(main())


# -- switched off ---------------------------------------------------------


def test_only_the_word_on_enables_login(tmp_path, monkeypatch):
    assert run.auto_settings({})["douyin_login"] == "off"
    assert run.auto_settings({"TIKHUB_API_KEY": "k"})["douyin_login"] == "off"
    for value in ("", "true", "1", "your-choice"):
        assert run.auto_settings({"DOUYIN_LOGIN": value})["douyin_login"] == "off"
    assert run.auto_settings({"DOUYIN_LOGIN": "on"})["douyin_login"] == "on"
    assert "douyin_login" not in run.DEMO_SETTINGS
    monkeypatch.setenv("BOBAN_SECRET_ROOT", str(tmp_path / "secret"))
    run.set_up_login({"douyin_login": "off"}, BASE)
    run.set_up_login({}, BASE)
    assert not (tmp_path / "secret").exists()
    with pytest.raises(SystemExit):
        run.set_up_login({"douyin_login": True}, BASE)


def test_everything_is_refused_while_login_is_off(tmp_path):
    async def scenario(site):
        view = await site.view()
        assert view["enabled"] is False and view["can_start"] is False
        assert site.connections.crypto is None and site.connections.extension is None
        refused = await site.client.post(
            site.url + "/attempts",
            json={"expected_account_revision": 1, "expected_fence_revision": None},
        )
        assert refused.status_code == 409
        assert (await site.client.post(INGEST_PATH, json={})).status_code == 409
        package = await site.client.get(f"/connection-assistant/boban-douyin-{EXTENSION_VERSION}.zip")
        assert package.status_code == 404
        with site.lease():
            assert login_choice(site.service, site.settings, site.owner, site.account_id) is None

    use(tmp_path, scenario, on=False)


# -- the extension --------------------------------------------------------


def test_the_repository_only_holds_a_placeholder_extension():
    manifest = json.loads((TEMPLATE / "manifest.json").read_text())
    assert manifest["key"] == "your-extension-public-key"
    assert manifest["permissions"] == ["cookies"]
    assert manifest["host_permissions"] == [
        "https://creator.douyin.com/*", "https://douyin.com/*", "https://your-domain.example/*",
    ]
    constants = (TEMPLATE / "constants.js").read_text()
    assert "your-extension-id" in constants and CONSENT_VERSION in constants
    assert PROTOCOL in constants and SCOPE_VERSION in constants
    assert not list(ROOT.joinpath("extensions").rglob("*.zip"))


def test_each_installation_gets_its_own_extension(tmp_path):
    first, second = make_public_key(), make_public_key()
    assert extension_id(first) != extension_id(second)
    built = build_extension(TEMPLATE, tmp_path, origin=BASE, public_key=first)
    with zipfile.ZipFile(built.package) as archive:
        assert sorted(archive.namelist()) == sorted("boban-douyin/" + name for name in FILES)
        text = "".join(archive.read(name).decode() for name in archive.namelist())
        manifest = json.loads(archive.read("boban-douyin/manifest.json"))
    assert "your-domain.example" not in text and "your-extension" not in text
    assert BASE + INGEST_PATH in text and built.extension_id in text
    assert manifest["externally_connectable"]["matches"] == [
        "http://127.0.0.1/*", "http://localhost/*",
    ]
    public = build_extension(
        TEMPLATE, tmp_path / "public", origin="https://boban.example.org", public_key=first
    )
    with zipfile.ZipFile(public.package) as archive:
        manifest = json.loads(archive.read("boban-douyin/manifest.json"))
    assert manifest["externally_connectable"]["matches"] == ["https://boban.example.org/*"]


def test_unsafe_addresses_and_changed_packages_are_refused(tmp_path):
    key = make_public_key()
    for origin in (
        "http://example.org", "http://192.0.2.1:8899", "https://a@example.org",
        "https://example.org/path", "https://your-domain.example",
    ):
        with pytest.raises(ValueError):
            build_extension(TEMPLATE, tmp_path, origin=origin, public_key=key)
    built = build_extension(TEMPLATE, tmp_path, origin=BASE, public_key=key)
    with pytest.raises(ConnectionError):
        load_extension(tmp_path, "https://example.org")
    built.package.write_bytes(b"changed")
    assert built.verified_package() is None
    with pytest.raises(ConnectionError):
        load_extension(tmp_path, BASE)


def test_the_key_is_private_kept_and_outside_the_data_folder(tmp_path):
    tmp_path = tmp_path.resolve()
    settings = {}
    options = dict(
        origin=BASE, source=TEMPLATE, target=tmp_path / "ext", secret_root=tmp_path / "secret"
    )
    first = prepare_login(settings, **options)
    path = Path(settings["douyin_connection_key_path"])
    key = path.read_bytes()
    assert len(key) == 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert prepare_login({}, **options).extension_id == first.extension_id
    assert path.read_bytes() == key
    settings["douyin_login"] = "on"
    with pytest.raises(ConnectionError):  # the data folder would hold its own key
        create_app(tmp_path, port=8899, settings={**run.DEMO_SETTINGS, **settings})


# -- connecting -----------------------------------------------------------


def test_connect_check_use_and_disconnect(tmp_path, caplog):
    async def scenario(site):
        package = await site.client.get((await site.view())["installation"]["download_url"])
        assert package.status_code == 200 and package.content[:2] == b"PK"

        ticket, view = await site.connect()
        assert view["connection"]["state"] == "connected", view
        assert view["connection"]["creator_data"]["consent_version"] == CONSENT_VERSION
        assert site.identity.seen == [COOKIE]
        assert SECRET not in json.dumps(view)
        assert (await site.upload(ticket)).status_code in (409, 410)  # one use only

        current = view["connection"]
        checked = await site.client.post(
            site.url + "/check",
            json={
                "expected_connection_id": current["id"],
                "expected_fence_revision": current["fence_revision"],
                "expected_credential_revision": current["credential_revision"],
            },
        )
        assert checked.status_code == 200 and checked.json()["valid"] is True

        with site.lease():
            uid = login_choice(site.service, site.settings, site.owner, site.account_id)
            assert uid == site.account["uid"]
            auth = OwnerGiftAuth(site.connections, site.owner, site.account_id, uid)
            header, reason = auth.header_for({**ROOM, "account_uid": uid})
            assert reason is None and f"sessionid={SECRET}" in header
            assert "analytics" not in header and SECRET not in repr(auth)
            for other in (
                {**ROOM, "account_uid": "999999"},
                {**ROOM, "account_uid": uid, "identity_verified": False},
                {**ROOM, "account_uid": uid, "identity_source": "link"},
                {**ROOM, "account_uid": uid, "platform": "kuaishou"},
            ):
                assert auth.header_for(other) == (None, "room_not_owner")

        site.connections.disconnect_listeners.append(lambda *_: auth.revoke())
        assert (await site.disconnect()).json()["connection"]["state"] == "disconnected"
        with site.lease():
            assert auth.header_for({**ROOM, "account_uid": uid}) == (None, "owner_disconnected")
            assert login_choice(site.service, site.settings, site.owner, site.account_id) is None
        with site.app.state.store.connection() as db:
            row = db.execute("SELECT key_id,aead_nonce,ciphertext FROM platform_connections")
            assert tuple(row.fetchone()) == (None, None, None)

    with caplog.at_level("DEBUG"):
        use(tmp_path, scenario)
    assert SECRET not in caplog.text
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes(), path


def test_another_account_is_never_saved(tmp_path):
    async def scenario(site):
        site.identity.uid = "999999"
        _ticket, view = await site.connect()
        assert view["attempt"]["result_code"] == "connection_identity_mismatch"
        assert view["connection"]["state"] == "not_connected"
        with site.app.state.store.connection() as db:
            assert db.execute("SELECT ciphertext FROM platform_connections").fetchone()[0] is None

    use(tmp_path, scenario)


def test_only_this_extension_with_the_current_consent_can_upload(tmp_path):
    async def scenario(site):
        ticket = await site.start()
        for changes in (
            {"Origin": "chrome-extension://" + "a" * 32},
            {"Origin": BASE},
            {"Origin": "https://example.org"},
            {"Host": "example.org"},
        ):
            assert (await site.upload(ticket, **changes)).status_code == 403, changes
        for body in ({"consent_version": "older-text"}, {"cookie": "bad\r\nvalue=1"}, {"extra": 1}):
            refused = await site.upload(ticket, body=body)
            assert refused.status_code == 400 and SECRET not in refused.text
        assert site.identity.seen == []

    use(tmp_path, scenario)


def test_a_login_saved_under_another_consent_text_is_never_used(tmp_path):
    async def scenario(site):
        await site.connect()
        provider = CreatorDataProvider(site.service)
        with site.lease():
            assert provider.connected(site.owner, site.account_id) is True
            for version in ("older-text", None):
                with site.app.state.store.connection(True) as db:
                    db.execute(
                        "UPDATE platform_connections SET credential_consent_version=?", (version,)
                    )
                assert provider.connected(site.owner, site.account_id) is False
                assert provider.available(site.owner, site.account_id) is None
                choice = login_choice(site.service, site.settings, site.owner, site.account_id)
                assert choice is None

    use(tmp_path, scenario)


def test_creator_data_sends_the_login_only_in_the_tikhub_body(tmp_path):
    async def scenario(site):
        requests = []

        def answer(request):
            requests.append(request)
            return httpx.Response(
                200, json={"data": {"series": [{"startTime": 1, "watchCnt": 20}], "raw": COOKIE}}
            )

        provider = CreatorDataProvider(
            site.service, transport=httpx.MockTransport(answer), key_loader=lambda: "invented-key"
        )
        with site.lease():
            assert await provider.refresh(site.owner, site.account_id) is None
        assert requests == []  # not connected: nothing is sent
        await site.connect()
        with site.lease():
            saved = await provider.refresh(site.owner, site.account_id, ["1"])
        assert saved["sessions"][0]["viewers"] == 20
        assert SECRET not in json.dumps(saved)
        for request in requests:
            assert request.url.host == "api.tikhub.io" and request.url.scheme == "https"
            assert SECRET not in str(request.url) and SECRET not in str(request.headers)
            assert json.loads(request.content)["cookie"] == COOKIE
        count = len(requests)
        await site.disconnect()
        with site.lease():
            assert await provider.refresh(site.owner, site.account_id) is None
        assert len(requests) == count and count >= 3

    use(tmp_path, scenario)


def test_an_expired_login_is_deleted_after_two_answers(tmp_path):
    async def scenario(site):
        await site.connect()
        with site.lease():
            auth = OwnerGiftAuth(
                site.connections, site.owner, site.account_id, site.account["uid"]
            )
            store = site.app.state.store
            assert await check_login(auth, site.connections, store) == "valid"
            site.identity.error = "connection_session_expired"
            assert await check_login(auth, site.connections, store) is None
            assert await check_login(auth, site.connections, store) == "expired"
            room = {**ROOM, "account_uid": site.account["uid"]}
            assert auth.header_for(room) == (None, "login_expired")
        assert (await site.view())["connection"]["state"] == "reconnect_required"
        with site.app.state.store.connection() as db:
            assert db.execute("SELECT ciphertext FROM platform_connections").fetchone()[0] is None

    use(tmp_path, scenario)


@pytest.mark.parametrize("whole_workspace", [False, True])
def test_removing_the_account_or_workspace_keeps_no_copy_of_the_login(tmp_path, whole_workspace):
    async def scenario(site):
        await site.connect()
        store = site.app.state.store
        with store.connection() as db:
            saved = db.execute("SELECT ciphertext FROM platform_connections").fetchone()[0]
        assert saved
        if whole_workspace:
            with store.connection(True) as db:
                copy_owner_rows(db, site.owner, "reset-test", ["platform_connections"])
        else:
            url = f"{API}/accounts/{site.account_id}/remove"
            removed = await site.client.post(url, json={})
            assert removed.status_code == 200, removed.text
        with store.connection() as db:
            archived = db.execute(
                "SELECT key_id,aead_nonce,ciphertext FROM workspace_archive_platform_connections"
            ).fetchall()
            live = db.execute("SELECT count(*) FROM platform_connections").fetchone()[0]
        assert [tuple(row) for row in archived] == [(None, None, None)]
        assert live == (1 if whole_workspace else 0)

    use(tmp_path, scenario)


def test_only_known_login_cookies_are_forwarded():
    assert login_cookie_header("ttwid=visitor; other=1") is None
    header = login_cookie_header("sessionid=a; other=1; sid_tt=b\r\nX: 1; uid_tt=c")
    assert header == "sessionid=a; uid_tt=c"


def test_the_consent_page_names_every_recipient_and_risk():
    page = (TEMPLATE / "confirm.html").read_text()
    for words in ("TikHub", "AI 服务", "本人直播间", "不是抖音官方授权", "无法撤回", "账号受限"):
        assert words in page, words
