"""「移除这个账号」：只归档自己工作区里的一个账号（方案 A）。

和「一键初始化」用同一套归档（workspace_archive）：这个账号的业务行原样复制进镜像表（带
``archive_reset_id``，reset_id 以 ``account-`` 开头）后从原表删除，自有文件挪进
``workspace-archive/<reset_id>/items/<n>``，索引表记一行。应用代码从不读镜像表，所以移除后
读不到，重新接入同一个账号从头开始。注销账号时随工作区的其它归档一起删除。

范围（全部按 owner 限定，绝不碰别的工作区里同一个抖音号）：

- ``documents`` / ``revisions``：id 是账号键（账号、画像、今晚方案、采集进度、分析结果、
  观众记忆 audience-notes / audience-memory、校准、用量……）；kind 以 ``:<账号键>`` 结尾
  （作品证据、证据快照、素材来源、转写、分析诊断）；payload.account_id 是这个账号（播前记录、
  助理对话、开播尝试……）；id 是这个账号某一场的场次号（场次观众台账 live-audience 等）。
  当前账号指针 ``workspace/current`` 不归档，改指向下一个账号。
- 场次：``live_sessions``（account_id）及 trial.SESSION_TABLES 的 8 张场次表（session_id）。
- ``speaker_voiceprints``、``platform_connections``（account_id）：归档时清空密文，
  登录凭据随原行删除，并通知断开监听者。
- 文件：``media/<sha256(owner:账号键)[:24]>``（作品素材）、``live-media/<场次号>``、
  ``review-diagnostics/<复盘号>``；场次号/复盘号若别的工作区也有同名的，不算本工作区独占，保留原处
  （与初始化相同）。

先挪文件再写库：索引行先写（未归档行），文件逐个挪走；任何一步失败就把已挪的文件挪回原处、删掉
索引行，原数据不变。数据库部分在一个写事务里完成。进程恰好在挪完文件、写库之前结束的，下次启动时
``recover_interrupted`` 把文件挪回原处并删掉那条未完成的索引行。

开始前：陪跑中/收尾中（含复盘整理）拒绝；这个账号正在跑的后台工作（画像分析、播前建议、播前对话
和助理、画像校准）先取消并等它结束，抽连接验证也先停掉，避免结果写回已移除的账号。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .account_origin import is_system_pick
from .service import ServiceError
from .store import now
from .trial import SESSION_TABLES
from .workspace_archive import (
    ARCHIVE_FILES_ROOT,
    append_archive_files,
    copy_selected_rows,
    drop_archive_record,
    finish_archive_record,
    record_archive,
    staged_path,
    unfinished_archives,
)
from .workspace_reset import WorkspaceResetError, bind_lease, capture_lease
from .workspace_reset_files import _rename_noreplace

log = logging.getLogger(__name__)

RESET_PREFIX = "account-"
BUSY_MESSAGE = "先停止陪跑，等复盘整理完再移除。"
# Same wording as service.account (ux-copy: no 「工作区」 in user-facing text).
ACCOUNT_GONE = "这个账号已经不在列表里了（可能被删除或资料被清空），请刷新页面后重新选一个账号。"
# Threads an analysis starts that may still run after its task was cancelled (downloads
# write a temporary file into the account's media folder).
ANALYSIS_THREAD_KINDS = frozenset({"media_download", "frame_validation"})
# Background work a finished session starts (live.py finish): it writes the account's rows.
CLOSING_KINDS = frozenset({"live_portrait", "viewer_notes"})
SAFE_ID = re.compile(r"[a-zA-Z0-9_-]{1,128}")

# documents / revisions rows of one account (params: key, ":"+key, ":"+key, key, sessions json,
# dialogue session ids json). The last clause: 播前对话的请求记录（prelive-dialogue-request）keep
# the saved tonight plan but only the dialogue session id, not the account.
DIALOGUE_SESSION_KIND = "prelive-dialogue-session"
DIALOGUE_REQUEST_KIND = "prelive-dialogue-request"
DOCUMENT_WHERE = (
    "kind!='workspace' AND (id=? OR substr(kind,-length(?))=? OR "
    "(json_valid(payload) AND json_extract(payload,'$.account_id')=?) OR "
    "id IN (SELECT value FROM json_each(?)) OR "
    f"(kind='{DIALOGUE_REQUEST_KIND}' AND json_valid(payload) AND "
    "json_extract(payload,'$.dialogue_session_id') IN (SELECT value FROM json_each(?))))"
)


def _utc():
    return datetime.now(UTC).isoformat()


ARCHIVE_ID = re.compile(r"account-[a-f0-9]{32}")
OWNED_SOURCE = re.compile(
    r"(?:media/[a-f0-9]{24}|(?:live-media|review-diagnostics)/[a-zA-Z0-9_-]{1,128})"
)


def recover_interrupted(store):
    """At start-up (controller only): a removal that stopped after its index row and file moves
    but before its rows were archived (the process ended in between) is undone — each moved
    file goes back to where it was and the index row is dropped. The account's rows were never
    touched, so the account is exactly as before. Returns how many removals were undone."""
    with store.connection() as db:
        rows = unfinished_archives(db, RESET_PREFIX)
    root, undone = store.root, 0
    for owner, reset_id, files_json in rows:
        if not ARCHIVE_ID.fullmatch(reset_id or ""):
            continue
        try:
            files = json.loads(files_json or "[]")
        except ValueError:
            log.error("interrupted account removal has an unreadable file list; left as is")
            continue
        clean = True
        for index, item in reversed(list(enumerate(files))):
            source = item.get("source") if isinstance(item, dict) else None
            if not (isinstance(source, str) and OWNED_SOURCE.fullmatch(source)):
                clean = False
                continue
            archived = staged_path(reset_id, index)
            if not (root / archived).exists() and not (root / archived).is_symlink():
                continue  # never moved
            if (root / source).exists() or (root / source).is_symlink():
                clean = False
                continue
            try:
                AccountRemoval._rename(root, archived, source)
            except OSError:
                clean = False
        if not clean:
            log.error("interrupted account removal could not put every file back; left as is")
            continue
        folder = root / ARCHIVE_FILES_ROOT / reset_id
        for leftover in (folder / "items", folder):
            try:
                leftover.rmdir()
            except OSError:
                pass
        try:
            with bind_lease(capture_lease(store, owner)), store.connection(True) as db:
                drop_archive_record(db, owner, reset_id)
        except (WorkspaceResetError, sqlite3.Error):
            # Files are back; a leftover index row only lists folders that no longer exist.
            log.error("interrupted account removal: index row not dropped")
            continue
        undone += 1
    return undone


class AccountRemoval:
    def __init__(self, service, live, review=None, *, stop_timeout=15.0):
        self.service, self.live, self.review = service, live, review
        self.store = service.store
        self.stop_timeout = stop_timeout

    # -- checks ------------------------------------------------------------------------------

    @staticmethod
    def _busy(closing=False):
        # Literal codes so build_catalog registers them (BB-ACC-…).
        if closing:
            return ServiceError("account_closing", BUSY_MESSAGE, 409)
        return ServiceError("account_live_running", BUSY_MESSAGE, 409)

    def _require_idle(self, owner, key):
        from .trial import TrialController

        active = TrialController.live_active()
        latest = self.live.store.latest(owner, key)
        if latest and latest.get("status") in active:
            raise self._busy()
        try:
            self.live.require_capture_drained(owner, account=key)
        except ServiceError:
            raise self._busy() from None

        def mine(sid):
            return (self.live.store.get(owner, sid) or {}).get("account_id") == key

        running = [k for k, task in list(self.live.tasks.items()) if not task.done()]
        if getattr(self.live, "workers", None) is not None:
            sids = self.live.workers.running_sids(owner) | self.live.workers.closing_sids(owner)
            running += [(owner, sid) for sid in sids]
        advice = getattr(self.live, "advice", None)
        running += [k for k, task in list(getattr(advice, "tasks", {}).items()) if not task.done()]
        running += [
            k for k, task in list(getattr(self.review, "tasks", {}).items()) if not task.done()
        ]
        if any(k[0] == owner and mine(k[1]) for k in running):
            raise self._busy(closing=True)
        if self._closing_work(owner, key, mine):
            raise self._busy(closing=True)

    def _account_tasks(self, owner, key):
        """Unfinished background work of this account that writes its rows: the portrait
        analysis (service.tasks), preparation suggestions, the prelive dialogue and agent, and
        the portrait calibration. Their keys all start with (owner, account key)."""
        holders = [self.service.tasks]
        for name in ("suggestions", "prelive", "agent", "calibration"):
            tasks = getattr(getattr(self.service, name, None), "tasks", None)
            if isinstance(tasks, dict):
                holders.append(tasks)
        return [
            task
            for tasks in holders
            for k, task in list(tasks.items())
            if isinstance(k, tuple) and k[:2] == (owner, key) and not task.done()
        ]

    async def _stop_analysis(self, owner, key):
        """A portrait analysis (and any other background work) of this account is stopped
        first, so nothing it produces is written back after the account is archived. Their
        own cancel handling (one last status write) lands before the archive and goes with it."""
        tasks = self._account_tasks(owner, key)
        for task in tasks:
            task.cancel()
        if tasks:
            _, pending = await asyncio.wait(set(tasks), timeout=self.stop_timeout)
            if pending:
                raise ServiceError("account_analysis_stopping", "正在停止分析，请稍后再试。", 409)
        # Threads can outlive their task (a download keeps writing into the media folder).
        await self._wait_media_threads(owner, key)

    def _media_threads(self, owner, key):
        """Download / frame-check threads writing into this account's media folder (their kind
        is ``<kind>@m:<digest>``, see media.thread_kind); other accounts' threads don't count."""
        tag = "m:" + self._media_digest(owner, key)
        return [
            r
            for r in self.service.registry.pending(owner)
            if r.kind.partition("@")[0] in ANALYSIS_THREAD_KINDS and r.kind.partition("@")[2] == tag
        ]

    async def _wait_media_threads(self, owner, key):
        deadline = time.monotonic() + self.stop_timeout
        while self._media_threads(owner, key):
            if time.monotonic() >= deadline:
                raise ServiceError("account_analysis_stopping", "正在停止分析，请稍后再试。", 409)
            await asyncio.sleep(0.05)

    @staticmethod
    def _media_digest(owner, key):
        return hashlib.sha256((owner + ":" + key).encode()).hexdigest()[:24]

    def _closing_work(self, owner, key, mine):
        """Work started when a session of this account ended (直播画像, 跨场观众记忆): registered
        as ``live_portrait@<sid>`` / ``viewer_notes@<sid>``. It writes this account's rows, so the
        account counts as still closing until it is done."""
        for resource in self.service.registry.pending(owner):
            kind, _, sid = resource.kind.partition("@")
            if kind in CLOSING_KINDS and sid and mine(sid):
                return True
        return False

    async def _stop_connection(self, owner, key):
        connections = getattr(self.service, "connections", None)
        task = (getattr(connections, "tasks", None) or {}).get((owner, key))
        if task is None or task.done():
            return
        task.cancel()
        _, pending = await asyncio.wait({task}, timeout=self.stop_timeout)
        if pending:  # same as an analysis that does not stop: nothing archived, try again
            raise ServiceError("account_analysis_stopping", "正在停止分析，请稍后再试。", 409)

    # -- files -------------------------------------------------------------------------------

    def _owned_paths(self, db, owner, key, sessions):
        paths = ["media/" + hashlib.sha256((owner + ":" + key).encode()).hexdigest()[:24]]
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        reviews = []
        if "live_reviews" in tables and sessions:
            reviews = [
                r[0]
                for r in db.execute(
                    "SELECT id FROM live_reviews WHERE owner=? AND session_id IN "
                    "(SELECT value FROM json_each(?))",
                    (owner, json.dumps(sessions)),
                )
            ]
        for root, table, values in (
            ("live-media", "live_sessions", sessions),
            ("review-diagnostics", "live_reviews", reviews),
        ):
            for value in values:
                if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
                    continue
                # These folders are named without the owner: a name another workspace also
                # uses is not provably ours and stays where it is (like 一键初始化).
                if db.execute(
                    f"SELECT 1 FROM {table} WHERE id=? AND owner<>? LIMIT 1", (value, owner)
                ).fetchone():
                    continue
                paths.append(root + "/" + value)
        result = []
        for relative in paths:
            current = self.store.root
            for part in Path(relative).parts:
                current = current / part
                if current.is_symlink():
                    raise ServiceError(
                        "account_remove_files_unsafe",
                        "这次没能移除，原来的资料都还在，请重试。",
                        409,
                    )
            if current.exists():
                result.append(relative)
        return result

    @staticmethod
    def _rename(root, source, target):
        source_dir = os.open(root / Path(source).parent, os.O_RDONLY | os.O_DIRECTORY)
        target_dir = os.open(root / Path(target).parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            _rename_noreplace(source_dir, Path(source).name, target_dir, Path(target).name)
            os.fsync(source_dir)
            os.fsync(target_dir)
        finally:
            os.close(source_dir)
            os.close(target_dir)

    def _move_files(self, reset_id, paths, moved, start=0):
        """Move each path into the archive; every move that happened is appended to ``moved``
        (the caller owns the list, so it can put back exactly what moved on any failure)."""
        root = self.store.root
        for index, relative in enumerate(paths, start):
            target = staged_path(reset_id, index)
            (root / target).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._rename(root, relative, target)
            moved.append({"source": relative, "archived": target})

    def _restore_files(self, reset_id, moved):
        """Put moved files back. Returns False when one could not go back: the caller then keeps
        the index row, so recover_interrupted (next start) or 注销 still finds the file."""
        root = self.store.root
        complete = True
        for item in reversed(moved):
            try:
                self._rename(root, item["archived"], item["source"])
            except Exception:
                complete = False
                log.error("account removal could not put one file back")
        folder = root / ARCHIVE_FILES_ROOT / reset_id
        for leftover in (folder / "items", folder):
            try:
                leftover.rmdir()  # only when empty: a file that could not go back stays
            except OSError:
                pass
        return complete

    def _sweep_late_media(self, owner, key, reset_id, moved):
        """A thread of this account that outlived the wait could recreate its media folder after
        the archive. Move such a folder into the same archive and list it in the index row."""
        relative = "media/" + self._media_digest(owner, key)
        if not (self.store.root / relative).exists():
            return
        extra = []
        try:
            self._move_files(reset_id, [relative], extra, start=len(moved))
            with self.store.connection(True) as db:
                append_archive_files(db, owner, reset_id, extra)
        except Exception:
            log.error("account removal: a late media folder could not be archived")

    # -- the removal -------------------------------------------------------------------------

    async def remove(self, owner, key, *, still=None):
        """``still(account) -> bool`` (换一个, trial.py) is checked again inside the archive
        transaction: when it says no (the account was picked again meanwhile), nothing moves."""
        account = self.store.get(owner, "account", key)
        if not account:
            raise ServiceError("account_not_found", ACCOUNT_GONE, 404)
        self._require_idle(owner, key)
        await self._stop_analysis(owner, key)
        await self._stop_connection(owner, key)
        self._require_idle(owner, key)  # nothing may have started while we waited
        if self._account_tasks(owner, key):
            raise ServiceError("account_analysis_stopping", "正在停止分析，请稍后再试。", 409)
        # From here to the end of _archive nothing awaits, so no new work can start between.
        result = self._archive(owner, key, still)
        self.live.resolved.pop((owner, key), None)
        connections = getattr(self.service, "connections", None)
        for listener in list(getattr(connections, "disconnect_listeners", ())):
            try:
                listener(owner, key)  # live loops stop using this login at once
            except Exception:
                pass
        return result

    def _archive(self, owner, key, still=None):
        from .trial import TrialController

        active = TrialController.live_active()
        reset_id = RESET_PREFIX + uuid4().hex
        with self.store.connection() as db:
            sessions = self._sessions(db, owner, key)
            paths = self._owned_paths(db, owner, key, [sid for sid, _ in sessions])
        planned = [
            {"source": path, "archived": staged_path(reset_id, i)} for i, path in enumerate(paths)
        ]
        with self.store.connection(True) as db:
            # Written first (rows not archived yet), so files moved before a crash are still
            # found, and deleted with the workspace when it is deleted.
            record_archive(
                db,
                owner,
                reset_id,
                from_epoch=None,
                to_epoch=None,
                archived_at=_utc(),
                counts={},
                files=planned,
                rows_archived=False,
            )
        moved = []
        try:
            try:
                self._move_files(reset_id, paths, moved)
            except (OSError, ValueError) as error:  # WorkspaceResetError is a ValueError
                raise ServiceError(
                    "account_remove_files_failed", "这次没能移除，原来的资料都还在，请重试。", 409
                ) from error
            with self.store.connection(True) as db:
                account = db.execute(
                    "SELECT payload FROM documents WHERE owner=? AND kind='account' AND id=?",
                    (owner, key),
                ).fetchone()
                if not account or (still is not None and not still(json.loads(account[0]))):
                    raise ServiceError("account_not_found", ACCOUNT_GONE, 404)
                sessions = self._sessions(db, owner, key)
                if any(status in active for _, status in sessions):
                    raise self._busy()
                counts = self._move_rows(db, owner, key, reset_id, [sid for sid, _ in sessions])
                finish_archive_record(db, owner, reset_id, counts=counts, files=moved)
                current = self._next_current(db, owner, key)
        except BaseException:
            if self._restore_files(reset_id, moved):
                try:
                    with self.store.connection(True) as db:
                        drop_archive_record(db, owner, reset_id)
                except Exception:
                    log.error("account removal could not drop its archive record")
            else:
                # A file is still in the archive folder: keep the unfinished index row so
                # recover_interrupted puts it back at the next start (and 注销 deletes it).
                log.error("account removal left an unfinished archive for recovery")
            raise
        self._sweep_late_media(owner, key, reset_id, moved)
        return {"removed": key, "sessions": len(sessions), "current": current}

    @staticmethod
    def _sessions(db, owner, key):
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='live_sessions'"
        ).fetchone():
            return []
        result = []
        for sid, payload in db.execute(
            "SELECT id,payload FROM live_sessions WHERE owner=? AND account_id=?", (owner, key)
        ):
            try:
                status = json.loads(payload).get("status")
            except (TypeError, ValueError):
                status = None
            result.append((sid, status))
        return result

    @staticmethod
    def _move_rows(db, owner, key, reset_id, sids):
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        sessions = json.dumps(sids)
        in_sessions = "session_id IN (SELECT value FROM json_each(?))"
        suffix = ":" + key
        # Read before anything is deleted: this account's prelive dialogue sessions.
        dialogues = json.dumps(
            [
                r[0]
                for r in db.execute(
                    "SELECT id FROM documents WHERE owner=? AND kind=? AND json_valid(payload) "
                    "AND json_extract(payload,'$.account_id')=?",
                    (owner, DIALOGUE_SESSION_KIND, key),
                )
            ]
        )
        params = (key, suffix, suffix, key, sessions, dialogues)
        selection = [
            ("documents", DOCUMENT_WHERE, params),
            ("revisions", DOCUMENT_WHERE, params),
            ("live_sessions", "account_id=?", (key,)),
            *((table, in_sessions, (sessions,)) for table in SESSION_TABLES),
            ("speaker_voiceprints", "account_id=?", (key,)),
            ("platform_connections", "account_id=?", (key,)),
        ]
        counts = {}
        for table, where, params in selection:
            if table not in tables:
                continue
            copied = copy_selected_rows(db, owner, reset_id, table, where, params)
            deleted = db.execute(
                f"DELETE FROM {table} WHERE owner=? AND ({where})", (owner, *params)
            ).rowcount
            if copied != deleted:
                raise ServiceError(
                    "account_remove_incomplete", "这次没能移除，原来的资料都还在，请重试。", 409
                )
            counts[table] = copied
        return counts

    @staticmethod
    def _next_current(db, owner, key):
        """The most recently added own account becomes current; else a system-pick one (never
        one being replaced: 换一个 is removing it); else none."""
        row = db.execute(
            "SELECT payload FROM documents WHERE owner=? AND kind='workspace' AND id='current'",
            (owner,),
        ).fetchone()
        current = json.loads(row[0]) if row else None
        if not current or current.get("account_id") != key:
            return current.get("account_id") if current else None
        rest = []
        for rowid, payload in db.execute(
            "SELECT rowid,payload FROM documents WHERE owner=? AND kind='account'", (owner,)
        ):
            value = json.loads(payload)
            if value.get("id") == key or value.get("replaced_at"):
                continue
            rest.append(
                (not is_system_pick(value), str(value.get("confirmed_at") or ""), rowid, value)
            )
        rest.sort(key=lambda item: item[:3], reverse=True)
        if not rest:
            db.execute(
                "DELETE FROM documents WHERE owner=? AND kind='workspace' AND id='current'",
                (owner,),
            )
            return None
        successor = rest[0][3]["id"]
        db.execute(
            "UPDATE documents SET payload=? WHERE owner=? AND kind='workspace' AND id='current'",
            (
                json.dumps(
                    {
                        "account_id": successor,
                        "revision": current.get("revision", 0) + 1,
                        "updated_at": now(),
                    },
                    ensure_ascii=False,
                ),
                owner,
            ),
        )
        return successor
