"""Single-use verification orchestration; task results remain bound to their original lease."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from .platform_connection_crypto import ConnectionCrypto
from .platform_connection_identity import OfficialIdentityResolver
from .platform_connection_extension import load_extension
from .platform_connection_models import ConnectionError
from .platform_connection_store import ConnectionStore
from .workspace_reset import OwnerLease, WorkspaceResetError, bind_lease, check_lease


class ConnectionService:
    def __init__(
        self, store, settings, *, public_origin=None, port=8899, identity=None, crypto=None
    ):
        self.store, self.settings = store, settings
        self.registry = store.registry
        self.identity = identity or OfficialIdentityResolver(store)
        self.origin = public_origin or f"http://127.0.0.1:{port}"
        self.crypto = self.extension = None
        # Off by default: nothing is loaded, so a login saved earlier cannot be decrypted.
        if settings.get("douyin_login", "off") == "on":
            self.crypto = crypto or ConnectionCrypto.from_file(
                Path(settings["douyin_connection_key_path"]),
                settings.get("douyin_connection_key_id", ""),
                store.root,
            )
            self.extension = load_extension(
                Path(settings["douyin_extension_root"]), self.origin
            )
        self.records = ConnectionStore(
            store, self.extension.extension_id if self.extension else None
        )
        self.tasks = {}
        self.installation = self.extension.installation() if self.extension else None
        # Called as fn(owner, account_id) right after a disconnect clears the credential, so
        # live sessions stop using the streamer's login at once (live_gift_auth).
        self.disconnect_listeners = []

    @property
    def enabled(self):
        return self.crypto is not None and self.extension is not None

    def read(self, owner, account_id, attempt_id=None):
        return self.records.read(
            owner,
            account_id,
            enabled=self.enabled,
            attempt_id=attempt_id,
            installation=self.installation,
            identity_available=self.identity.configured and self.crypto is not None,
        )

    def create(self, owner, account_id, request):
        if not self.enabled:
            raise ConnectionError("connection_verification_disabled", 409)
        if not self.identity.configured or self.crypto is None:
            raise ConnectionError("connection_key_unavailable", 503)
        submission = self.records.create(
            owner, account_id, request, identity_available=True, purpose="connect_verified"
        )
        old = self.tasks.get((owner, account_id))
        if old:
            old.cancel()
        return dict(view=self.read(owner, account_id), submission=submission)

    def cancel(self, owner, account_id, attempt_id, request):
        self.records.cancel(owner, account_id, attempt_id, request)
        task = self.tasks.get((owner, account_id))
        if task:
            task.cancel()
        return self.read(owner, account_id)

    def disconnect(self, owner, account_id, request):
        self.records.disconnect(owner, account_id, request)
        task = self.tasks.get((owner, account_id))
        if task:
            task.cancel()
        for listener in list(self.disconnect_listeners):
            try:
                listener(owner, account_id)
            except Exception:
                pass  # the stored credential is already gone; live loops re-check it too
        return self.read(owner, account_id)

    async def ingest(self, request):
        if not self.enabled:
            raise ConnectionError("connection_verification_disabled", 409)
        preview = request.preview
        if not preview or not (
            preview.nickname
            or preview.handle
            or (preview.profile_url and "/user/" in preview.profile_url)
        ):
            raise ConnectionError("connection_preview_unavailable", 409)
        locator = self.records.locate(request.capability)
        gate = getattr(self, "owner_gate", None)
        if gate is not None and not gate(locator["owner"]):
            # Disabled/deleting workspace: the extension bypasses the HTTP middleware.
            raise ConnectionError("connection_workspace_unavailable", 403)
        lease = OwnerLease(locator["owner"], locator["epoch"])
        with bind_lease(lease), self.registry.registration_barrier():
            check_lease(self.store, lease)
            busy = (
                any(key[0] == lease.owner and not task.done() for key, task in self.tasks.items())
                or sum(not task.done() for task in self.tasks.values()) >= 2
            )
            snapshot = self.records.consume(locator, request, busy=busy)
            if busy:
                raise ConnectionError("connection_verification_busy", 429)
            key = (lease.owner, snapshot["account_id"])
            task = asyncio.create_task(self._verify(lease, snapshot, request.cookie))
            try:
                self.registry.track_task(task, lease, kind="connection_verification")
            except BaseException:
                task.cancel()
                self.records.finish(snapshot, "registration_failed", failed=True)
                raise
            self.tasks[key] = task
            task.add_done_callback(
                lambda done: self.tasks.pop(key, None) if self.tasks.get(key) is done else None
            )
            return dict(
                receipt_id=snapshot["receipt_id"],
                attempt_id=snapshot["attempt_id"],
                state="validating",
            )

    async def _verify(self, lease, snapshot, cookie):
        try:
            with bind_lease(lease):
                self.records.active(snapshot)
                if not self.enabled:
                    raise ConnectionError("connection_verification_disabled", 409)
                async with asyncio.timeout(max(0, snapshot["validation_deadline"] - time.time())):
                    identity = await self.identity.resolve(cookie, lease)
                self.records.active(snapshot)
                if not self.enabled:
                    raise ConnectionError("connection_verification_disabled", 409)
                self.records.commit_verified(snapshot, identity, cookie, self.crypto)
        except asyncio.CancelledError:
            self._fail(snapshot, "interrupted")
        except TimeoutError:
            self._fail(snapshot, "connection_upstream_timeout")
        except ConnectionError as error:
            self._fail(snapshot, error.code)
        except WorkspaceResetError:
            pass
        except Exception:
            # Never stringify arbitrary provider exceptions or payloads.
            self._fail(snapshot, "connection_upstream_unavailable")
        finally:
            cookie = ""

    def _fail(self, snapshot, code):
        try:
            self.records.finish(snapshot, code, failed=True)
        except (WorkspaceResetError, ConnectionError):
            pass

    async def check(self, owner, account_id, request):
        if not self.enabled or self.crypto is None:
            raise ConnectionError("connection_verification_disabled", 409)
        lease = self.records.lease(owner)
        key = (owner, account_id)
        if any(k[0] == owner and not t.done() for k, t in self.tasks.items()):
            raise ConnectionError("connection_verification_busy", 429)
        cookie = ""
        task = asyncio.current_task()
        finished = False
        check_handle = None
        snapshot = None
        try:
            with self.registry.registration_barrier():
                snapshot, account, cookie = self.records.credential(
                    owner, account_id, request, self.crypto
                )
                check_handle = self.registry.track_resource(
                    lease, kind="connection_check", stop=task.cancel, done=lambda: finished
                )
                self.tasks[key] = task
            async with asyncio.timeout(10):
                identity = await self.identity.resolve(cookie, lease)
            if identity["uid"] != account["uid"] or (
                identity.get("sec_uid") is not None
                and identity["sec_uid"] != account.get("sec_uid")
            ):
                self.records.check_credential_current(
                    snapshot, expired=True, code="connection_identity_mismatch"
                )
                raise ConnectionError("connection_identity_mismatch", 409)
            self.records.check_credential_current(snapshot)
            return dict(view=self.read(owner, account_id), valid=True)
        except ConnectionError as error:
            if snapshot is not None and error.code == "connection_session_expired":
                self.records.check_credential_current(snapshot, expired=True)
            raise
        except TimeoutError:
            raise ConnectionError("connection_upstream_timeout", 504) from None
        finally:
            cookie = ""
            finished = True
            if check_handle is not None:
                check_handle.release()
            if self.tasks.get(key) is task:
                self.tasks.pop(key, None)

    def recover(self, owner):
        self.records.recover(owner)
