#!/usr/bin/env python3
"""Start Boban AI on this machine. ``--demo`` needs no account, key or network access."""

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

DEMO_SETTINGS = {
    "provenance": "demo",
    "live_enabled": True,
    "live_asr_enabled": False,
    "external_public_enabled": True,
    "external_ai_enabled": False,
    "advice_enabled": False,
    "persona_auto_refresh_days": 0,
    "feedback_notify_enabled": False,
}


# The only names read from .env. A value still starting with "your-" is a placeholder.
ENV_KEYS = ("TIKHUB_API_KEY", "DEEPSEEK_API_KEY", "DOUBAO_API_KEY")
ENV_LIMITS = ("ROOM_FINDER_HOURLY_LIMIT", "ROOM_FINDER_DAILY_LIMIT")
# All five are needed to send SMS codes.
ENV_SMS = (
    "TENCENT_SECRET_ID",
    "TENCENT_SECRET_KEY",
    "TENCENT_SMS_APP_ID",
    "TENCENT_SMS_SIGN_NAME",
    "TENCENT_SMS_TEMPLATE_ID",
)
ENV_NAMES = (
    *ENV_KEYS,
    *ENV_LIMITS,
    *ENV_SMS,
    "LIVE_CONNECTOR",
    "DOUYIN_LOGIN",
    "ROOM_FINDER",
    "APP_NAME",
    "APP_ICON",
    "WORK_MEDIA",
    "MEDIA_DNS",
    "USER_LOGIN",
    "SUPPORT_CONTACT",
    "TENCENT_SMS_TEMPLATE_PARAMS",
    "TENCENT_SMS_REGION",
    "TENCENT_SMS_DAILY_LIMIT",
    "FEISHU_WEBHOOK_URL",
    "FEISHU_WEBHOOK_SECRET",
)
MEDIA_DNS = {"system": "system-public-v1", "google": "google-doh-a-pinned-v1"}
LEGAL_FILES = {"auth_terms_file": "terms.txt", "auth_privacy_file": "privacy.txt"}


def load_env(path, environment=None):
    """Read ``.env`` into the environment. Real environment variables win."""
    environment = os.environ if environment is None else environment
    if Path(path).is_file():
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            name, separator, value = line.strip().partition("=")
            name, value = name.strip(), value.strip().strip("'\"")
            if separator and name in ENV_NAMES and value:
                environment.setdefault(name, value)
    for name in ENV_NAMES:
        if environment.get(name, "").startswith("your-"):
            del environment[name]  # a placeholder is never sent anywhere


def switched_on(environment, name):
    """Only the word "on" turns a risky feature on."""
    return environment.get(name, "off").strip().lower() == "on"


def limit(environment, name, default):
    value = environment.get(name, str(default)).strip()
    if not value.isascii() or not value.isdigit():
        raise SystemExit(f"{name} must be a whole number, for example {default}.")
    return int(value)


def media_dns(environment):
    value = environment.get("MEDIA_DNS", "system").strip().lower()
    if value not in MEDIA_DNS:
        raise SystemExit("MEDIA_DNS must be system or google.")
    return MEDIA_DNS[value]


def sms_settings(environment):
    """SMS is on when all five values are there. Some but not all is a mistake worth saying."""
    missing = [name for name in ENV_SMS if not environment.get(name)]
    if len(missing) == len(ENV_SMS):
        return {"sms_sender": "disabled"}
    if missing:
        raise SystemExit("SMS is only partly set up. Also set: " + ", ".join(missing))
    return {
        "sms_sender": "tencent",
        "tencent_sms_app_id": environment["TENCENT_SMS_APP_ID"],
        "tencent_sms_sign_name": environment["TENCENT_SMS_SIGN_NAME"],
        "tencent_sms_template_id": environment["TENCENT_SMS_TEMPLATE_ID"],
        "tencent_sms_template_params": environment.get("TENCENT_SMS_TEMPLATE_PARAMS", "code"),
        "tencent_sms_region": environment.get("TENCENT_SMS_REGION", "ap-guangzhou"),
        "sms_daily_cap": limit(environment, "TENCENT_SMS_DAILY_LIMIT", 100),
    }


def auto_settings(environment=None):
    """Settings without config/settings.json: a feature is on when its key is there."""
    environment = os.environ if environment is None else environment
    tikhub, ai, speech = (bool(environment.get(name)) for name in ENV_KEYS)
    # A key alone never connects to a live room: LIVE_CONNECTOR must say "on" as well.
    live = tikhub and switched_on(environment, "LIVE_CONNECTOR")
    return {
        "data_provider": "tikhub" if tikhub else "none",
        "external_public_enabled": tikhub,
        "external_ai_enabled": ai,
        "advice_enabled": ai,
        "review_enabled": ai,
        "prelive_ops_enabled": ai,
        "live_draft_profile_enabled": ai,  # advice uses the portrait draft until it is confirmed
        "auth_mode": "required" if switched_on(environment, "USER_LOGIN") else "off",
        "support_contact": environment.get("SUPPORT_CONTACT", ""),
        **sms_settings(environment),
        "douyin_login": "on" if switched_on(environment, "DOUYIN_LOGIN") else "off",
        "live_connector": "tikhub" if live else "none",
        "room_finder": "on" if live and switched_on(environment, "ROOM_FINDER") else "off",
        "room_finder_hourly_limit": limit(environment, ENV_LIMITS[0], 30),
        "room_finder_daily_limit": limit(environment, ENV_LIMITS[1], 100),
        "live_enabled": live,
        "live_asr_enabled": live and speech,
        "work_media": "on" if tikhub and ai and switched_on(environment, "WORK_MEDIA") else "off",
        "media_dns_policy": media_dns(environment),
        "persona_auto_refresh_days": 0,  # nothing runs (or costs) on its own
        "knowledge_root": "knowledge/entertainment-v2",
    }


def load_settings(path, demo):
    if demo:
        return dict(DEMO_SETTINGS)
    if path is None:
        path = ROOT / "config" / "settings.json"
        if not path.is_file():
            return auto_settings()
    return json.loads(Path(path).read_text(encoding="utf-8"))


def status_lines(settings):
    """What is on, for the person starting the app. Never prints a key."""
    tikhub = settings.get("data_provider") == "tikhub" and settings.get("external_public_enabled")
    return [
        "Account data (TikHub): " + ("on" if tikhub else "off - set TIKHUB_API_KEY in .env"),
        "AI (DeepSeek): "
        + ("on" if settings.get("external_ai_enabled") else "off - set DEEPSEEK_API_KEY in .env"),
        "Live rooms (Douyin, unofficial): "
        + ("on" if live_on(settings) else "off - see LIVE_CONNECTOR in .env and the README"),
        "Speech to text (Doubao): "
        + (
            "on"
            if live_on(settings) and settings.get("live_asr_enabled")
            else "off - needs live rooms and DOUBAO_API_KEY in .env"
        ),
        "Video and audio of public works: "
        + (
            "on"
            if settings.get("work_media", "off") == "on"
            else "off - needs TikHub, DeepSeek and WORK_MEDIA=on in .env"
        ),
        "Find live rooms (paid TikHub requests): "
        + (
            f"on - at most {settings.get('room_finder_hourly_limit', 30)} requests an hour, "
            f"{settings.get('room_finder_daily_limit', 100)} in 24 hours"
            if live_on(settings) and settings.get("room_finder", "off") == "on"
            else "off - needs live rooms and ROOM_FINDER=on in .env"
        ),
        "User login with SMS codes (Tencent Cloud): "
        + (
            "on"
            if settings.get("auth_mode", "off") != "off"
            and settings.get("sms_sender") == "tencent"
            else "off - see USER_LOGIN in .env and the README"
        ),
        "Feishu messages: "
        + (
            "on"
            if os.environ.get("FEISHU_WEBHOOK_URL")
            else "off - set FEISHU_WEBHOOK_URL in .env"
        ),
        "Douyin login (unofficial): "
        + (
            "on"
            if settings.get("douyin_login", "off") == "on"
            else "off - see DOUYIN_LOGIN in .env and the README"
        ),
    ]


def live_on(settings):
    return bool(settings.get("live_connector", "none") != "none" and settings.get("live_enabled"))


def check_media_tools(settings):
    """Live rooms and works need ffmpeg: say so now, not when the first one starts."""
    wanted = {"ffmpeg"} if live_on(settings) else set()
    if settings.get("work_media", "off") == "on":
        wanted |= {"ffmpeg", "ffprobe"}
    missing = sorted(name for name in wanted if not shutil.which(settings.get(name, name)))
    if missing:
        raise SystemExit(
            "Not found: " + ", ".join(missing) + ". Install ffmpeg (macOS: brew install ffmpeg; "
            "Debian/Ubuntu: apt install ffmpeg), or set LIVE_CONNECTOR=off and WORK_MEDIA=off."
        )


def secret_root():
    from workbench.execution.credentials import DEFAULT_SECRET_ROOT, SECRET_ROOT_ENV

    return Path(os.environ.get(SECRET_ROOT_ENV) or DEFAULT_SECRET_ROOT).resolve()


def set_up_auth(settings, public, legal_root=ROOT / "config" / "legal"):
    """Required user login starts complete or not at all.

    Without this check the app would run with anonymous workspaces when a document is missing.
    """
    if settings.get("auth_mode", "off") != "required":
        return
    missing = []
    for key, name in LEGAL_FILES.items():
        path = Path(settings.get(key) or legal_root / name)
        path = path if path.is_absolute() else ROOT / path
        settings[key] = str(path)
        try:
            text = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            text = ""
        if not text:
            missing.append(f"{path} (your own text)")
    contact = settings.get("support_contact")
    if not isinstance(contact, str) or not contact.strip() or contact.startswith("your-"):
        missing.append("SUPPORT_CONTACT")
    allowed = ("tencent",) if public else ("tencent", "fake")
    if settings.get("sms_sender") not in allowed:
        missing.append("the five Tencent SMS values: " + ", ".join(ENV_SMS))
    if missing:
        raise SystemExit("User login is not ready. Still missing:\n- " + "\n- ".join(missing))
    if not settings.get("identity_key_path"):
        import secrets

        from workbench.entertainment.platform_connection_extension import owner_only_file

        path = secret_root() / "identity-key"
        owner_only_file(path, lambda: secrets.token_bytes(32))
        settings["identity_key_path"], settings["identity_key_id"] = str(path), "local-1"


def check_login_open(app, settings):
    """The app's own view after starting it: required really means required."""
    if settings.get("auth_mode") == "required" and (
        app.state.identity.mode != "required" or app.state.identity.legal_problems
    ):
        raise SystemExit("User login could not be opened, so the app was not started.")


def set_up_login(settings, origin):
    """Create this installation's own key and browser extension. Only when switched on."""
    value = settings.get("douyin_login", "off")
    if value not in ("on", "off"):
        raise SystemExit('"douyin_login" must be "on" or "off".')
    if value == "off":
        return
    from workbench.entertainment.platform_connection_extension import prepare_login

    prepare_login(
        settings,
        origin=origin,
        source=ROOT / "extensions" / "boban-douyin",
        target=ROOT / ".data" / "extension",
        secret_root=secret_root(),
    )


def check_public(origin, settings, demo):
    """A public address must never hand anonymous visitors a workspace."""
    if origin is None:
        return
    if urlsplit(origin).scheme != "https":
        raise SystemExit("--public-origin must be an https:// origin.")
    if demo:
        raise SystemExit("--demo is for this machine only; it cannot use --public-origin.")
    if settings.get("auth_mode") != "required":
        raise SystemExit("--public-origin needs USER_LOGIN=on (see the README).")


def set_up_brand(frontend, public, target=ROOT / ".data" / "frontend"):
    """Pages with this site's own name and icon. Other people must never see the defaults."""
    try:
        from workbench.entertainment import brand

        icon = brand.configured(brand.ICON_ENV)
        path = Path(icon).expanduser() if icon else None
        if path and not path.is_absolute():
            path = ROOT / path
        image = brand.read_icon(path)[1] if path else None
        default = (ROOT / "frontend" / "public" / "icon.svg").read_bytes()
        if public and not brand.rebranded(brand.NAME, image, default):
            raise SystemExit(
                "Before other people use this site, set your own APP_NAME and APP_ICON in .env "
                "(see the README)."
            )
        return brand.branded_frontend(frontend.resolve(), target, brand.NAME, path), brand.NAME
    except ValueError as error:
        raise SystemExit(str(error)) from None


def data_source(settings, demo):
    """Factories for create_app. Nothing is connected unless the settings name a source."""
    if demo:
        from workbench.entertainment.demo import DemoLiveProviders, DemoProviders

        return {"provider_factory": DemoProviders, "live_provider_factory": DemoLiveProviders}
    name = settings.get("data_provider", "none")
    if name == "tikhub":
        from workbench.entertainment.tikhub import TikHubProviders

        return {"provider_factory": TikHubProviders}
    if name != "none":
        raise SystemExit(f'Unknown "data_provider": {name!r}. Use "none" or "tikhub".')
    return {}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="invented data, nothing external")
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--data-root", type=Path)
    parser.add_argument("--settings", type=Path)
    parser.add_argument("--frontend-root", type=Path, default=ROOT / "frontend/dist-entertainment")
    parser.add_argument("--public-origin", help="HTTPS origin of your reverse proxy")
    parser.add_argument("--in-container", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.in_container and args.public_origin:
        raise SystemExit("The container is for this machine only; see the README.")
    if not args.demo:
        load_env(ROOT / ".env")
    settings = load_settings(args.settings, args.demo)
    check_public(args.public_origin, settings, args.demo)
    if not args.demo:
        check_media_tools(settings)
        set_up_auth(settings, bool(args.public_origin))
        set_up_login(settings, args.public_origin or f"http://127.0.0.1:{args.port}")
    if not (args.frontend_root / "entertainment.html").is_file():
        raise SystemExit("Frontend not built. Run: cd frontend && npm ci && npm run build")
    frontend, name = set_up_brand(args.frontend_root, bool(args.public_origin))
    if settings.get("knowledge_root"):
        path = Path(settings["knowledge_root"])
        settings["knowledge_root"] = str(path if path.is_absolute() else ROOT / path)
    data_root = (args.data_root or ROOT / ".data" / ("demo" if args.demo else "local")).resolve()

    import uvicorn

    from workbench.entertainment.api import create_app

    options = data_source(settings, args.demo)
    app = create_app(
        data_root,
        port=args.port,
        frontend_root=frontend,
        settings=settings,
        public_origin=args.public_origin,
        **options,
    )
    if not args.demo:
        from workbench.entertainment.feishu import install_alerts

        check_login_open(app, settings)
        install_alerts()
    print(f"{name}: http://127.0.0.1:{args.port}" + ("  (demo data)" if args.demo else ""),
          flush=True)
    if not args.demo:
        print("\n".join(status_lines(settings)), flush=True)
    uvicorn.run(
        # Inside the container only; docker-compose.yml publishes it to this machine alone.
        app, host="0.0.0.0" if args.in_container else "127.0.0.1", port=args.port, access_log=False, log_level="warning",
        proxy_headers=True, forwarded_allow_ips="127.0.0.1",
    )


if __name__ == "__main__":
    main()
