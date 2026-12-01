"""Video and audio of public works: off by default, bounded, and only from listed addresses."""

import asyncio
import importlib.util
import json
import shutil
import socket
import subprocess
from pathlib import Path

import httpx
import pytest

from workbench.entertainment import live_capture, media
from workbench.entertainment.api import create_app
from workbench.entertainment.demo import DemoLiveProviders, DemoProviders
from workbench.entertainment.media import MediaProcessor, sources
from workbench.entertainment.workspace_reset import bind_lease, capture_lease
from workbench.media.public_dns import GOOGLE_POLICY, SYSTEM_POLICY

ROOT = Path(__file__).resolve().parents[2]
BASE = "http://127.0.0.1:8899"
API = "/api/entertainment"
KEYS = {"TIKHUB_API_KEY": "k", "DEEPSEEK_API_KEY": "k"}
needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg is not installed"
)

spec = importlib.util.spec_from_file_location("boban_run", ROOT / "scripts" / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


@pytest.fixture(autouse=True)
def no_outgoing_connections(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("outgoing connection attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def with_work(tmp_path, scenario, urls=("https://v1.douyinvod.com/example.mp4",), **settings):
    """Run ``scenario`` with one saved work of a demo account, under its workspace lease."""

    async def main():
        app = create_app(
            tmp_path.resolve() / "data", port=8899, settings={**run.DEMO_SETTINGS, **settings},
            provider_factory=DemoProviders, live_provider_factory=DemoLiveProviders,
        )
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=BASE, headers={"Origin": BASE}
            ) as client:
                first = await client.get(f"{API}/session")
                client.headers["X-Workspace-Epoch"] = first.headers["X-Workspace-Epoch"]
                found = await client.post(
                    f"{API}/resolve", json={"platform": "douyin", "query": "小测试"}
                )
                chosen = {"candidate_id": found.json()["candidates"][0]["id"], "confirmed": True}
                key = (await client.post(f"{API}/confirm", json=chosen)).json()["id"]
                store = app.state.store
                with store.connection() as db:
                    owner = db.execute(
                        "SELECT owner FROM documents WHERE kind='account' AND id=?", (key,)
                    ).fetchone()[0]
                work = {"id": "w-1", "work_id": "1", "kind": "work", "text": "虚构作品"}
                with bind_lease(capture_lease(store, owner)):
                    store.put(owner, "evidence:" + key, "w-1", work)
                    store.put(
                        owner, "media-source:" + key, "w-1", {"urls": list(urls), "images": []}
                    )
                    await scenario(app.state.service, owner, key, work)
                await scenario_after(client, key)

    async def scenario_after(client, key):
        # These routes failed with a server error before the media module was restored.
        for name in ("media", "frames/0"):
            answer = await client.get(f"{API}/accounts/{key}/evidence/w-1/{name}")
            assert answer.status_code in (200, 404), answer.text

    asyncio.run(main())


# -- switches -------------------------------------------------------------


def test_it_needs_both_keys_and_its_own_switch():
    assert run.auto_settings(KEYS)["work_media"] == "off"
    assert run.auto_settings({**KEYS, "WORK_MEDIA": "true"})["work_media"] == "off"
    for name in KEYS:
        assert run.auto_settings({name: "k", "WORK_MEDIA": "on"})["work_media"] == "off"
    assert run.auto_settings({**KEYS, "WORK_MEDIA": "on"})["work_media"] == "on"
    assert "work_media" not in run.DEMO_SETTINGS


def test_missing_tools_are_reported_at_startup(monkeypatch):
    monkeypatch.setattr(run.shutil, "which", lambda name: None)
    run.check_media_tools(run.auto_settings(KEYS))
    with pytest.raises(SystemExit) as stopped:
        run.check_media_tools({"work_media": "on"})
    assert "ffmpeg, ffprobe" in str(stopped.value)


def test_system_dns_is_the_default_and_the_choice_is_checked(monkeypatch):
    assert run.auto_settings({})["media_dns_policy"] == SYSTEM_POLICY
    assert run.auto_settings({"MEDIA_DNS": "google"})["media_dns_policy"] == GOOGLE_POLICY
    with pytest.raises(SystemExit):
        run.auto_settings({"MEDIA_DNS": "example.org"})
    assert media.SYSTEM_POLICY == live_capture.SYSTEM_POLICY == SYSTEM_POLICY
    for module in (media, live_capture):
        source = Path(module.__file__).read_text()
        assert '.get("media_dns_policy", SYSTEM_POLICY)' in source


def test_off_means_no_file_no_request_and_no_mark(tmp_path):
    async def scenario(service, owner, key, work):
        assert await service.media.process(owner, key, work) == work
        await service._portrait_media(owner, key)
        saved = service.store.get(owner, "evidence:" + key, "w-1")
        assert saved["revision"] == 1 and "media_status" not in saved
        assert not (service.store.root / "media").exists()

    with_work(tmp_path, scenario)


def test_works_marked_by_an_earlier_version_are_analyzed_later(tmp_path):
    async def scenario(service, owner, key, work):
        seen = []

        async def process(_owner, _key, item):
            seen.append(item["id"])
            return {**item, "media_status": "unavailable", "media_error": "no_public_media"}

        service.media.process = process
        service.store.put(
            owner, "evidence:" + key, "w-1", {**work, "media_status": "unavailable"}
        )
        await service._portrait_media(owner, key)
        await service._portrait_media(owner, key)  # really without media: asked only once
        assert seen == ["w-1"]

    with_work(tmp_path, scenario, work_media="on")


# -- downloads ------------------------------------------------------------


def test_only_listed_public_addresses_are_read(tmp_path, monkeypatch):
    addresses = []

    def lookup(host, port, **_options):
        addresses.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)

    async def scenario(service, owner, key, work):
        with pytest.raises(Exception) as error:
            await service.media.process(owner, key, work)
        assert "outgoing connection" not in str(error.value)
        assert addresses == ["v1.douyinvod.com"]  # allowed name, private address: refused
        assert not list((service.store.root / "media").rglob("source.mp4"))

    urls = (
        "https://example.org/a.mp4",
        "http://127.0.0.1/a.mp4",
        "https://v1.douyinvod.com/example.mp4",
    )
    with_work(tmp_path, scenario, urls=urls, work_media="on")


def test_sources_ignore_unexpected_values():
    assert sources({}, True) == {"urls": [], "images": []}
    row = {
        "video": {"play_addr": {"url_list": ["https://a.example/1", None, 5]}},
        "images": [{"url_list": ["https://a.example/2"]}, {}],
    }
    assert sources(row, True) == {"urls": ["https://a.example/1"], "images": ["https://a.example/2"]}
    assert sources({"main_mv_urls": [None, {"url": "https://a.example/3"}]}, False)["urls"] == [
        "https://a.example/3"
    ]


# -- the whole path, with a generated video --------------------------------


@needs_ffmpeg
def test_a_generated_video_is_read_once_and_kept_private(tmp_path, monkeypatch, caplog):
    video = tmp_path / "example.mp4"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000", "-t", "3",
            "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(video),
        ],
        check=True,
    )
    reads, heard, asked = [], [], []

    class Stream:
        def __init__(self):
            self.iterator = (chunk for chunk in [video.read_bytes()])

        def __iter__(self):
            return self.iterator

    class Input:
        def __init__(self, policy, **_options):
            assert policy is not None

        def open(self, locator, limits):
            reads.append(limits.max_input_bytes)
            return Stream()

    async def transcribe(self, owner, wav, duration):
        heard.append(round(duration))
        return {
            "text": "虚构的一句话", "utterances": [], "status": "success",
            "duration_seconds": duration,
        }

    async def model_json(owner, schema, **options):
        asked.append(options)
        return {
            "observation": "彩色测试画面", "expression": "无", "audience_topics": ["测试"],
            "limitations": [], "evidence_ids": options["evidence_ids"],
        }

    monkeypatch.setattr(media, "SafeMediaInput", Input)
    monkeypatch.setattr(MediaProcessor, "transcribe", transcribe)

    async def scenario(service, owner, key, work):
        service.media.providers.model_json = model_json
        done = await service.media.process(owner, key, work)
        assert done["media_status"] == "analyzed", done
        assert done["transcript"] == "虚构的一句话" and done["frames_read"] == 4
        assert heard == [3] and reads == [160_000_000]
        assert len(asked) == 1 and len(asked[0]["images"]) == 4
        assert "https://" not in json.dumps(asked[0]["context"], ensure_ascii=False)
        again = await service.media.process(owner, key, done)
        assert again["media_status"] == "analyzed"
        assert len(reads) == len(heard) == len(asked) == 1  # nothing is paid for twice
        folder = service.media.folder(owner, key, "w-1")
        assert folder.stat().st_mode & 0o077 == 0
        for name in ("source.mp4", "frame-0.jpg"):
            assert (folder / name).stat().st_mode & 0o077 == 0
        assert not list(folder.glob("*.part*"))

    with caplog.at_level("DEBUG"):
        with_work(
            tmp_path, scenario, work_media="on",
            external_public_enabled=True, external_ai_enabled=True,
        )
    assert "douyinvod.com" not in caplog.text
