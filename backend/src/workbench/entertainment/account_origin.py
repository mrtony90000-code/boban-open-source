"""账号来源：系统帮找的体验账号。

「试看」不再是独立模块：它就是系统帮用户找一个正在开播的抖音主播账号，让用户先体验。和用户自己
填的账号唯一区别是账号由谁来找，用户可见的功能全部一致（完整画像、补全分析、人设档案、每周刷新、
播前准备和自动方案、陪跑、复盘称「你」、复盘带进画像和播前准备、正常移除、场次计数）。

标记：账号文档和它的场次（live_sessions.payload）带 ``account_source: "system_pick"``。旧数据的
``trial: true`` 是同一个意思：读的时候一律当系统帮找的账号（``is_system_pick``），启动时
``migrate_legacy`` 把旧标记改写成新标记（只改这一个字段，不删任何数据）。

只有真正跨账号的学习统计（技巧统计、采纳报告）继续排除这类账号，免得别人的直播间污染统计；直播统计、
直播画像、跨场观众记忆是这个账号自己的数据，照常做。
"""

from __future__ import annotations

import contextvars
import json
import logging

log = logging.getLogger(__name__)

SOURCE_KEY = "account_source"
SYSTEM_PICK = "system_pick"
LEGACY_KEY = "trial"
# The same test in SQL, for a JSON payload column (account documents and live_sessions rows).
SQL_IS_SYSTEM_PICK = (
    "(json_extract({col},'$.trial') IS 1 "
    "OR json_extract({col},'$.account_source') IS 'system_pick')"
)


def is_system_pick(value):
    """An account (or one of its sessions) the system found for the user."""
    return isinstance(value, dict) and (
        value.get(SOURCE_KEY) == SYSTEM_PICK or value.get(LEGACY_KEY) is True
    )


def marker(value):
    """The fields a session (or a new account) copies from ``value``: the new marker only."""
    return {SOURCE_KEY: SYSTEM_PICK} if is_system_pick(value) else {}


def without_marker(value):
    """``value`` without any system-pick marker (an account the user confirmed as their own)."""
    return {k: v for k, v in value.items() if k not in (SOURCE_KEY, LEGACY_KEY)}


def migrate_legacy(store):
    """Rewrite the old ``trial: true`` marker as ``account_source: "system_pick"`` on account
    documents and live_sessions rows. Only that one field changes; nothing is deleted. Each
    workspace is written under its own lease (a workspace being reset is skipped and done at
    the next start). Idempotent; returns {"accounts": n, "sessions": n}."""
    from .workspace_reset import WorkspaceResetError, bind_lease, capture_lease

    done = {"accounts": 0, "sessions": 0}
    with store.connection() as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        owners = {
            r[0]
            for r in db.execute(
                "SELECT DISTINCT owner FROM documents WHERE kind='account' AND json_valid(payload) "
                "AND json_extract(payload,'$.trial') IS NOT NULL"
            )
        }
        if "live_sessions" in tables:
            owners |= {
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT owner FROM live_sessions WHERE json_valid(payload) "
                    "AND json_extract(payload,'$.trial') IS NOT NULL"
                )
            }
    rewrite = (
        "json_remove(CASE WHEN json_extract(payload,'$.trial') IS 1 THEN "
        "json_set(payload,'$.account_source','system_pick') ELSE payload END,'$.trial')"
    )

    def one(owner):
        try:
            lease = capture_lease(store, owner)
        except WorkspaceResetError:
            return
        with bind_lease(lease), store.connection(True) as db:
            done["accounts"] += db.execute(
                f"UPDATE documents SET payload={rewrite} WHERE owner=? AND kind='account' "
                "AND json_valid(payload) AND json_extract(payload,'$.trial') IS NOT NULL",
                (owner,),
            ).rowcount
            if "live_sessions" in tables:
                done["sessions"] += db.execute(
                    f"UPDATE live_sessions SET payload={rewrite} WHERE owner=? "
                    "AND json_valid(payload) AND json_extract(payload,'$.trial') IS NOT NULL",
                    (owner,),
                ).rowcount

    for owner in sorted(owners):
        try:
            # A fresh context: no other workspace lease may be bound around this one.
            contextvars.Context().run(one, owner)
        except Exception:  # noqa: BLE001 - the old marker is still read; retried next start
            log.warning("system pick marker migration failed for one workspace", exc_info=True)
    if done["accounts"] or done["sessions"]:
        log.info("system pick marker migrated: %s", json.dumps(done))
    return done
