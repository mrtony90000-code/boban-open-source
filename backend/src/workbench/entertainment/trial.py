"""Onboarding progress, and trying the product with a streamer who is live now."""

import asyncio
import logging
import re
from datetime import UTC, datetime, timedelta

from .account_origin import is_system_pick
from .providers import ProviderError
from .room_finder import RoomFinder
from .service import ServiceError
from .store import now

log = logging.getLogger(__name__)

REPLACED_KEEP_DAYS = 30

TIP_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")

SESSION_TABLES = (
    "live_events",
    "live_transcripts",
    "live_audio_assets",
    "live_advice_state",
    "live_advice_rounds",
    "live_operator_actions",
    "live_reviews",
    "review_applications",
)


class TrialController:
    removal = None
    review = None

    def __init__(self, service, live, **_):
        self.service, self.live, self.store = service, live, service.store
        self.finder = RoomFinder(service.settings, live.provider, service.store.root)
        self._locks = {}

    @staticmethod
    def live_active():
        from .live import ACTIVE

        return ACTIVE | {"stopping", "starting"}

    def enabled(self):
        return self.finder.enabled()

    def require_enabled(self):
        if not self.enabled():
            raise ServiceError("trial_disabled", "找直播间的功能没有开启。", 404)

    def auto_portrait(self, owner, account):
        """Never automatic here: an analysis costs money, so the user starts it."""
        return None

    def portrait_for(self, account):
        return None

    async def rooms(self, owner):
        self.require_enabled()
        await self._remove_old(owner)
        return await self.finder.rooms()

    async def start(self, owner, room_id):
        """Add a listed streamer who is still live as the one "found for you" account."""
        from .tikhub import limits

        self.require_enabled()
        cost = sum(limits(f"dy_lookup_profile_{name}")[0] for name in ("app", "web"))
        profile = await self.finder.verified(
            room_id, lambda sec: self.service.providers.lookup_profile(owner, sec), cost
        )
        stored = self.store.put(owner, "candidate", profile["id"], profile)
        return await self.confirm(owner, profile["id"], expected=stored)

    async def lookup(self, owner, query):
        """A typed Douyin ID or profile link: the account, and whether it is live now."""
        from . import douyin_lookup
        from .account_lookup import douyin_input

        self.require_enabled()
        try:
            kind, value = douyin_input(query or "")
        except ValueError:
            kind, value = "invalid", ""
        if kind not in ("handle", "share_url", "sec_uid"):
            raise ServiceError(
                "trial_lookup_query",
                "请填抖音号，或粘贴主播主页的链接（昵称可能重名，这里不按昵称找）。",
                400,
            )
        providers = self.service.providers
        try:
            async with asyncio.timeout(20):
                if kind == "handle":
                    found = await douyin_lookup.handle_exact(providers, owner, value, {})
                else:
                    if kind == "share_url":
                        value = await douyin_lookup.share_target(providers, owner, value)
                    found = await douyin_lookup.lookup_profile(providers, owner, value)
        except (ProviderError, TimeoutError, LookupError):
            found = None
        if not found or found.get("platform") != "douyin" or not found.get("uid"):
            raise ServiceError(
                "trial_lookup_not_found",
                "没找到这个账号。请核对抖音号，或粘贴主播主页的分享链接再试。",
                404,
            )
        stored = self.store.put(owner, "candidate", found["id"], found)
        try:
            status = await asyncio.wait_for(self.live.provider.live_status(found), 10)
        except (ProviderError, TimeoutError, OSError, ValueError):
            status = {}
        live = {"live": True, "offline": False}.get(status.get("status"))
        shown = ("id", "nickname", "handle", "avatar_url", "follower_count")
        return {
            "candidate": {key: stored[key] for key in shown if stored.get(key) is not None},
            "live": live,
        }

    async def confirm(self, owner, candidate_id, *, expected=None, verified=None, platform=None):
        """Select a "found for you" account. Only one is kept: the earlier one stops first."""
        from .provenance import account_view

        if expected is not None and self.store.get(owner, "candidate", candidate_id) != expected:
            # Refused before any session is stopped.
            raise ServiceError(
                "candidate_changed", "候选资料尚未核对或已变化，请重新查询后再确认。"
            )
        keep = (verified or expected or {}).get("id") or candidate_id
        async with self._locks.setdefault(owner, asyncio.Lock()):
            for old in self._others(owner, keep):
                await self._stop_live(owner, old["id"])
            try:
                account = self.store.confirm_account(
                    owner,
                    candidate_id,
                    platform,
                    verified_profile=verified,
                    expected_candidate=expected,
                    system_pick=True,
                )
            except ValueError as error:
                if str(error) == "candidate_not_found":
                    raise ServiceError(str(error), "请先查询并选择账号。", 404) from None
                raise ServiceError(
                    str(error), "候选资料尚未核对或已变化，请重新查询后再确认。"
                ) from None
            for old in self._others(owner, account["id"]):
                self._replace(owner, old["id"])
        return account_view(account)

    def _others(self, owner, keep):
        return [
            account
            for account in self.store.list(owner, "account")
            if is_system_pick(account) and account["id"] != keep and not account.get("replaced_at")
        ]

    async def _stop_live(self, owner, key):
        from .live import ACTIVE

        latest = self.live.store.latest(owner, key)
        if latest and latest.get("status") in ACTIVE:
            await self.live.stop(owner, latest["id"], reason="account_switch")

    def _replace(self, owner, key):
        """Hide a replaced account; its records stay readable until ``_remove_old``."""
        account = self.store.get(owner, "account", key)
        if not account:
            return
        self.store.put(owner, "account", key, {**account, "replaced_at": now()})
        task = self.service.tasks.get((owner, key))
        if task is not None and not task.done():
            task.cancel()

    async def _remove_old(self, owner):
        """Opening the list also removes accounts replaced more than 30 days ago."""
        oldest = datetime.now(UTC) - timedelta(days=REPLACED_KEEP_DAYS)
        for account in self.store.list(owner, "account"):
            at = account.get("replaced_at")
            try:
                if not at or self.removal is None or datetime.fromisoformat(at) > oldest:
                    continue
                await self.removal.remove(
                    owner, account["id"], still=lambda value, at=at: value.get("replaced_at") == at
                )
            except ServiceError:
                continue  # still busy, or picked again: tried again next time
            except (TypeError, ValueError):
                log.warning("replaced account has no usable time")

    def progress(self, owner):
        value = self.store.get(owner, "onboarding", "progress") or {}
        return {
            "welcome_seen": value.get("welcome_seen") is True,
            "tour_done": value.get("tour_done") is True,
            "tips_seen": [t for t in value.get("tips_seen") or [] if isinstance(t, str)],
        }

    def save_progress(self, owner, request):
        """Only ever moves forward: seen stays seen, tips are a union."""
        current = self.progress(owner)
        tips = list(current["tips_seen"])
        for tip in request.tips_seen or []:
            if TIP_KEY.fullmatch(tip) and tip not in tips and len(tips) < 32:
                tips.append(tip)
        value = {
            "welcome_seen": current["welcome_seen"] or request.welcome_seen is True,
            "tour_done": current["tour_done"] or request.tour_done is True,
            "tips_seen": tips,
            "updated_at": now(),
        }
        self.store.put(owner, "onboarding", "progress", value)
        return self.progress(owner)

    async def close(self):
        return None
