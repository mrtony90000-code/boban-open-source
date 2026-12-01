"""Tencent SMS, Feishu messages and the checks before user login opens. Nothing is really sent."""

import asyncio
import importlib.util
import json
import logging
import socket
import stat
import time
from pathlib import Path

import httpx
import pytest

from workbench.entertainment import feedback, feishu
from workbench.entertainment.api import create_app
from workbench.entertainment.demo import DemoLiveProviders, DemoProviders
from workbench.entertainment.identity.sms import DisabledSender, SendResult, make_sender
from workbench.entertainment.identity.tencent_sms import TencentSender, signed_headers

ROOT = Path(__file__).resolve().parents[2]
BASE = "http://127.0.0.1:8899"
NOW = 1_700_000_000
HOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/invented-0000-0000"
PHONE, CODE = "+8613800000000", "135790"
SMS = {
    "TENCENT_SECRET_ID": "invented-id",
    "TENCENT_SECRET_KEY": "invented-key",
    "TENCENT_SMS_APP_ID": "1400000000",
    "TENCENT_SMS_SIGN_NAME": "演示签名",
    "TENCENT_SMS_TEMPLATE_ID": "100",
}

spec = importlib.util.spec_from_file_location("boban_run", ROOT / "scripts" / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    def refuse(*_args, **_kwargs):
        raise AssertionError("outgoing connection attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    for name in run.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BOBAN_SECRET_ROOT", str(tmp_path.resolve() / "secret"))


def transport(answer, requests=None):
    def handle(request):
        if requests is not None:
            requests.append(request)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(200, json=answer)

    return httpx.MockTransport(handle)


def sender(answer, requests=None, **options):
    return TencentSender(
        "invented-id", "invented-key", app_id="1400000000", sign_name="演示签名",
        template_id="100", transport=transport(answer, requests), clock=lambda: NOW, **options,
    )


def result(code="Ok"):
    return {"Response": {"SendStatusSet": [{"Code": code, "Message": "provider text"}]}}


# -- Tencent SMS ----------------------------------------------------------


def test_tencent_signature_matches_an_independent_calculation():
    # The expected value was calculated with openssl, not with this project's code.
    headers = signed_headers("AKID", "invented-key", "ap-guangzhou", b'{"example":1}', NOW)
    assert headers["Authorization"] == (
        "TC3-HMAC-SHA256 Credential=AKID/2023-11-14/sms/tc3_request, "
        "SignedHeaders=content-type;host;x-tc-action, "
        "Signature=f360d4192df659cd046f98495e0ffab674803773dbf53ffffb12a742fa7b508e"
    )


def test_one_signed_request_goes_to_the_fixed_address(caplog):
    requests = []
    with caplog.at_level("DEBUG"):
        one = sender(result(), requests, template_params="code,minutes")
        assert one.send_code(PHONE, CODE, purpose="login") == SendResult(True, "sent")
    (request,) = requests
    assert (request.method, str(request.url)) == ("POST", "https://sms.tencentcloudapi.com/")
    assert request.headers["X-TC-Action"] == "SendSms"
    assert request.headers["X-TC-Version"] == "2021-01-11"
    assert json.loads(request.content) == {
        "PhoneNumberSet": [PHONE],
        "SmsSdkAppId": "1400000000",
        "SignName": "演示签名",
        "TemplateId": "100",
        "TemplateParamSet": [CODE, "5"],
    }
    expected = signed_headers("invented-id", "invented-key", "ap-guangzhou", request.content, NOW)
    assert request.headers["Authorization"] == expected["Authorization"]
    for secret in ("invented-key", CODE, PHONE):
        assert secret not in repr(one) + caplog.text
    assert "invented-key" not in str(request.headers) + request.content.decode()


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (result("FailedOperation.SignatureIncorrectOrUnapproved"),
         "tencent_FailedOperation.SignatureIncorrectOrUnapproved"),
        ({"Response": {"Error": {"Code": "AuthFailure.SignatureFailure", "Message": "x"}}},
         "tencent_AuthFailure.SignatureFailure"),
        ({"Response": {"SendStatusSet": []}}, "tencent_response_invalid"),
        ({"Response": {"SendStatusSet": [{}]}}, "tencent_unknown"),
        (result("bad\nline " + "x" * 200), "tencent_badline" + "x" * 53),
        ([], "tencent_response_invalid"),
        (httpx.ConnectError("text with invented-key"), "tencent_unreachable"),
    ],
)
def test_only_ok_for_the_number_counts_and_nothing_is_retried(answer, code):
    requests = []
    sent = sender(answer, requests).send_code(PHONE, CODE, purpose="login")
    assert (sent.ok, sent.code, len(requests)) == (False, code, 1)


def test_sms_settings_are_all_or_nothing(tmp_path, monkeypatch):
    assert run.auto_settings({})["sms_sender"] == "disabled"
    with pytest.raises(SystemExit) as stopped:
        run.auto_settings({"TENCENT_SECRET_ID": "invented-id"})
    assert "TENCENT_SECRET_KEY" in str(stopped.value) and "invented-id" not in str(stopped.value)

    settings = run.auto_settings(dict(SMS))
    assert settings["sms_sender"] == "tencent" and settings["sms_daily_cap"] == 100
    assert "invented-key" not in json.dumps(settings)
    for name, value in SMS.items():
        monkeypatch.setenv(name, value)
    assert isinstance(make_sender(settings, tmp_path, public=True), TencentSender)
    assert isinstance(make_sender({}, tmp_path, public=True), DisabledSender)
    with pytest.raises(ValueError):
        make_sender({"sms_sender": "fake"}, tmp_path, public=True)
    for wrong in (
        {"tencent_sms_region": "example.org"},
        {"tencent_sms_template_params": "phone"},
        {"tencent_sms_template_id": "your-sms-template-id"},
    ):
        with pytest.raises(ValueError):
            make_sender({**settings, **wrong}, tmp_path, public=True)


# -- before user login opens ----------------------------------------------


def login_settings(tmp_path, **changes):
    legal = tmp_path.resolve() / "legal"
    legal.mkdir(exist_ok=True)
    for name in run.LEGAL_FILES.values():
        (legal / name).write_text("虚构的测试文字")
    return {"auth_mode": "required", "support_contact": "演示联系方式",
            "sms_sender": "tencent", **changes}, legal


def test_login_stops_at_startup_and_lists_everything_missing(tmp_path):
    with pytest.raises(SystemExit) as stopped:
        run.set_up_auth({"auth_mode": "required"}, True, tmp_path / "none")
    for words in ("terms.txt", "privacy.txt", "SUPPORT_CONTACT", "TENCENT_SECRET_ID"):
        assert words in str(stopped.value)
    assert not (tmp_path / "secret").exists()

    for change in (
        {"support_contact": "your-support-contact"}, {"support_contact": " "},
        {"sms_sender": "disabled"}, {"sms_sender": "fake"},
    ):
        settings, legal = login_settings(tmp_path, **change)
        with pytest.raises(SystemExit):
            run.set_up_auth(settings, True, legal)
    settings, legal = login_settings(tmp_path)
    (legal / "privacy.txt").write_text("  \n")
    with pytest.raises(SystemExit):
        run.set_up_auth(settings, True, legal)


def test_login_key_is_created_once_and_private(tmp_path):
    keys = []
    for _ in range(2):
        settings, legal = login_settings(tmp_path)
        run.set_up_auth(settings, True, legal)
        path = Path(settings["identity_key_path"])
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        keys.append(path.read_bytes())
    assert keys[0] == keys[1] and len(keys[0]) == 32


def test_public_sites_need_required_login():
    for settings in ({}, {"auth_mode": "off"}, {"auth_mode": "optional"}):
        with pytest.raises(SystemExit):
            run.check_public("https://example.org", settings, False)
    run.check_public("https://example.org", run.auto_settings({"USER_LOGIN": "on"}), False)
    assert run.auto_settings({})["auth_mode"] == "off"


def login_app(tmp_path, **changes):
    settings, legal = login_settings(tmp_path, sms_sender="fake")
    run.set_up_auth(settings, False, legal)
    settings = {**run.DEMO_SETTINGS, **settings, **changes}
    app = create_app(
        tmp_path.resolve() / "data", port=8899, settings=settings,
        provider_factory=DemoProviders, live_provider_factory=DemoLiveProviders,
    )
    return app, settings


def test_a_login_that_fell_back_to_anonymous_is_not_started(tmp_path):
    app, settings = login_app(tmp_path / "ready")
    run.check_login_open(app, settings)
    broken, settings = login_app(tmp_path / "broken", auth_terms_file="/does/not/exist")
    assert broken.state.identity.mode == "optional"  # what the app does by itself
    with pytest.raises(SystemExit):
        run.check_login_open(broken, settings)


@pytest.fixture(autouse=True)
def folders(tmp_path):
    for name in ("ready", "broken"):
        (tmp_path / name).mkdir()


def test_a_slow_sms_never_blocks_other_requests(tmp_path):
    app, _settings = login_app(tmp_path)
    started = []

    class Slow:
        name = "slow"

        def send_code(self, phone, code, *, purpose):
            started.append(phone)
            time.sleep(0.6)
            return SendResult(True, "sent")

    app.state.identity.sender = Slow()

    async def main():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=BASE,
                headers={"Origin": BASE, "User-Agent": "Mozilla/5.0"},
            ) as client:
                sending = asyncio.create_task(
                    client.post("/api/auth/sms/send", json={"phone": PHONE[3:]})
                )
                longest, last = 0.0, time.monotonic()
                while not sending.done():
                    await asyncio.sleep(0.01)
                    longest, last = max(longest, time.monotonic() - last), time.monotonic()
                return sending.result(), longest

    response, longest = asyncio.run(main())
    assert response.status_code == 200, response.text
    assert started == [PHONE] and longest < 0.4


# -- Feishu ---------------------------------------------------------------


def test_feishu_signature_matches_an_independent_calculation():
    # The expected value was calculated with openssl, not with this project's code.
    assert feishu.sign("invented-secret", NOW) == "+0Z/vaYYXq2SCf532WyJ59TCW7JY0eSpNw2HnvEe4/U="


def test_only_a_filled_in_feishu_address_is_used():
    assert feishu.webhook({}) is None
    assert feishu.webhook({feishu.WEBHOOK_ENV: "your-feishu-webhook-url"}) is None
    assert feishu.webhook({feishu.WEBHOOK_ENV: HOOK}) == HOOK
    for wrong in (
        "http://open.feishu.cn/open-apis/bot/v2/hook/invented-0000",
        "https://example.org/open-apis/bot/v2/hook/invented-0000",
        "https://open.feishu.cn@example.org/open-apis/bot/v2/hook/invented-0000",
        HOOK + "?next=https://example.org", HOOK + "/more", HOOK + "\n",
    ):
        with pytest.raises(ValueError) as error:
            feishu.webhook({feishu.WEBHOOK_ENV: wrong})
        assert wrong not in str(error.value)


def test_feishu_message_is_signed_safe_and_small(caplog):
    requests = []
    with caplog.at_level("DEBUG"):
        done = feishu.send(
            HOOK, '<at user_id="all">所有人</at>' + "长" * 20000, secret="invented-secret",
            transport=transport({"code": 0, "StatusCode": 1}, requests), clock=lambda: NOW,
        )
    assert done == (True, "sent")
    (request,) = requests
    body = json.loads(request.content)
    assert body["timestamp"] == str(NOW) and body["sign"] == feishu.sign("invented-secret", NOW)
    assert "<" not in body["content"]["text"] and len(request.content) < 20 * 1024
    for secret in (HOOK, "invented-0000", "invented-secret"):
        assert secret not in caplog.text
    assert "invented-secret" not in request.content.decode()


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ({"code": 19021, "msg": "x"}, "feishu_19021"),
        ({"StatusCode": 0}, "feishu_response_invalid"),
        ({"code": False}, "feishu_response_invalid"),
        (httpx.ConnectError("text with " + HOOK), "feishu_unreachable"),
    ],
)
def test_feishu_failures_are_short_codes_and_not_retried(answer, code):
    requests = []
    assert feishu.send(HOOK, "x", secret="", transport=transport(answer, requests)) == (False, code)
    assert len(requests) == 1 and "sign" not in json.loads(requests[0].content)


def test_feedback_is_only_pushed_when_configured(monkeypatch):
    assert feedback.push_target({}) is None
    monkeypatch.setenv(feishu.WEBHOOK_ENV, HOOK)
    assert feedback.push_target({}) == HOOK
    assert feedback.push_target({"feedback_notify_enabled": False}) is None
    assert feedback.push_target(run.DEMO_SETTINGS) is None


def test_alerts_carry_no_details_and_are_limited():
    class Clock:
        now = float(NOW)

        def __call__(self):
            return self.now

    clock, sent = Clock(), []
    alerts = feishu.ErrorAlerts(HOOK, clock=clock)
    alerts._send = sent.append
    logger = logging.Logger("example")
    logger.addHandler(alerts)

    def error(status=500):
        line = {
            "rid": "ABC123", "code": "BB-SYS-9000", "status": status, "method": "POST",
            "route": "/api/example", "cause": "private cause", "owner": "private owner",
            "stack": "private stack",
        }
        logger.error("BOBAN_ERR %s", json.dumps(line))

    def wait(count):
        limit = time.monotonic() + 3
        while len(sent) < count and time.monotonic() < limit:
            time.sleep(0.01)
        assert len(sent) == count

    error(404)
    logger.error("something else %s", "text")
    logger.error("BOBAN_ERR %s", "not json")
    for _ in range(feishu.ALERTS_PER_HOUR + 3):
        error()
    wait(feishu.ALERTS_PER_HOUR)
    assert all("ABC123" in text and "private" not in text for text in sent)
    clock.now += 3601
    error()
    wait(feishu.ALERTS_PER_HOUR + 1)
    assert any("另有 3 条未发送" in text for text in sent)


def test_alerts_are_installed_once_and_only_with_an_address():
    logger = logging.getLogger("boban.test-alerts")
    assert feishu.install_alerts(logger.name, {}) is None
    for _ in range(2):
        feishu.install_alerts(logger.name, {feishu.WEBHOOK_ENV: HOOK})
    assert len(logger.handlers) == 1
    logger.handlers.clear()


def test_every_placeholder_in_the_example_file_counts_as_missing():
    example = (ROOT / ".env.example").read_text()
    for name in (*run.ENV_KEYS, *run.ENV_SMS, "SUPPORT_CONTACT", *(
        feishu.WEBHOOK_ENV, feishu.SECRET_ENV
    )):
        assert f"\n{name}=your-" in example, name
    environment = {}
    run.load_env(ROOT / ".env.example", environment)
    assert not any(value.startswith("your-") for value in environment.values())
    settings = run.auto_settings(environment)
    assert settings["auth_mode"] == "off" and settings["sms_sender"] == "disabled"
