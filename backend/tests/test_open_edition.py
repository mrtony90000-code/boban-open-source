"""End-to-end checks for the open edition: demo flow, safe defaults, no platform access."""

import asyncio
import importlib.util
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from workbench.entertainment import gift_catalog
from workbench.entertainment.api import create_app
from workbench.entertainment.demo import DemoLiveProviders, DemoProviders
from workbench.entertainment.knowledge_reader import KnowledgeError, KnowledgeReader
from workbench.entertainment.persona import style_tags
from workbench.execution.credentials import CredentialLoader
from workbench.execution.models import ExecutionDenied
from workbench.runtime.sqlite_runtime import wal_is_safe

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


def browser(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE, headers={"Origin": BASE}
    )


async def open_session(client):
    response = await client.get(f"{API}/session")
    assert response.status_code == 200, response.text
    client.headers["X-Workspace-Epoch"] = response.headers["X-Workspace-Epoch"]


async def add_account(client):
    found = await client.post(f"{API}/resolve", json={"platform": "douyin", "query": "小测试"})
    assert found.status_code == 200, found.text
    candidate = found.json()["candidates"][0]
    assert "演示" in candidate["nickname"]
    confirmed = await client.post(
        f"{API}/confirm", json={"candidate_id": candidate["id"], "confirmed": True}
    )
    assert confirmed.status_code == 200, confirmed.text
    return confirmed.json()["id"]


def test_demo_flow_from_lookup_to_removal(tmp_path, monkeypatch):
    monkeypatch.setattr(DemoLiveProviders, "interval", 0.01)

    async def main():
        app = create_app(
            tmp_path.resolve(), port=8899, settings=dict(run.DEMO_SETTINGS),
            provider_factory=DemoProviders, live_provider_factory=DemoLiveProviders,
        )
        async with app.router.lifespan_context(app), browser(app) as client:
            await open_session(client)
            key = await add_account(client)
            started = await client.post(
                f"{API}/accounts/{key}/live/start", json={"continuous": True, "asr_enabled": False}
            )
            assert started.status_code == 200, started.text
            for _ in range(300):
                body = (await client.get(f"{API}/accounts/{key}/live")).json()
                if body["session"]["counts"].get("chat", 0) >= 3:
                    break
                await asyncio.sleep(0.02)
            assert body["session"]["counts"]["chat"] >= 3
            stopped = await client.post(f"{API}/live/{body['session']['id']}/stop", json={})
            assert stopped.status_code == 200, stopped.text
            for _ in range(300):
                removed = await client.post(f"{API}/accounts/{key}/remove", json={})
                if removed.status_code != 409:
                    break
                await asyncio.sleep(0.02)
            assert removed.status_code == 200, removed.text
            workspace = (await client.get(f"{API}/workspace")).json()
            assert key not in [a["id"] for a in workspace.get("accounts", [])]

    asyncio.run(main())


def test_workspace_reset_works_without_the_removed_tables(tmp_path):
    async def main():
        app = create_app(
            tmp_path.resolve(), port=8899, settings=dict(run.DEMO_SETTINGS),
            provider_factory=DemoProviders, live_provider_factory=DemoLiveProviders,
        )
        async with app.router.lifespan_context(app), browser(app) as client:
            await open_session(client)
            await add_account(client)
            preview = await client.post(f"{API}/workspace/reset/preview", json={})
            assert preview.status_code == 200, preview.text

    asyncio.run(main())


def test_without_a_connector_lookups_are_refused(tmp_path):
    async def main():
        app = create_app(
            tmp_path.resolve(), port=8899,
            settings={"external_public_enabled": True, "live_enabled": True},
        )
        async with app.router.lifespan_context(app), browser(app) as client:
            await open_session(client)
            found = await client.post(
                f"{API}/resolve", json={"platform": "douyin", "query": "anyone"}
            )
            assert found.status_code >= 400

    asyncio.run(main())


def test_public_address_requires_login():
    check = run.check_public
    check(None, {}, False)
    check("https://example.com", {"auth_mode": "required"}, False)
    for origin, settings, demo in (
        ("https://example.com", {}, False),
        ("https://example.com", {"auth_mode": "off"}, False),
        ("https://example.com", {"auth_mode": "optional"}, False),
        ("http://example.com", {"auth_mode": "required"}, False),
        ("https://example.com", {"auth_mode": "required"}, True),
    ):
        with pytest.raises(SystemExit):
            check(origin, settings, demo)


def test_model_key_comes_from_the_environment_or_a_private_file(tmp_path):
    root = tmp_path.resolve() / "secrets"
    root.mkdir(mode=0o700)
    environment = {"BOBAN_SECRET_ROOT": str(root)}
    with pytest.raises(ExecutionDenied):
        CredentialLoader(environment).load("deepseek")
    path = root / "deepseek-api-key"
    path.write_text("example-value\n")
    path.chmod(0o644)
    with pytest.raises(ExecutionDenied):
        CredentialLoader(environment).load("deepseek")
    path.chmod(0o600)
    credential = CredentialLoader(environment).load("deepseek")
    assert credential.value == "example-value"
    assert "example-value" not in repr(credential)
    with pytest.raises(ExecutionDenied):
        CredentialLoader(environment).load("another-provider")


def test_wal_is_only_used_where_sqlite_has_the_fix():
    assert not wal_is_safe((3, 50, 4))
    assert not wal_is_safe((3, 51, 2))
    assert wal_is_safe((3, 50, 7)) and wal_is_safe((3, 51, 3)) and wal_is_safe((3, 44, 6))


def test_the_whole_knowledge_library_loads():
    reader = KnowledgeReader(ROOT / "knowledge" / "entertainment-v2")
    assert len(reader.topic_ids) == 38 and len(reader.banned_words()) > 300
    assert len(reader.techniques()) > 700 and len(reader.facts()) > 40
    assert len(reader.style_lines()["lines"]) > 250
    assert not (reader.techniques_error or reader.facts_error or reader.style_lines_error)
    assert style_tags.LOAD_ERROR is None and len(style_tags.TAGS) > 20


def test_the_knowledge_library_names_no_person_and_no_internal_source():
    reader = KnowledgeReader(ROOT / "knowledge" / "entertainment-v2")
    for card in reader.techniques():
        for source in card["sources"]:
            assert set(source) <= {"type", "title", "url", "fetched", "platform"}
            assert source["type"] not in ("operator", "field")
            if source["type"] in ("teacher", "streamer", "official_account"):
                assert set(source) == {"type", "title"} and "公开视频" in source["title"]
    for fact in reader.facts():
        assert not fact["pending"]
        assert fact["source_type"] == "official" or "非官方" in fact["source"]["title"]


def test_one_ai_key_turns_on_every_ai_feature():
    names = ("external_ai_enabled", "advice_enabled", "review_enabled", "prelive_ops_enabled",
             "live_draft_profile_enabled")
    assert all(run.auto_settings({"DEEPSEEK_API_KEY": "k"})[name] for name in names)
    assert not any(run.auto_settings({})[name] for name in names)


def test_line_endings_stay_the_same_on_windows():
    assert "* text=auto eol=lf" in (ROOT / ".gitattributes").read_text().splitlines()
    for path in (ROOT / "knowledge").rglob("*"):
        assert not path.is_file() or b"\r\n" not in path.read_bytes(), path


def test_gift_names_and_prices_are_included():
    for platform, name in (("douyin", "小心心"), ("kuaishou", "啤酒")):
        assert len(gift_catalog.catalog(platform)["gifts"]) > 1000
        row = gift_catalog.by_name(platform, name)
        assert row["name"] == name and row["diamonds"] > 0


def test_edited_knowledge_is_refused_until_its_checksums_are_updated(tmp_path):
    library = tmp_path.resolve() / "library"
    shutil.copytree(ROOT / "knowledge" / "entertainment-v2", library)
    topic = sorted((library / "专题").glob("*.md"))[0]
    topic.write_text(topic.read_text() + "\n新增一行\n")
    with pytest.raises(KnowledgeError):
        KnowledgeReader(library)
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "update_knowledge.py"), str(library)],
        capture_output=True, text=True, check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "新增一行" in KnowledgeReader(library).topic("KB2-000")["text"]


def test_internal_imports_resolve():
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_imports.py")],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout
