"""Bundled Douyin / Kuaishou gift catalogs (id → name, price, combo, type).

Name priority for a gift event: the name carried in the platform frame, then this
catalog, then a visible placeholder with the raw id ("礼物#3447") — an unknown gift
is shown, never dropped. Prices: Douyin diamonds from the frame first, catalog second.
Kuaishou prices are 快币 from the web live room's gift panel; 快币 and
抖币 are both 1 元 = 10, so they share the ``diamonds`` slot and the tiers. Backpack /
fan-club gifts are not in that panel: their price stays unknown (None, not 0), except the few
hand-checked in ``refresh.KUAISHOU_EXTRA`` (5th row field ``basis``: free / 参考价, or
``verified_manual`` = read in the App, an actual price that lookup reports with no basis).
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLATFORMS = ("douyin", "kuaishou")
# 档位 for diamonds of one gift line (unit × count); the scale advice (A3) reads.
# The audience ledger's older 大/中/小 roll-call tiers (live_audience.GIFT_TIERS) are separate.
TIERS = (("top", 1000), ("big", 100), ("mid", 10), ("small", 0))
TIER_LABELS = {"small": "小", "mid": "中", "big": "大", "top": "顶"}
# What one unit of a catalog price is called on the page (both are 1 元 = 10 units).
UNITS = {"douyin": "钻", "kuaishou": "快币"}
CURRENCIES = {"douyin": "douyin_diamond", "kuaishou": "kuaishou_coin"}
# A catalog row's optional 5th field: how the price is known when it is not a panel price
# free_unofficial: a free gift (0, never income); reference_unofficial: a
# third-party price list's price (shown as 参考价). None: an official panel price.
# ``verified_manual`` (read in the App by a person) is an actual price: it is left out of
# PRICE_BASES on purpose, so lookup reports basis None and it reads like a panel price.
PRICE_BASES = ("free_unofficial", "reference_unofficial")


def unit(platform):
    return UNITS.get(platform, "钻")


def tier(diamonds):
    if type(diamonds) is not int or diamonds < 0:
        return None
    return next(name for name, floor in TIERS if diamonds >= floor)


def by_name(platform, name):
    """Catalog row for a gift name. Several ids can share a name (Kuaishou 「赞」 is 147, 201
    and 12959): the lowest id with a price wins, else the lowest id."""
    if not isinstance(name, str) or not name.strip():
        return None
    index = _names(platform)
    gift_id = index.get(name.strip())
    if gift_id is None:
        return None
    return {"gift_id": int(gift_id), **lookup(platform, gift_id)}


@cache
def _names(platform):
    index, priced = {}, set()
    for key, row in sorted(
        catalog(platform).get("gifts", {}).items(), key=lambda item: int(item[0])
    ):
        if isinstance(row, list) and row and isinstance(row[0], str):
            has_price = len(row) > 1 and type(row[1]) is int and row[1] >= 0
            if row[0] not in index or (has_price and row[0] not in priced):
                index[row[0]] = key
            if has_price:
                priced.add(row[0])
    return index


@cache
def catalog(platform):
    if platform not in PLATFORMS:
        return {"platform": platform, "gifts": {}, "group_texts": {}}
    try:
        return json.loads((HERE / f"{platform}.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {"platform": platform, "gifts": {}, "group_texts": {}}


def lookup(platform, gift_id):
    """Catalog row for an id, or None. Never raises on odd input."""
    if type(gift_id) is int:
        key = str(gift_id)
    elif isinstance(gift_id, str) and gift_id.isdecimal():
        key = gift_id
    else:
        return None
    row = catalog(platform).get("gifts", {}).get(key)
    if not isinstance(row, list) or len(row) < 4:
        return None
    name, diamonds, combo, kind = row[:4]
    diamonds = diamonds if type(diamonds) is int and diamonds >= 0 else None
    basis = row[4] if len(row) > 4 and row[4] in PRICE_BASES and diamonds is not None else None
    return {
        "name": name if isinstance(name, str) and name else None,
        "diamonds": diamonds,
        "combo": combo if isinstance(combo, bool) else None,
        "type": kind if type(kind) is int else None,
        "basis": basis,
    }


def placeholder(gift_id):
    return f"礼物#{gift_id}" if gift_id not in (None, "") else "未识别礼物"


def summary():
    """Size and source of each bundled catalog, for diagnostics and the delivery doc."""
    return {
        platform: {
            "gifts": len(catalog(platform).get("gifts", {})),
            "source": catalog(platform).get("source"),
            "fetched_at": catalog(platform).get("fetched_at"),
            "priced": sum(
                1
                for row in catalog(platform).get("gifts", {}).values()
                if isinstance(row, list) and len(row) > 1 and type(row[1]) is int
            ),
        }
        for platform in PLATFORMS
    }
