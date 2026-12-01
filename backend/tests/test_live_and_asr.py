"""Live rooms and speech recognition: off by default, bounded, no address or key leaks.

Every room, viewer and answer here is invented; nothing leaves this machine.
"""

import asyncio
import importlib.util
import io
import json
import wave
from pathlib import Path

import httpx
import pytest

from workbench.entertainment import tikhub_live
from workbench.entertainment.demo import DemoLiveProviders
from workbench.entertainment import live_wire
from workbench.entertainment.live_domains import LIVE_DOMAINS
from workbench.entertainment.live_providers import LiveProviders, connector
from workbench.entertainment.providers import ProviderError
from workbench.entertainment.tikhub_live import ENDPOINTS, TikHubLiveProviders
from workbench.execution.credentials import Credential
from workbench.execution.models import CallRequest, ExecutionDenied, OperationLimit
from workbench.execution.streaming_audio import BoundedPcmFeed
from workbench.execution.streaming_transport import frame, parse_frame, request_audio
from workbench.execution.transport import EndpointRegistry, GuardedTransport, RawResponse
from workbench.media.network import NetworkPolicy, public_ip
from workbench.media.types import MediaError
from workbench.providers.doubao.adapter import build_request, decode
from workbench.providers.doubao.audio import inspect_wav
from workbench.providers.doubao.models import AsrError, AsrParameters
from workbench.providers.doubao.streaming import build_live_stream_request

ROOT = Path(__file__).resolve().parents[2]
KEY = "example-key-not-real"
ON = {"external_public_enabled": True, "live_connector": "tikhub"}

spec = importlib.util.spec_from_file_location("boban_run_live", ROOT / "scripts" / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


def wav(milliseconds=1000, rate=16000):
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x01\x00" * (rate * milliseconds // 1000))
    return out.getvalue()


def limit(operation="asr.flash"):
    return OperationLimit(
        provider="doubao", operation=operation, max_calls=1, max_request_bytes=2_000_000,
        max_response_bytes=2_000_000, timeout_seconds=5, max_audio_ms=20_000,
    )


# -- switches -----------------------------------------------------------------------------------


def test_nothing_connects_unless_it_is_turned_on(tmp_path):
    assert type(connector({}, tmp_path)) is LiveProviders
    assert type(connector(ON, tmp_path)) is TikHubLiveProviders
    with pytest.raises(ValueError):
        connector({"live_connector": "other"}, tmp_path)


def test_the_demo_can_never_reach_a_real_room():
    assert not issubclass(DemoLiveProviders, TikHubLiveProviders)
    assert not hasattr(DemoLiveProviders, "call") and not hasattr(DemoLiveProviders, "live_status")
    assert run.DEMO_SETTINGS.get("live_connector", "none") == "none"


def test_keys_alone_do_not_turn_live_rooms_on(monkeypatch):
    keys = {"TIKHUB_API_KEY": "a", "DOUBAO_API_KEY": "b"}
    settings = run.auto_settings(keys)
    assert settings["live_connector"] == "none"
    assert not settings["live_enabled"] and not settings["live_asr_enabled"]
    settings = run.auto_settings({**keys, "LIVE_CONNECTOR": "on"})
    assert settings["live_connector"] == "tikhub" and settings["live_asr_enabled"]
    assert not run.auto_settings({"LIVE_CONNECTOR": "on"})["live_enabled"]  # no TikHub key
    only_rooms = run.auto_settings({"TIKHUB_API_KEY": "a", "LIVE_CONNECTOR": "on"})
    assert only_rooms["live_enabled"] and not only_rooms["live_asr_enabled"]

    monkeypatch.setattr(run.shutil, "which", lambda _name: None)
    run.check_media_tools(run.auto_settings(keys))  # off: ffmpeg is not needed
    with pytest.raises(SystemExit, match="ffmpeg"):
        run.check_media_tools(settings)


# -- TikHub live calls --------------------------------------------------------------------------


def live_call(tmp_path, monkeypatch, answer, operation="dy_status", query=None, settings=ON):
    monkeypatch.setenv("TIKHUB_API_KEY", KEY)
    sent = []

    def handler(request):
        sent.append(request)
        return answer(request)

    monkeypatch.setattr(TikHubLiveProviders, "http_transport", httpx.MockTransport(handler))
    provider = TikHubLiveProviders(settings, tmp_path)
    return sent, lambda: asyncio.run(provider.call(operation, query or {"uid": "1000001"}))


def test_a_live_call_uses_the_fixed_address_and_hides_the_key(tmp_path, monkeypatch, capsys):
    sent, call = live_call(
        tmp_path, monkeypatch, lambda _r: httpx.Response(200, json={"code": 200, "data": {"a": 1}})
    )
    assert call() == {"a": 1}
    assert sent[0].url.host == "api.tikhub.io" and sent[0].url.path == ENDPOINTS["dy_status"]
    assert sent[0].headers["authorization"] == "Bearer " + KEY and KEY not in str(sent[0].url)
    assert not list(tmp_path.rglob("*"))  # nothing is written
    out = capsys.readouterr()
    assert KEY not in out.out + out.err


@pytest.mark.parametrize(
    "status, code",
    [(429, "public_rate_limited"), (500, "public_unavailable"), (302, "public_unavailable"),
     (401, "public_credential_unavailable")],
)
def test_live_failures_are_plain_codes_without_a_retry(tmp_path, monkeypatch, status, code):
    sent, call = live_call(
        tmp_path, monkeypatch,
        lambda _r: httpx.Response(status, headers={"location": "https://example.com/"}),
    )
    with pytest.raises(ProviderError, match=code):
        call()
    assert len(sent) == 1


def test_live_calls_refuse_cookies_unknown_operations_and_the_off_switch(tmp_path, monkeypatch):
    def answer(_request):
        return httpx.Response(200, json={"code": 200, "data": {}})

    for options, code in (
        ({"query": {"cookie": "x"}}, "live_response_size_limit|public_parameter_forbidden"),
        ({"operation": "anything"}, "live_operation_not_allowed"),
        ({"settings": {"live_connector": "tikhub"}}, "public_disabled"),
    ):
        sent, call = live_call(tmp_path, monkeypatch, answer, **options)
        with pytest.raises(ProviderError, match=code):
            call()
        assert sent == []


def test_kuaishou_events_say_not_connected(tmp_path):
    async def main():
        provider = TikHubLiveProviders(ON, tmp_path)
        room = {"platform": "kuaishou", "status": "live", "identity_verified": True}
        return [event async for event in provider.events(room, asyncio.Event())]

    events = asyncio.run(main())
    assert [e["status"] for e in events] == ["not_connected"]
    assert TikHubLiveProviders.event_platforms == {"douyin"}


def test_an_unverified_room_is_never_opened(tmp_path, monkeypatch):
    async def main():
        provider = TikHubLiveProviders(ON, tmp_path)
        room = {"platform": "douyin", "status": "live", "identity_verified": False}
        with pytest.raises(ProviderError, match="live_room_not_verified"):
            async for _ in provider.events(room, asyncio.Event()):
                pass

    asyncio.run(main())


def test_no_login_pool_token_agent_or_signing_code_is_included():
    source = ROOT / "backend/src/workbench"
    names = {path.name for path in source.rglob("*.py")}
    assert not names & {"live_login_pool.py", "kuaishou_im.py", "douyin_ab_sign.py", "live_login_shared.py"}
    text = "".join(path.read_text() for path in source.rglob("*.py"))
    text += "".join(p.read_text() for p in (ROOT / "frontend/src").rglob("*.ts*"))
    for word in (
        "live_shared", "shared_login", "shared_choice", "shared_account", "login_pool",
        "borrow_gate", "borrow_allowed", "login_lost", "token_agent", "tikhub_api.mjs", "kuaishou_im",
    ):
        assert word not in text, word
    assert "boban" not in Path(tikhub_live.__file__).read_text().lower()


def chat_frame():
    """One invented chat message in the layout decode_push reads."""
    blob, integer = live_wire.blob, live_wire.integer
    user = integer(1, 1000002) + blob(3, "演示观众".encode())
    common = blob(1, b"WebcastChatMessage") + integer(2, 77) + integer(3, 99)
    chat = blob(1, common) + blob(2, user) + blob(3, "晚上好".encode())
    message = blob(1, b"WebcastChatMessage") + blob(2, chat) + integer(3, 77)
    return blob(8, blob(1, message))


def test_an_anonymous_connection_recovers_and_leaks_nothing(tmp_path, monkeypatch, caplog):
    """First handshake refused, second one works: guest cookie only, nothing secret comes out."""
    import websockets.asyncio.client as ws

    guest, signature = "guest-cookie-example", "signature-example"
    answers = {
        "dy_im": {"internal_ext": "x|wss_push_did:123456", "extra": {"cursor": "c-1"}},
        "dy_signature": {"x_bogus": signature},
        "dy_cookie": {"ttwid": guest},
    }
    by_path = {ENDPOINTS[name]: data for name, data in answers.items()}
    monkeypatch.setenv("TIKHUB_API_KEY", KEY)
    monkeypatch.setattr(
        TikHubLiveProviders, "http_transport",
        httpx.MockTransport(
            lambda r: httpx.Response(200, json={"code": 200, "data": by_path[r.url.path]})
        ),
    )
    monkeypatch.setattr(tikhub_live, "EVENTS_BACKOFF_SECONDS", 0)
    opened = []

    class Socket:
        def __init__(self):
            self.frames = [chat_frame()]

        async def ping(self, _payload):
            return None

        async def send(self, _payload):
            return None

        async def recv(self):
            if self.frames:
                return self.frames.pop(0)
            await asyncio.sleep(30)

        async def close(self, *_args, **_options):
            return None

    class FakeConnect:
        def __init__(self, url, **options):
            opened.append((url, options))

        def __await__(self):
            async def connect():
                if len(opened) == 1:
                    raise OSError("refused " + opened[0][0])
                return Socket()

            return connect().__await__()

    monkeypatch.setattr(ws, "connect", FakeConnect)
    room = {
        "platform": "douyin", "status": "live", "identity_verified": True,
        "room_id": "1000", "account_uid": "1000001",
    }

    async def main():
        provider, stop, seen = TikHubLiveProviders(ON, tmp_path), asyncio.Event(), []
        async with asyncio.timeout(15):
            async for event in provider.events(room, stop):
                seen.append(event)
                if event["kind"] == "chat":
                    stop.set()
        return seen

    with caplog.at_level("DEBUG"):
        seen = asyncio.run(main())
    assert len(opened) == 2
    assert [e["status"] for e in seen if e["kind"] == "connection"][-1] == "connected"
    chat = next(e for e in seen if e["kind"] == "chat")
    assert chat["text"] == "晚上好" and chat["nickname"] == "演示观众"
    for url, options in opened:
        assert url.startswith("wss://") and url.split("/")[2].endswith(".douyin.com")
        assert options["additional_headers"]["Cookie"] == "ttwid=" + guest
        assert options["proxy"] is None and KEY not in url
    public = json.dumps(seen, ensure_ascii=False, default=str) + caplog.text
    for secret in (guest, signature, KEY, "wss://"):
        assert secret not in public, secret
    assert not list(tmp_path.rglob("*"))


# -- media reader ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.5", "172.16.0.1", "192.168.1.1", "169.254.169.254", "0.0.0.0", "::1",
     "fe80::1", "fc00::1", "::ffff:127.0.0.1", "2002:7f00:1::", "224.0.0.1", "100.64.0.1"],
)
def test_private_and_special_addresses_are_refused(address):
    with pytest.raises(MediaError):
        public_ip(address)


@pytest.mark.parametrize(
    "url",
    ["https://example.com/a.flv", "file:///etc/passwd", "https://localhost/a.flv",
     "https://user:pass@douyincdn.com/a.flv", "ftp://douyincdn.com/a.flv",
     "https://douyincdn.com.example.com/a.flv", "https://127.0.0.1/a.flv"],
)
def test_only_the_listed_stream_hosts_are_allowed(url):
    with pytest.raises(MediaError):
        NetworkPolicy(LIVE_DOMAINS, allow_http=True).parse(url)


# -- Doubao -----------------------------------------------------------------------------------------


def test_wav_must_be_exactly_the_supported_format():
    assert inspect_wav(wav(), max_bytes=10**6, max_audio_ms=5000).billable_bound_ms == 1000
    for data, options in (
        (wav(rate=8000), {}), (b"not a wav", {}), (wav()[:-100], {}),
        (wav(3000), {"max_audio_ms": 2000}), (wav(), {"max_bytes": 100}),
    ):
        with pytest.raises(AsrError):
            inspect_wav(data, **{"max_bytes": 10**6, "max_audio_ms": 5000, **options})


def test_a_speech_request_goes_to_the_official_address_with_the_key_in_the_header():
    audio = inspect_wav(wav(), max_bytes=10**6, max_audio_ms=5000)
    request = build_request(audio, AsrParameters(), limit())
    sent = []

    async def answer():  # a streamed body, like a real answer
        yield json.dumps({"result": {"text": "示例", "utterances": []}}).encode()

    def handler(http_request):
        sent.append(http_request)
        return httpx.Response(200, content=answer(), headers={"x-api-status-code": "20000000"})

    transport = GuardedTransport(
        EndpointRegistry(), mode="fixture", fixture_transport=httpx.MockTransport(handler)
    )
    raw = asyncio.run(
        transport.send(request, Credential(KEY, "DOUBAO_API_KEY"), limit(),
                       remaining=lambda: 5, attempt_id="example")
    )
    assert sent[0].url.host == "openspeech.bytedance.com"
    assert sent[0].headers["x-api-key"] == KEY
    assert KEY not in str(sent[0].url) and KEY.encode() not in sent[0].content
    stored = []
    result = decode(raw, audio=audio, store_text=stored.append)
    assert result.semantic_state == "success" and stored[0].text == "示例"


@pytest.mark.parametrize(
    "status, code, body, state",
    [
        (200, "20000003", {}, "no_speech"),
        (200, "20000000", {"result": {"text": "", "utterances": []}}, "unknown"),
        (200, "45000001", {"result": {"text": "x"}}, "failed"),
        (500, "20000000", {"result": {"text": "x"}}, "failed"),
        (200, None, {"result": {"text": "x"}}, "unknown"),
    ],
)
def test_speech_answers_are_read_conservatively(status, code, body, state):
    audio = inspect_wav(wav(), max_bytes=10**6, max_audio_ms=5000)
    headers = {"x-api-status-code": code} if code else {}
    raw = RawResponse(status, json.dumps(body).encode(), headers)
    assert decode(raw, audio=audio).semantic_state == state


def test_only_the_documented_speech_headers_can_be_sent():
    good = (("X-Api-Resource-Id", "volc.bigasr.auc_turbo"), ("X-Api-Sequence", "-1"))
    CallRequest("doubao", "asr.flash", "v1", body=b"{}", headers=good).validate(limit())
    for headers in ((), good[:1], (*good, ("Cookie", "x"))):
        with pytest.raises(ExecutionDenied):
            CallRequest("doubao", "asr.flash", "v1", body=b"{}", headers=headers).validate(limit())
    with pytest.raises(ExecutionDenied):
        CallRequest(
            "doubao", "asr.flash", "v1", body=b"{}", headers=good, audio_ms=30_000
        ).validate(limit())


def test_streaming_frames_and_audio_queue_are_bounded():
    feed = BoundedPcmFeed("example", maximum_ms=1000)
    request = build_live_stream_request(feed, limit("asr.stream"))
    body, pcm, packet_ms = request_audio(request)
    assert pcm is feed and packet_ms == 200 and not any(k.startswith("_") for k in body)
    feed.push(b"\x00\x00" * 16000)
    with pytest.raises(ExecutionDenied):
        feed.push(b"\x00\x00")

    data = bytearray(frame(b'{"result": {"text": "ok"}}', sequence=1))
    data[1] = (9 << 4) | 1  # the same layout as a server answer
    assert parse_frame(bytes(data), maximum=10_000)["payload"]["result"]["text"] == "ok"
    for bad in (b"", bytes(data[:-3]), bytes(data) + b"x"):
        with pytest.raises(ExecutionDenied):
            parse_frame(bad, maximum=10_000)
    with pytest.raises(ExecutionDenied):
        parse_frame(bytes(data), maximum=10)
