"""Normalize public Douyin inputs without confusing visible handles with internal IDs."""

import re
import unicodedata
from urllib.parse import parse_qs, unquote, urlsplit

SEC_UID = re.compile(r"MS4w[A-Za-z0-9_-]{4,156}")


# Douyin hosts a pasted share text may carry. live.douyin.com is a room, not a profile.
PROFILE_HOSTS = {
    "www.douyin.com",
    "douyin.com",
    "m.douyin.com",
    "www.iesdouyin.com",
    "iesdouyin.com",
}
SHORT_HOSTS = {"v.douyin.com"}
# RFC 3986 ASCII URL characters only (minus quotes/commas), so Chinese text or control
# characters glued to a pasted link never become part of it.
_URL_CHARS = r"[A-Za-z0-9\-._~:/?#@!$&()*+;=%]"
URL = re.compile(
    r"https?://" + _URL_CHARS + "+"
    r"|(?<![A-Za-z0-9@._/:-])(?:[A-Za-z0-9-]+\.)*(?:douyin|iesdouyin)\.com/" + _URL_CHARS + "*",
    re.IGNORECASE,
)
TRAILING = "，。,.!！?？)）]】;；:：'\"》>"
# Text that is trying to be a link (any scheme, or a douyin-looking host) but did not
# yield a usable Douyin link: reject it instead of spending a paid nickname search.
LINKISH = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://|(?:douyin|iesdouyin)\.", re.IGNORECASE)


def profile_url_key(url):
    """sec_uid from a Douyin profile URL, "not_profile" for a work/room page, else None.

    Covers the browser page (/user/<sec>), the app share page (/share/user/<sec>) and the
    sec_uid query parameter the app's share redirect carries.
    """
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if (
        host not in PROFILE_HOSTS
        or parsed.scheme not in ("http", "https")
        or parsed.username
        or parsed.password
        or parsed.port
    ):
        return None
    path = unquote(parsed.path).rstrip("/")
    query = parse_qs(parsed.query)
    keys = {
        k for k in query.get("sec_uid", []) + query.get("sec_user_id", []) if SEC_UID.fullmatch(k)
    }
    for prefix in ("/user/", "/share/user/"):
        key = path.removeprefix(prefix)
        if path.startswith(prefix) and SEC_UID.fullmatch(key):
            # A query id that names someone else makes the link untrustworthy.
            return key if not keys or keys == {key} else None
    # Older share pages put a numeric uid in the path and the sec_uid in the query.
    if (path in ("", "/user") or path.startswith(("/user/", "/share/user/"))) and len(keys) == 1:
        return keys.pop()
    if re.match(r"/(?:share/)?(?:video|note|slides|live|webcast)(?:/|$)", path):
        return "not_profile"
    return None


def same_link(url):
    """Identity used to treat repeated copies of one link as one (case, slash, page form)."""
    try:
        key = profile_url_key(url)
        if key and key != "not_profile":
            return ("sec_uid", key)
        parsed = urlsplit(url)
        return ((parsed.hostname or "").lower(), parsed.path.rstrip("/"), parsed.query)
    except ValueError:
        return url


def douyin_input(value):
    text = unicodedata.normalize("NFKC", value).strip().lstrip("\ufeff")
    urls, seen = [], set()
    for found in URL.findall(text):
        url = found.rstrip(TRAILING)
        # One https form, so "v.douyin.com/x" and "https://v.douyin.com/x" are the same link
        # and a short link is never fetched over plain http.
        url = "https://" + re.sub(r"^https?://", "", url, flags=re.IGNORECASE)
        if same_link(url) not in seen:
            seen.add(same_link(url))
            urls.append(url)
    if not urls and LINKISH.search(text):
        raise ValueError("account_url_invalid")
    if urls:
        if len(urls) != 1:
            raise ValueError("account_query_ambiguous")
        url = urls[0]
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if host == "live.douyin.com":
            raise ValueError("account_share_not_profile")
        if parsed.username or parsed.password or parsed.port:
            raise ValueError("account_url_invalid")
        if host in SHORT_HOSTS and parsed.path.strip("/"):
            return "share_url", url
        key = profile_url_key(url)
        if key == "not_profile":
            raise ValueError("account_share_not_profile")
        if key is None:
            raise ValueError("account_url_invalid")
        return "sec_uid", key
    text = re.sub(r"^抖音(?:号|ID)\s*:\s*", "", text, flags=re.IGNORECASE).strip()
    text = text.removeprefix("@").strip()
    if not text:
        raise ValueError("account_query_invalid")
    if SEC_UID.fullmatch(text):
        return "sec_uid", text
    # A numeric visible handle remains a handle; it is never a uid lookup.
    return ("handle" if re.fullmatch(r"[A-Za-z0-9_.-]+", text) else "nickname"), text


def search_candidates(result):
    data = result.get("data")
    if not isinstance(data, dict):
        raise ValueError("public_response_invalid")
    if data.get("code", 0) not in (0, 200) or data.get("status_code", 0) != 0:
        raise ValueError("public_source_rejected")
    page = data.get("data") if isinstance(data.get("data"), dict) else data
    rows = page.get("user_list")
    if not isinstance(rows, list):
        raise ValueError("public_response_invalid")
    keys, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        user = row.get("user_info") if isinstance(row.get("user_info"), dict) else row
        key = user.get("sec_uid") or user.get("sec_user_id")
        # Observed search schema calls the secured identifier user_id. Only its
        # secured-ID format authorizes this alias; ordinary numeric user_id does not.
        if not key and isinstance(user.get("user_id"), str) and SEC_UID.fullmatch(user["user_id"]):
            key = user["user_id"]
        if isinstance(key, str) and SEC_UID.fullmatch(key) and key not in seen:
            keys.append(key)
            seen.add(key)
    if rows and not keys:
        raise ValueError("profile_identity_unverified")
    return keys, bool(page.get("has_more"))


# W-4：快手和抖音一样，乱码和别家链接在本地拦下，不花一次查询、不等超时。
KUAISHOU_HOSTS = re.compile(
    r"(?:^|\.)(?:kuaishou\.com|chenzhongtech\.com|gifshow\.com|kwai\.com)$", re.IGNORECASE
)
_ANY_LINK = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]*://\S*|www\.\S+|(?<![\w@.-])[\w-]+(?:\.[\w-]+)*\.(?:com|cn|net)\b\S*",
    re.IGNORECASE,
)
_MARK_SKIP = set("_.-@·・")


def garbled_query(text):
    """Keyboard-mash input: more punctuation/symbol marks than letters and digits, and either
    three kinds of marks with twice as many marks, or three times as many marks ("%%%a%%%").

    Paired brackets don't count as a kind and emoji / skin-tone modifiers (So, Sk) are not
    marks, so "小美~~~", "【小美】~" and "美👋🏻👋🏻" stay nicknames. Same rule as the
    front end's ``garbled`` in lookupMatch.tsx.
    """
    text = unicodedata.normalize("NFKC", text or "").strip()
    letters = sum(1 for c in text if unicodedata.category(c)[0] in "LN")
    marks = [
        c
        for c in text
        if unicodedata.category(c) in ("Pc", "Pd", "Ps", "Pe", "Pi", "Pf", "Po", "Sm", "Sc")
        and c not in _MARK_SKIP
    ]
    kinds = len({c for c in marks if unicodedata.category(c) not in ("Ps", "Pe")})
    return (
        len(text) >= 4
        and len(marks) > letters
        and ((kinds >= 3 and len(marks) >= 2 * letters) or len(marks) >= 3 * letters)
    )


def kuaishou_query_problem(value):
    """Why a Kuaishou query is not sent at all: None when it may be searched."""
    text = unicodedata.normalize("NFKC", value or "").strip()
    found = re.search(r"[A-Za-z][A-Za-z0-9+.-]*://\S*|www\.\S+", text, re.IGNORECASE)
    found = found or _ANY_LINK.search(text)
    if found:
        raw = found.group(0)
        if not re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", raw):
            raw = "https://" + raw
        try:
            host = (urlsplit(raw).hostname or "").lower()
        except ValueError:
            host = ""
        return None if host and KUAISHOU_HOSTS.search(host) else "account_url_invalid"
    if garbled_query(text):
        return "account_query_unreadable"
    return None
