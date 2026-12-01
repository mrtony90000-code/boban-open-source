"""The admin console: only with user login, invisible without a session, and fully audited."""

import asyncio
import importlib.util
import re
import socket
import sys
import time
from pathlib import Path

import httpx
import pytest

from workbench.entertainment.api import create_app
from workbench.entertainment.demo import DemoLiveProviders, DemoProviders
from workbench.entertainment.identity import admin_auth, admin_cli

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "backend/src/workbench/entertainment/identity/admin_static"
BASE = "http://127.0.0.1:8899"
ADMIN, USER = "13800000001", "13800000002"

spec = importlib.util.spec_from_file_location("boban_run", ROOT / "scripts" / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    def refuse(*_args, **_kwargs):
        raise AssertionError("outgoing connection attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setenv("BOBAN_SECRET_ROOT", str(tmp_path.resolve() / "secret"))


def make_app(tmp_path, *, login=True):
    settings = dict(run.DEMO_SETTINGS)
    if login:
        legal = tmp_path / "legal"
        legal.mkdir(exist_ok=True)
        for name in run.LEGAL_FILES.values():
            (legal / name).write_text("虚构的测试文字")
        settings.update(
            auth_mode="required", support_contact="演示联系方式", sms_sender="fake"
        )
        run.set_up_auth(settings, False, legal)
    return create_app(
        tmp_path.resolve() / "data", port=8899, settings=settings,
        provider_factory=DemoProviders, live_provider_factory=DemoLiveProviders,
    )


def use(app, scenario):
    async def main():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=BASE,
                headers={"Origin": BASE, "User-Agent": "Mozilla/5.0"},
            ) as client:
                await scenario(client)

    asyncio.run(main())


class Codes:
    """The authenticator app: every code is used once, so each one is for a later step."""

    def __init__(self, secret, monkeypatch):
        self.secret, self.step = secret, int(time.time()) // admin_auth.TOTP_STEP
        monkeypatch.setattr(admin_auth, "now", lambda: self.step * admin_auth.TOTP_STEP + 1)

    def __call__(self):
        self.step += 1
        return admin_auth.totp_at(self.secret, self.step)


async def sign_in(client, app, codes, phone=ADMIN):
    sent = await client.post("/api/admin/auth/sms/send", json={"phone": phone})
    assert sent.status_code == 200, sent.text
    return await client.post(
        "/api/admin/auth/verify",
        json={
            "challenge_id": sent.json()["challenge_id"],
            "phone": phone,
            "code": app.state.identity.sender.last_code("+86" + phone) or "000000",
            "totp": codes(),
        },
    )


async def confirm(client, codes):
    answer = await client.post("/api/admin/confirm-token", json={"totp": codes()})
    assert answer.status_code == 200, answer.text
    return {"X-Admin-Confirm": next(v for v in answer.json().values() if isinstance(v, str))}


def add_user(app):
    """A user who signed in with a phone number."""
    identity = app.state.identity
    user_id = "a" * 32
    values = {
        "user_id": user_id, "status": "active", "created_at": 1, "updated_at": 1,
        "phone_hash": identity.keys.phone_hash("+86" + USER),
        "phone_cipher": identity.keys.encrypt_phone(user_id, "+86" + USER),
        "phone_key_id": identity.keys.key_id, "phone_masked": "138****0002",
    }
    with identity.store.connection(write=True) as conn:
        names, marks = ",".join(values), ",".join("?" * len(values))
        conn.execute(f"INSERT INTO users({names}) VALUES ({marks})", tuple(values.values()))
    return user_id


def test_there_is_no_console_without_user_login(tmp_path):
    async def scenario(client):
        for path in ("/admin", "/admin/admin.js", "/api/admin/me", "/api/admin/users"):
            assert (await client.get(path)).status_code == 404, path
        sent = await client.post("/api/admin/auth/sms/send", json={"phone": ADMIN})
        assert sent.status_code == 404

    use(make_app(tmp_path, login=False), scenario)


def test_nothing_is_readable_without_a_session(tmp_path):
    app = make_app(tmp_path)
    user_id = add_user(app)

    async def scenario(client):
        page = await client.get("/admin")
        assert page.status_code == 200 and "default-src 'self'" in page.headers[
            "content-security-policy"
        ]
        assert page.headers["x-frame-options"] == "DENY" and USER not in page.text
        client.cookies.set("boban_admin", "x" * 43)
        paths = sorted(
            {route.path for route in app.routes if getattr(route, "path", "").startswith("/api/admin/")}
        )
        assert len(paths) > 18
        for path in paths:
            if path in ("/api/admin/auth/sms/send", "/api/admin/auth/verify"):
                continue
            path = re.sub(r"\{[^}]+\}", user_id, path)
            for method in ("GET", "POST", "DELETE"):
                answer = await client.request(method, path, json={})
                assert answer.status_code == 404, (method, path)
                # Not just "138": a random trace id may contain it.
                assert not any(n in answer.text for n in (USER, ADMIN, "138****"))

    use(app, scenario)


def test_sign_in_needs_both_codes_and_tells_nothing_about_the_number(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    made = app.state.admin_auth.create(ADMIN, "super")
    codes = Codes(made["totp_secret"], monkeypatch)

    async def scenario(client):
        wrong = await sign_in(client, app, lambda: "000000")
        assert wrong.status_code == 422 and "set-cookie" not in wrong.headers
        stranger = await client.post("/api/admin/auth/sms/send", json={"phone": "13800000009"})
        assert stranger.status_code == 200 and "challenge_id" in stranger.json()
        assert app.state.identity.sender.last_code("+8613800000009") is None  # nothing was sent

    use(app, scenario)
    assert codes.secret == made["totp_secret"]


def test_personal_data_needs_a_new_code_and_everything_is_audited(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    user_id = add_user(app)
    codes = Codes(app.state.admin_auth.create(ADMIN, "super")["totp_secret"], monkeypatch)

    async def scenario(client):
        signed = await sign_in(client, app, codes)
        assert signed.status_code == 200, signed.text
        cookie = signed.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie

        users = await client.get("/api/admin/users")
        assert "138****0002" in users.text and USER not in users.text
        reveal = f"/api/admin/users/{user_id}/phone/reveal"
        refused = await client.post(reveal, json={"reason": "测试原因"})
        assert refused.status_code in (403, 409, 422, 428) and USER not in refused.text
        token = await confirm(client, codes)
        shown = await client.post(reveal, json={"reason": "测试原因"}, headers=token)
        assert shown.status_code == 200 and shown.json() == {"phone": USER}
        again = await client.post(reveal, json={"reason": "测试原因"}, headers=token)
        assert again.status_code != 200 and USER not in again.text  # one use only

        for path in ("workspaces", "deletions", "usage", "sms/stats"):
            answer = await client.get("/api/admin/" + path)
            assert answer.status_code == 200, (path, answer.text)
        records = await client.get("/api/admin/audit")
        text = records.text
        assert "phone_reveal" in text and "denied" in text and "测试原因" in text
        assert USER not in text and ADMIN not in text
        checked = await client.get("/api/admin/audit/verify")
        assert checked.json()["ok"] is True

        assert (await client.post("/api/admin/auth/logout", json={})).status_code == 200
        assert (await client.get("/api/admin/users")).status_code == 404

    use(app, scenario)


def test_a_support_admin_cannot_use_owner_actions(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    user_id = add_user(app)
    codes = Codes(app.state.admin_auth.create(ADMIN, "support")["totp_secret"], monkeypatch)

    async def scenario(client):
        assert (await sign_in(client, app, codes)).status_code == 200
        for action in ("disable", "phone/reveal"):
            answer = await client.post(
                f"/api/admin/users/{user_id}/{action}", json={"reason": "测试原因"},
                headers=await confirm(client, codes),
            )
            assert answer.status_code == 403 and USER not in answer.text

    use(app, scenario)


def test_the_command_finds_the_key_that_the_app_created(tmp_path, monkeypatch, capsys):
    data = tmp_path.resolve() / "data"
    with pytest.raises(SystemExit):
        admin_cli.main(["--data-root", str(data), "list"])
    data.mkdir()
    with pytest.raises(SystemExit) as stopped:
        admin_cli.main(["--data-root", str(data), "list"])
    assert "USER_LOGIN" in str(stopped.value)

    make_app(tmp_path)
    monkeypatch.setattr(admin_cli.getpass, "getpass", lambda *_args: ADMIN)
    monkeypatch.setattr("builtins.input", lambda *_args: ADMIN)
    monkeypatch.setattr(sys, "stdin", open("/dev/null"))
    admin_cli.main(["--data-root", str(data), "create", "--role", "super"])
    printed = capsys.readouterr().out
    assert "otpauth://" in printed and ADMIN not in printed
    admin_cli.main(["--data-root", str(data), "list"])
    assert ADMIN not in capsys.readouterr().out


def test_the_page_has_no_borrowed_logins_and_every_button_exists():
    page = (STATIC / "admin.html").read_text()
    script = (STATIC / "admin.js").read_text()
    for words in ("login-pool", "trial-pool", "号池", "精选", "ops/overview"):
        assert words not in page + script
    assert "innerHTML" not in script and "<script>" not in page
    ids = set(re.findall(r'id="([^"]+)"', page))
    assert set(re.findall(r'\$\("([^"]+)"\)', script)) <= ids
    views = set(re.findall(r'data-view="([^"]+)"', page))
    assert set(re.findall(r'data-tab="([^"]+)"', page)) == views
