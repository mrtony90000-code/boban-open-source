"""Which works and comments the bounded deep read and media pass look at."""

from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit

HOT_COMMENT_WORKS = 15
RECENT_COMMENT_WORKS = 10
COMMENT_PAGES_PER_WORK = 2
# 快手每次请求慢（约 5 秒）：每条作品的评论只读一页，整轮深读控制在几分钟内。
KS_COMMENT_PAGES_PER_WORK = 1
REPLY_CHAINS = 20
INDEX_MAX_PAGES = 10
MEDIA_WORKS = 4


def _likes(item):
    value = item.get("likes")
    return value if type(value) is int else -1


def hot(works):
    return sorted(works, key=lambda e: (-_likes(e), e.get("id", "")))


def recent(works):
    return sorted(works, key=lambda e: e.get("created_at") or "", reverse=True)


def comment_targets(works, *, hot_count=HOT_COMMENT_WORKS, recent_count=RECENT_COMMENT_WORKS):
    chosen = {}
    for item in hot(works)[:hot_count] + recent(works)[:recent_count]:
        chosen.setdefault(item["id"], item)
    return list(chosen.values())


def reply_targets(comments, *, limit=REPLY_CHAINS):
    eligible = [c for c in comments if (c.get("reply_count") or 0) > 0]
    eligible.sort(key=lambda c: (-(c.get("reply_count") or 0), -_likes(c), c.get("id", "")))
    return eligible[:limit]


def reply_chains(comments, cursors, *, limit=REPLY_CHAINS):
    """The reply chains this collection (until the next refresh) reads: chains already started
    first, then the busiest new ones, never more than ``limit`` in all (as more
    comments arrive the top 20 changes, so picking afresh each turn read 24+ chains).

    Started = at least one page read, or finished (a chain that failed twice in a row is
    finished with its stop_reason); one failed attempt alone does not hold a place."""
    eligible = reply_targets(comments, limit=len(comments))

    def begun(comment):
        state = cursors.get(comment["comment_id"]) or {}
        return bool(state.get("pages") or state.get("complete"))

    started = [c for c in eligible if begun(c)]
    chosen = started[:limit]
    taken = {c["comment_id"] for c in chosen}
    for comment in eligible:
        if len(chosen) >= limit:
            break
        if comment["comment_id"] not in taken:
            chosen.append(comment)
            taken.add(comment["comment_id"])
    return chosen


def _content_tag(item):
    """The work's content type: the platform's tag (Douyin), else the author's own first topic
    (Kuaishou has no platform tag; ``topic_tags`` is only set on Kuaishou works)."""
    return ((item.get("video_tags") or []) or (item.get("topic_tags") or []))[:1]


def media_targets(works, *, limit=MEDIA_WORKS):
    """Two hottest, newest, the hottest of an uncovered content tag, then next hottest."""
    if not works or limit <= 0:
        return []
    ordered_hot = hot(works)
    chosen = {}
    for item in ordered_hot[:2] + recent(works)[:1]:
        chosen.setdefault(item["id"], item)
    covered = {tag for item in chosen.values() for tag in _content_tag(item)}
    for item in ordered_hot:
        if len(chosen) >= limit:
            break
        tags = _content_tag(item)
        if item["id"] not in chosen and tags and tags[0] not in covered:
            chosen[item["id"]] = item
            covered.update(tags)
    for item in ordered_hot:  # no further tag diversity: fill with the next hottest
        if len(chosen) >= limit:
            break
        chosen.setdefault(item["id"], item)
    return list(chosen.values())[:limit]


def commenter_hash(uid):
    """Stable pseudonymous key for repeat-commenter counting; raw uid is not stored."""
    if not uid:
        return None
    return hashlib.sha256(("bb-commenter:" + str(uid)).encode()).hexdigest()[:16]


def work_form(row):
    aweme_type = row.get("aweme_type")
    if row.get("images") or aweme_type in (2, 68, 150):
        return "图文"
    return "视频"


IMAGE_HOSTS = ("douyinpic.com", "douyincdn.com", "yximgs.com", "kwimgs.com", "kwaicdn.com")
# Kuaishou image CDNs that serve the same path over https (the API often hands out http).
KS_HTTPS_HOSTS = ("yximgs.com", "kwimgs.com", "kwaicdn.com")
IMAGE_SUFFIXES = (".jpeg", ".jpg", ".png", ".webp", ".gif")


def cover_url(row):
    """the work's cover for 代表作, as the platform supplied it.

    Only https images on the platform's image hosts; browsers cannot show HEIC, so a known
    browser format wins and HEIC/HEIF is skipped. Signed URLs are kept verbatim.
    """
    video = row.get("video") if isinstance(row.get("video"), dict) else {}
    fallback = None
    for field in ("cover", "origin_cover", "dynamic_cover"):
        value = video.get(field)
        urls = value.get("url_list") if isinstance(value, dict) else None
        for url in urls if isinstance(urls, list) else []:
            if not safe_image_url(url):
                continue
            path = urlsplit(url).path.lower()
            if path.endswith(IMAGE_SUFFIXES):
                return url
            if fallback is None:
                fallback = url
    return fallback


def safe_image_url(url):
    """The URL itself when it is an https image on the platform's image hosts, else None."""
    if not isinstance(url, str) or len(url) > 2048:
        return None
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or port not in (None, 443)
        or not any(host == h or host.endswith("." + h) for h in IMAGE_HOSTS)
        or parsed.path.lower().endswith((".heic", ".heif", ".mp4", ".m3u8", ".flv"))
        or "mime_type=video" in (parsed.query or "").lower()
    ):
        return None
    return url


def work_extras(row):
    """Program-owned descriptive fields saved with each public work."""
    stats = row.get("statistics") if isinstance(row.get("statistics"), dict) else {}

    def count(name):
        value = stats.get(name)
        return value if type(value) is int and value >= 0 else None

    duration = row.get("duration")
    if not isinstance(duration, int) or duration <= 0:
        duration = (row.get("video") or {}).get("duration")
    mix = row.get("mix_info") if isinstance(row.get("mix_info"), dict) else {}
    tags = [
        str(tag.get("tag_name"))
        for tag in (row.get("video_tag") or [])
        if isinstance(tag, dict) and tag.get("tag_name")
    ]
    hashtags = [
        str(item.get("hashtag_name"))
        for item in (row.get("text_extra") or [])
        if isinstance(item, dict) and item.get("hashtag_name")
    ]
    return {
        "form": work_form(row),
        "duration_ms": duration if isinstance(duration, int) and duration > 0 else None,
        "video_tags": list(dict.fromkeys(tags))[:4],
        "hashtags": list(dict.fromkeys(hashtags))[:8],
        "stats": {
            "comments": count("comment_count"),
            "shares": count("share_count"),
            "collects": count("collect_count"),
        },
        "is_top": bool(row.get("is_top")),
        "mix_id": str(mix["mix_id"]) if mix.get("mix_id") else None,
        "mix_name": str(mix.get("mix_name") or "")[:40] or None,
        "cover_url": cover_url(row),
    }


def comment_extras(row, account_uid):
    user = row.get("user") if isinstance(row.get("user"), dict) else {}
    uid = str(user.get("uid") or "")
    return {
        "commenter": commenter_hash(uid),
        "by_author": bool(uid) and uid == str(account_uid),
        "author_liked": bool(row.get("is_author_digged")),
        "ip_label": str(row.get("ip_label") or "")[:12] or None,
    }


# ---------------------------------------------------------------- Kuaishou
# Field names follow the app API rows (fetch_user_post_v2 feeds / fetch_video_comment
# rootComments / fetch_video_sub_comments subComments). Several spellings are accepted where
# the API has used more than one; a missing field stays unknown (None), never zero.

KS_HASHTAG = re.compile(r"#([^#\s@]{1,30})")


def _ks_count(row, *names):
    for name in names:
        value = row.get(name)
        if type(value) is int and value >= 0:
            return value
    return None


def _ks_https(url):
    """http on a Kuaishou image CDN becomes https (same path); anything else is left alone."""
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    host = parsed.hostname or ""
    if parsed.scheme == "http" and any(host == h or host.endswith("." + h) for h in KS_HTTPS_HOSTS):
        return "https://" + url[len("http://") :]
    return url


def _ks_url_list(value):
    """[{cdn, url}] / [url] / {url} → urls in order."""
    out = []
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, dict):
            item = item.get("url")
        if isinstance(item, str) and item:
            out.append(item)
    return out


def ks_atlas(row):
    """Image-post pictures: ext_params.atlas {cdn: [...], list: ["/ufile/atlas/…jpg"]}."""
    ext = row.get("ext_params") if isinstance(row.get("ext_params"), dict) else {}
    atlas = ext.get("atlas") if isinstance(ext.get("atlas"), dict) else None
    atlas = atlas or (row.get("atlas") if isinstance(row.get("atlas"), dict) else None)
    if not atlas:
        return []
    cdns = [c for c in (atlas.get("cdn") or []) if isinstance(c, str) and c]
    cdns = cdns or [c for c in (atlas.get("cdnList") or []) if isinstance(c, str) and c]
    paths = [p for p in (atlas.get("list") or []) if isinstance(p, str) and p]
    if not paths:
        return []
    out = []
    for path in paths:
        # Atlas pictures come as .kvif (Kuaishou's own HEIF variant, which ffmpeg cannot
        # decode); the CDN serves the same path as .jpg.
        path = kvif_to_jpg(path)
        if path.startswith(("https://", "http://")):
            out.append(_ks_https(path))
        elif cdns:
            host = cdns[0].removeprefix("https://").removeprefix("http://").strip("/")
            out.append("https://" + host + "/" + path.lstrip("/"))
    return [u for u in out if u]


def kvif_to_jpg(url):
    """.kvif (Kuaishou's HEIF variant, not decodable by ffmpeg or browsers) → same path as .jpg,
    judged on the path so a signed ?query stays as it was."""
    if not isinstance(url, str):
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if not parts.path.lower().endswith(".kvif"):
        return url
    path = parts.path[: -len(".kvif")] + ".jpg"
    return parts._replace(path=path).geturl()


def ks_work_form(row):
    kind = str(row.get("type") or row.get("photoType") or "").upper()
    if ks_atlas(row) or "ATLAS" in kind or "IMAGE" in kind:
        return "图文"
    return "视频"


def ks_cover_url(row):
    fallback = None
    for field in ("cover_thumbnail_urls", "cover_urls", "coverUrls", "ff_cover_thumbnail_urls"):
        for url in _ks_url_list(row.get(field)):
            url = safe_image_url(kvif_to_jpg(_ks_https(url)))
            if not url:
                continue
            if urlsplit(url).path.lower().endswith(IMAGE_SUFFIXES):
                return url
            fallback = fallback or url
    if fallback:
        return fallback
    for url in ks_atlas(row)[:1]:
        return safe_image_url(url)
    return None


def ks_work_extras(row):
    """The Kuaishou counterpart of work_extras (same keys, so the portrait reads both alike)."""
    duration = _ks_count(row, "duration")
    if duration is None:
        ext = row.get("ext_params") if isinstance(row.get("ext_params"), dict) else {}
        duration = _ks_count(ext, "video")
    tags = []
    for tag in row.get("tags") or []:
        if isinstance(tag, dict):
            tag = tag.get("name") or tag.get("tag_name") or tag.get("tagName")
        if isinstance(tag, str) and tag.strip():
            tags.append(tag.strip().lstrip("#")[:30])
    hashtags = [m.group(1) for m in KS_HASHTAG.finditer(str(row.get("caption") or ""))]
    return {
        "form": ks_work_form(row),
        "duration_ms": duration if duration else None,
        # Kuaishou `tags` are topics the author added, not a platform category.
        "video_tags": [],
        "hashtags": list(dict.fromkeys(hashtags + tags))[:8],
        # Only for picking representative works of different kinds (media_targets).
        "topic_tags": list(dict.fromkeys(hashtags + tags))[:4],
        "stats": {
            "comments": _ks_count(row, "comment_count", "commentCount"),
            "shares": _ks_count(row, "share_count", "shareCount", "forward_count"),
            "collects": _ks_count(row, "collect_count", "collectCount"),
            "views": _ks_count(row, "view_count", "viewCount"),
        },
        "is_top": bool(row.get("is_top") or row.get("isTop") or row.get("top")),
        "mix_id": None,
        "mix_name": None,
        "cover_url": ks_cover_url(row),
    }


def ks_comment_extras(row, account_uid):
    """rootComments[].author_id is the commenter; rootComments[].user_id is the work's author."""
    uid = str(row.get("author_id") or row.get("authorId") or "")
    return {
        "commenter": commenter_hash(uid),
        "by_author": bool(uid) and uid == str(account_uid),
        "author_liked": bool(row.get("authorLiked") or row.get("author_liked")),
        "ip_label": str(row.get("comment_ip_location") or row.get("ipLocation") or "")[:12] or None,
    }
