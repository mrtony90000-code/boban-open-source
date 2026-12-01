#!/usr/bin/env python3
"""Create and manage administrators on this server. Example: scripts/admin.py create --role super"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))

from workbench.entertainment.identity.admin_cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
