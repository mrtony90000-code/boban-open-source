"""Admin accounts are created only here, on the server.

    backend/.venv/bin/python scripts/admin.py create --role super
    ... list | disable --admin-id ID | enable --admin-id ID | reset-totp --admin-id ID

``create`` asks for the phone number on the terminal (never as a command-line argument, so it
stays out of shell history and process lists) and prints the TOTP secret, its otpauth URI and
ten recovery codes **once**. Bind the secret in an authenticator app, store the recovery codes
offline. Nothing here prints a full phone number.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

from ..brand import brand
from workbench.execution.credentials import DEFAULT_SECRET_ROOT, SECRET_ROOT_ENV

from .admin_auth import ROLES, AdminAuth
from .errors import IdentityError
from .service import IdentityService


REPOSITORY = Path(__file__).resolve().parents[5]


def _service(data_root: Path, settings_file: Path | None) -> IdentityService:
    path = settings_file or data_root / "settings.json"
    settings = json.loads(path.read_text()) if path.exists() else {}
    if not settings.get("identity_key_path"):
        # The key the start script creates when user login is switched on.
        root = Path(os.environ.get(SECRET_ROOT_ENV) or DEFAULT_SECRET_ROOT).resolve()
        if not (root / "identity-key").is_file():
            raise SystemExit("还没有登录密钥：先在 .env 里开启 USER_LOGIN，启动一次再创建管理员。")
        settings.update(identity_key_path=str(root / "identity-key"), identity_key_id="local-1")
    # The CLI talks to the identity database only; the business path is never opened here.
    return IdentityService(data_root, settings, data_root / "entertainment.sqlite3", public=False)


def _print_secret(result: dict) -> None:
    print(f"admin_id: {result['admin_id']}")
    if "phone_masked" in result:
        print(f"手机号: {result['phone_masked']}  角色: {result['role']}")
    print("\n请在验证器 App 里添加（只显示这一次）：")
    print(f"  密钥: {result['totp_secret']}")
    print(f"  链接: {result['otpauth_uri']}")
    print("\n恢复码（每个只能用一次，离线保存，只显示这一次）：")
    for code in result["recovery_codes"]:
        print(f"  {code}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=brand("播伴AI 管理员账号"))
    parser.add_argument("--data-root", type=Path, default=REPOSITORY / ".data" / "local")
    parser.add_argument("--settings-file", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create")
    create.add_argument("--role", choices=ROLES, required=True)
    sub.add_parser("list")
    for name in ("disable", "enable", "reset-totp"):
        sub.add_parser(name).add_argument("--admin-id", required=True)
    args = parser.parse_args(argv)
    if not args.data_root.is_dir():
        raise SystemExit("没有找到数据目录：先启动一次，或用 --data-root 指定。")
    auth = AdminAuth(_service(args.data_root.resolve(), args.settings_file))
    try:
        if args.command == "create":
            phone = getpass.getpass("管理员手机号（输入不回显）：")
            _print_secret(auth.create(phone, args.role))
        elif args.command == "list":
            for row in auth.list_admins():
                print(json.dumps(row, ensure_ascii=False))
        elif args.command == "reset-totp":
            _print_secret(auth.reset_totp(args.admin_id))
        else:
            auth.set_status(args.admin_id, "disabled" if args.command == "disable" else "active")
            print("ok")
    except (ValueError, IdentityError) as error:
        print(f"失败：{getattr(error, 'code', None) or error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
