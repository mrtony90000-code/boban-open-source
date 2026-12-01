"""TikHub client: fixed endpoints, no cookies, key only in the header, bounded retries, cache.

Every response here is invented; nothing leaves this machine.
"""

import asyncio
import contextlib
import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from workbench.entertainment import tikhub
from workbench.entertainment.api import create_app
from workbench.entertainment.providers import ProviderError
from workbench.entertainment.tikhub import ENDPOINTS, TikHubProviders
from workbench.entertainment.workspace_reset import bind_lease, capture_lease

ROOT = Path(__file__).resolve().parents[2]
KEY = "example-key-not-real"
SEC = "MS4wExampleExampleExample"
ON = {"external_public_enabled": True, "data_provider": "tikhub"}

spec = importlib.util.spec_from_file_location("boban_run_tikhub", ROOT / "scripts" / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


def ok(data):
    return httpx.Response(200, json={"code": 200, "data": data})


def douyin_profile(sec=SEC):
    return ok({"user": {"uid": "1000001", "sec_uid": sec, "nickname": "示例主播", "unique_id": "demo_1"}})


@contextlib.asynccontextmanager
async def provider_for(tmp_path, monkeypatch, answer, settings=None, key=KEY, page=False):
    """A provider inside a real workspace, answering from ``answer(request)``.

    ``page``: the test uses page requests, which take the workspace lease themselves."""
    if key is None:
        monkeypatch.delenv("TIKHUB_API_KEY", raising=False)
        monkeypatch.setenv("BOBAN_SECRET_ROOT", str(tmp_path.resolve() / "no-secrets"))
    else:
        monkeypatch.setenv("TIKHUB_API_KEY", key)
    sent = []

    def handler(request):
        sent.append(request)
        return answer(request)

    monkeypatch.setattr(TikHubProviders, "http_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(TikHubProviders, "retry_pause", 0)
    app = create_app(
        (tmp_path / "data").resolve(), port=8899, settings=dict(settings or ON),
        provider_factory=TikHubProviders,
    )
    base = "http://127.0.0.1:8899"
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=base, headers={"Origin": base}
    ) as client:
        response = await client.get("/api/entertainment/session")
        assert response.status_code == 200
        with app.state.store.connection() as db:
            owner = db.execute("SELECT owner FROM workspace_control").fetchone()
        owner = owner[0] if owner else "a" * 48
        if page:
            yield app.state.service.providers, owner, sent, client
            return
        with bind_lease(capture_lease(app.state.store, owner)):
            yield app.state.service.providers, owner, sent, client


def test_the_key_is_only_in_the_header_and_answers_are_cached(tmp_path, monkeypatch, capsys):
    async def main():
        async with provider_for(tmp_path, monkeypatch, lambda _r: douyin_profile()) as (p, owner, sent, _):
            first = await p.public(owner, "dy_profile", {"sec_user_id": SEC})
            second = await p.public(owner, "dy_profile", {"sec_user_id": SEC})
            assert first["_cached"] is False and second["_cached"] is True
            assert len(sent) == 1
            request = sent[0]
            assert request.url.host == "api.tikhub.io" and request.url.scheme == "https"
            assert request.url.path == ENDPOINTS["dy_profile"][1]
            assert request.headers["authorization"] == "Bearer " + KEY
            assert KEY not in str(request.url)
            assert "cookie" not in request.headers
            for path in (tmp_path / "data").rglob("*"):
                if path.is_file():
                    assert KEY.encode() not in path.read_bytes(), path.name

    asyncio.run(main())
    out = capsys.readouterr()
    assert KEY not in out.out + out.err


@pytest.mark.parametrize("name", ["cookie", "Cookie", "access-token", "api_key"])
def test_cookies_and_tokens_are_never_sent(tmp_path, monkeypatch, name):
    async def main():
        async with provider_for(tmp_path, monkeypatch, lambda _r: ok({})) as (p, owner, sent, _):
            with pytest.raises(ProviderError, match="public_parameter_forbidden"):
                await p.public(owner, "dy_works_web", {"sec_user_id": SEC, name: "x"})
            with pytest.raises(ProviderError, match="public_operation_unknown"):
                await p.public(owner, "anything_else", {})
            assert sent == []

    asyncio.run(main())


def test_off_by_default_and_a_missing_key_sends_nothing(tmp_path, monkeypatch):
    async def off():
        async with provider_for(
            tmp_path / "a", monkeypatch, lambda _r: ok({}), settings={"data_provider": "tikhub"}
        ) as (p, owner, sent, _):
            with pytest.raises(ProviderError, match="public_disabled"):
                await p.public(owner, "dy_works", {"sec_user_id": SEC})
            assert sent == []

    async def no_key():
        async with provider_for(
            tmp_path / "b", monkeypatch, lambda _r: ok({}), key=None
        ) as (p, owner, sent, _):
            with pytest.raises(ProviderError, match="public_credential_unavailable"):
                await p.public(owner, "dy_works", {"sec_user_id": SEC})
            assert sent == []

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    asyncio.run(off())
    asyncio.run(no_key())


@pytest.mark.parametrize(
    "status, operation, code, calls",
    [
        (503, "dy_works", "public_unavailable", 3),
        (429, "dy_pt_growth", "public_rate_limited", 2),
        (500, "dy_lookup_exact", "public_unavailable", 1),
        (400, "dy_works", "public_unavailable", 1),
        (401, "dy_works", "public_credential_unavailable", 1),
        (302, "dy_works", "public_unavailable", 1),
    ],
)
def test_retries_are_bounded_and_redirects_are_not_followed(
    tmp_path, monkeypatch, status, operation, code, calls
):
    def answer(_request):
        return httpx.Response(status, headers={"location": "https://example.com/"})

    async def main():
        async with provider_for(tmp_path, monkeypatch, answer) as (p, owner, sent, _):
            with pytest.raises(ProviderError, match=code):
                await p.public(owner, operation, {"unique_id": "demo_1"})
            assert len(sent) == calls
            assert {r.url.host for r in sent} == {"api.tikhub.io"}

    asyncio.run(main())


def test_bad_answers_are_refused_and_not_cached(tmp_path, monkeypatch):
    answers = [
        (httpx.Response(200, content=b"not json"), "public_response_invalid"),
        (httpx.Response(200, json={"code": 400, "data": {}}), "public_source_rejected"),
        (httpx.Response(200, content=b"x" * (tikhub.MAX_RESPONSE_BYTES + 1)), "too_large"),
        (douyin_profile("MS4wSomeoneElseSomeoneElse"), "profile_identity_mismatch"),
    ]
    queue = [a for a, _ in answers]

    async def main():
        async with provider_for(tmp_path, monkeypatch, lambda _r: queue.pop(0)) as (p, owner, sent, _):
            for _, code in answers:
                with pytest.raises(ProviderError, match=code):
                    await p.public(owner, "dy_profile", {"sec_user_id": SEC})
            assert len(sent) == len(answers)  # nothing bad was served from the cache

    asyncio.run(main())


def test_only_the_search_uses_a_json_body(tmp_path, monkeypatch):
    async def main():
        async with provider_for(tmp_path, monkeypatch, lambda _r: ok({})) as (p, owner, sent, _):
            with contextlib.suppress(ProviderError):
                await p.public(owner, "dy_lookup_search", {"keyword": "示例"})
            await p.public(owner, "dy_pt_index_fans", {"user_id": "1000001"})
            assert json.loads(sent[0].content) == {"keyword": "示例"} and not sent[0].url.query
            assert sent[1].method == "POST" and sent[1].url.params["user_id"] == "1000001"

    asyncio.run(main())


def test_every_operation_the_app_uses_has_an_endpoint():
    import re

    source = ROOT / "backend/src/workbench/entertainment"
    used = set()
    for path in source.rglob("*.py"):
        if path.name in ("tikhub.py", "workspace_reset_state.py", "live_providers.py"):
            continue
        used |= set(re.findall(r'"((?:dy|ks)_(?:pt_|lookup_)?[a-z_]+)"', path.read_text()))
    used = {name for name in used if name.startswith(("dy_pt_", "dy_lookup_", "ks_lookup_"))
            or name in ("dy_works", "dy_works_web", "dy_comments", "dy_replies",
                        "ks_works", "ks_comments", "ks_replies")}
    assert used and used <= set(ENDPOINTS), used - set(ENDPOINTS)
    assert all(path.startswith("/api/v1/") for _method, path in ENDPOINTS.values())


def test_a_lookup_through_the_page_api(tmp_path, monkeypatch):
    async def main():
        async with provider_for(
            tmp_path, monkeypatch, lambda _r: douyin_profile(), page=True
        ) as (_, _o, sent, client):
            found = await client.post(
                "/api/entertainment/resolve",
                json={"platform": "douyin", "query": f"https://www.douyin.com/user/{SEC}"},
            )
            assert found.status_code == 200, found.text
            assert found.json()["candidates"][0]["nickname"] == "示例主播"
            assert sent and all(r.url.host == "api.tikhub.io" for r in sent)

    asyncio.run(main())


def test_env_file_placeholders_count_as_missing(tmp_path):
    example = ROOT / ".env.example"
    environment = {}
    run.load_env(example, environment)
    assert not set(run.ENV_KEYS) & set(environment)  # every key is a placeholder
    switches = ("LIVE_CONNECTOR", "DOUYIN_LOGIN", "ROOM_FINDER", "USER_LOGIN")
    assert all(environment[name] == "off" for name in switches)
    settings = run.auto_settings(environment)
    assert settings["data_provider"] == "none"
    assert not settings["external_public_enabled"] and not settings["external_ai_enabled"]
    assert all("off" in line for line in run.status_lines(settings))

    path = tmp_path / ".env"
    path.write_text('TIKHUB_API_KEY="example-value"\nDEEPSEEK_API_KEY=your-key\nPATH=/changed\n')
    environment = {"PATH": "/original"}
    run.load_env(path, environment)
    assert environment == {"PATH": "/original", "TIKHUB_API_KEY": "example-value"}
    settings = run.auto_settings(environment)
    assert settings["data_provider"] == "tikhub" and not settings["external_ai_enabled"]
    assert not any("example-value" in line for line in run.status_lines(settings))

    environment = {"TIKHUB_API_KEY": "from-the-shell"}
    run.load_env(path, environment)
    assert environment["TIKHUB_API_KEY"] == "from-the-shell"


def test_base_and_provider_settings_are_checked():
    assert run.data_source({}, False) == {}
    assert run.data_source({"data_provider": "none"}, False) == {}
    assert run.data_source({"data_provider": "tikhub"}, False)["provider_factory"] is TikHubProviders
    with pytest.raises(SystemExit):
        run.data_source({"data_provider": "other"}, False)
    with pytest.raises(ValueError):
        TikHubProviders(None, {"tikhub_base": "https://example.com"})
