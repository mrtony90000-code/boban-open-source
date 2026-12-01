"""Live worker process entry (step 1). It ships with the package.

    python -m workbench.entertainment.live_worker_entry --worker w1 \
        --data-root the data folder --settings-file the data folder/settings.json \
        --secret-root <private config dir> [--controller-url http://127.0.0.1:8899]

``scripts/run_entertainment.py --worker w1`` does the same for local use. The release script
replaces only the package directories and keeps ``scripts/``, so the systemd
worker unit must start this module, not the script.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
from pathlib import Path

from .brand import brand

ROOT = Path(__file__).resolve().parents[4]
PROTECTED_PORTS = {8792, 8892, 8897, 8898, 8899}


def configuration(data_root=None, secret_root=None, settings_file=None):
    """Settings, key folder and relative paths, resolved like scripts/run.py."""
    data_root = (data_root or ROOT / ".data/local").resolve()
    if secret_root:  # otherwise the same default as the main process
        os.environ["BOBAN_SECRET_ROOT"] = str(Path(secret_root).resolve())
    settings = json.loads((settings_file or data_root / "settings.json").read_text())
    for key in ("knowledge_root",):
        if settings.get(key):
            path = Path(settings[key])
            settings[key] = str(path if path.is_absolute() else ROOT / path)
    for key in ("ffmpeg",):
        resolved = shutil.which(settings.get(key, key))
        if not resolved:
            raise RuntimeError(f"{key}_missing")
        settings[key] = resolved
    return data_root, settings


def serve(data_root, settings, *, worker_id, port=None, controller_url, frontend_root=None):
    from .live_workers import WORKER_ID, enabled, port_for

    if not WORKER_ID.fullmatch(worker_id or ""):
        raise SystemExit("--worker 只接受 w1…w8")
    if not enabled(settings):
        # Exit 0: systemd (Restart=on-failure) does not loop; the next boban start retries.
        print("live_workers_enabled 未打开：工作进程不启动", flush=True)
        return
    port = port or port_for(worker_id)
    if not 1024 <= port <= 65535 or port in PROTECTED_PORTS:
        raise SystemExit("工作进程端口不可用")
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            raise RuntimeError("requested_port_already_in_use")
    import uvicorn

    from .api import create_app

    app = create_app(
        data_root,
        port=port,
        frontend_root=frontend_root,
        settings=settings,
        role="worker",
        worker_id=worker_id,
        controller_url=controller_url,
    )
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False, log_level="warning")


def main(argv=None):
    parser = argparse.ArgumentParser(description=brand("播伴AI 陪跑工作进程（第二阶段）"))
    parser.add_argument("--worker", required=True, metavar="ID", help="w1…w8")
    parser.add_argument("--port", type=int, help="默认 8900+编号")
    parser.add_argument("--controller-url", default="http://127.0.0.1:8899")
    parser.add_argument("--data-root", type=Path)
    parser.add_argument("--secret-root", type=Path)
    parser.add_argument("--settings-file", type=Path)
    parser.add_argument("--frontend-root", type=Path)
    args = parser.parse_args(argv)
    data_root, settings = configuration(args.data_root, args.secret_root, args.settings_file)
    serve(
        data_root,
        settings,
        worker_id=args.worker,
        port=args.port,
        controller_url=args.controller_url,
        frontend_root=args.frontend_root,
    )


if __name__ == "__main__":
    main()
