"""Read only the reviewed entertainment product knowledge, never its audit trail.

The topic set, ids and version come from the knowledge manifest (`_后台/目录清单.json`), not
from code: the library can grow or be rewritten without a code change. Integrity is kept by
- per-topic sha256 from the manifest, checked on every read;
- directory, compact index and banned-word files pinned at load time, re-checked on every read
  (any change after the reader was built is refused);
- no symlinks anywhere on the path, no path outside the root, a per-file size cap, strict UTF-8.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parents[4] / "knowledge" / "entertainment-v2"
TOPIC_ID = re.compile(r"KB2?-\d{3}")


class KnowledgeError(ValueError):
    pass


class KnowledgeReader:
    MAX_FILE_BYTES = 100_000
    MAX_TOPICS = 200
    INDEX_PATH = "_后台/目录清单.json"
    INDEX_FIELDS = (
        "id",
        "title",
        "stage",
        "summary",
        "when",
        "core",
        "not_when",
        "related",
        "version",
    )
    BANNED_SEVERITIES = ("block", "rewrite", "warn")
    MAX_TECHNIQUES = 2000
    MAX_TECHNIQUE_BYTES = 3_000_000
    CONFIDENCE = ("high", "medium", "low")
    PLATFORMS = ("通用", "抖音", "快手")

    def __init__(self, root=None, *, manifest_sha256=None):
        self.root = Path(root) if root is not None else DEFAULT_ROOT
        if not self.root.is_absolute():
            self.root = self.root.absolute()
        self._require_plain_path(self.root)
        try:
            self.root = self.root.resolve(strict=True)
        except OSError:
            raise KnowledgeError("knowledge_root_unavailable") from None
        self._index_bytes = self._read(self.INDEX_PATH)
        if manifest_sha256 and self._digest(self._index_bytes) != manifest_sha256:
            # Optional deployment pin (settings knowledge_manifest_sha256): the accepted library.
            raise KnowledgeError("knowledge_hash_mismatch")
        try:
            index = json.loads(self._index_bytes)
            rows = index["topics"]
            self.version = str(index["version"])
            if not isinstance(rows, list) or not 0 < len(rows) <= self.MAX_TOPICS:
                raise ValueError()
            if index.get("topic_count", len(rows)) != len(rows):
                raise ValueError()
            self._topics = {}
            for row in rows:
                topic_id, name = row["id"], row["file"]
                if not TOPIC_ID.fullmatch(topic_id) or topic_id in self._topics:
                    raise ValueError()
                if not re.fullmatch(r"专题/" + re.escape(topic_id) + r"_[^/\\]+\.md", name):
                    raise ValueError()
                if not re.fullmatch(r"[a-f0-9]{64}", row["sha256"]):
                    raise ValueError()
                data = self._read(name)
                if self._digest(data) != row["sha256"]:
                    raise KnowledgeError("knowledge_hash_mismatch")
                self._topics[topic_id] = dict(row)
            entry = index.get("entry", "目录.md")
            extra = {"directory": entry}
            for key in ("compact_index", "banned_words", "techniques", "facts", "style_lines"):
                if index.get(key):
                    extra[key] = index[key]
            for relative in extra.values():
                if not re.fullmatch(r"(?:_后台/)?[^/\\]+\.(?:md|json)", relative):
                    raise ValueError()
            self._files = extra
            self._hashes = {
                self.INDEX_PATH: self._digest(self._index_bytes),
                **{
                    rel: self._digest(self._read(rel))
                    for key, rel in extra.items()
                    if key not in ("techniques", "facts", "style_lines")
                },
                **{row["file"]: row["sha256"] for row in self._topics.values()},
            }
            self._banned = self._load_banned() if "banned_words" in extra else []
            self._techniques, self._technique_meta = [], {}
            self.techniques_error = None
            if "techniques" in extra:
                self._init_techniques(index)
            self._facts, self._facts_meta = [], {}
            self.facts_error = None
            if "facts" in extra:
                self._init_facts(index)
            self._style_lines = {}
            self.style_lines_error = None
            if "style_lines" in extra:
                self._init_style_lines(index)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            if isinstance(exc, KnowledgeError):
                raise
            raise KnowledgeError("knowledge_index_invalid") from None

    # -- integrity -----------------------------------------------------------------------------

    @staticmethod
    def _digest(data):
        return hashlib.sha256(data).hexdigest()

    @staticmethod
    def _require_plain_path(path):
        for item in (path, *path.parents):
            if item.is_symlink():
                raise KnowledgeError("knowledge_symlink_forbidden")

    def _read(self, relative):
        path = self.root / relative
        self._require_plain_path(path)
        try:
            if not path.resolve(strict=True).is_relative_to(self.root):
                raise KnowledgeError("knowledge_path_forbidden")
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            files = getattr(self, "_files", {})
            limit = (
                self.MAX_TECHNIQUE_BYTES
                if relative
                in (files.get("techniques"), files.get("facts"), files.get("style_lines"))
                else self.MAX_FILE_BYTES
            )
            with os.fdopen(descriptor, "rb") as handle:
                data = handle.read(limit + 1)
            if not 0 < len(data) <= limit:
                raise KnowledgeError("knowledge_file_size")
            data.decode("utf-8", errors="strict")
            return data
        except (OSError, UnicodeError):
            raise KnowledgeError("knowledge_file_unavailable") from None

    def _verified(self, relative):
        value = self._read(relative)
        if self._digest(value) != self._hashes[relative]:
            raise KnowledgeError("knowledge_hash_mismatch")
        return value.decode("utf-8")

    @staticmethod
    def _product_links_only(text):
        # Product links remain useful references. Audit links are annotations, not tools.
        return re.sub(
            r"\[([^\]\n]+)\]\(([^)\n]+)\)",
            lambda match: (
                match.group(0)
                if re.fullmatch(r"(?:\.\./)?(?:专题/)?KB2?-\d{3}_[^/\\]+\.md", match[2])
                else f"{match[1]}（审计或交付链接不属于运行知识工具）"
            ),
            text,
        )

    # -- tools ---------------------------------------------------------------------------------

    @property
    def topic_ids(self):
        return tuple(self._topics)

    def scope(self):
        """Human-readable topic range for prompts, e.g. "KB2-000至KB2-037，共38篇"."""
        ids = self.topic_ids
        return f"{ids[0]}至{ids[-1]}，共{len(ids)}篇"

    def directory(self):
        text = self._verified(self._files["directory"])
        return {"kind": "directory", "text": self._product_links_only(text)}

    def compact_index(self):
        """One line per topic (id｜scene tags｜when). Falls back to the index when absent."""
        if "compact_index" not in self._files:
            return {**self.index(), "kind": "compact_index"}
        return {"kind": "compact_index", "text": self._verified(self._files["compact_index"])}

    def index(self):
        self._verified(self.INDEX_PATH)
        return {
            "kind": "index",
            "version": self.version,
            "topics": [
                {key: row[key] for key in self.INDEX_FIELDS if key in row}
                for row in self._topics.values()
            ],
        }

    def topic(self, topic_id):
        if topic_id not in self._topics:
            raise KnowledgeError("knowledge_topic_forbidden")
        row = self._topics[topic_id]
        return {
            "kind": "topic",
            "id": topic_id,
            "title": row["title"],
            "sha256": row["sha256"],
            "text": self._product_links_only(self._verified(row["file"])),
        }

    def manifest(self):
        return {
            "version": self.version,
            "files": dict(self._hashes),
            "topic_count": len(self._topics),
        }

    # -- program helpers -----------------------------------------------------------------------

    def matching(self, keywords, *, limit=3):
        """Topics whose manifest keywords/title/stage mention any of `keywords`, best first.

        Used for live topic hints; matching on manifest words (not ids) survives renumbering.
        """
        wanted = [k.lower() for k in keywords if k]
        scored = []
        for order, row in enumerate(self._topics.values()):
            words = [str(w).lower() for w in row.get("keywords") or []]
            title = str(row.get("title", "")).lower()
            hits = sum(1 for k in wanted if k in words) * 2 + sum(1 for k in wanted if k in title)
            if hits:
                scored.append((-hits, order, row))
        return [{"id": row["id"], "title": row["title"]} for _, _, row in sorted(scored)[:limit]]

    def _load_banned(self):
        value = json.loads(self._verified(self._files["banned_words"]))
        entries = value["entries"]
        if not isinstance(entries, list):
            raise ValueError()
        out = []
        for row in entries:
            word = str(row["word"]).strip()
            if not word or row["severity"] not in self.BANNED_SEVERITIES:
                raise ValueError()
            out.append(
                {
                    "word": word,
                    "lower": word.lower(),
                    "category": str(row.get("category", "")),
                    "severity": row["severity"],
                    "scope": str(row.get("scope", "通用")),
                    "suggestion": str(row.get("suggestion", "")),
                    "except": [str(x).lower() for x in row.get("except") or []],
                }
            )
        return out

    def banned_words(self):
        if "banned_words" in self._files:
            self._verified(self._files["banned_words"])  # refuse a list changed after load
        return list(self._banned)

    # -- technique cards (_后台/技巧卡.json) ----------------------------------------------------

    def _init_techniques(self, index):
        """Cards are optional extra knowledge: a bad card file disables only the cards (topics,
        compact index and banned words keep working). The manifest pins the file by hash
        (`techniques_sha256`), so a pinned manifest also pins the cards."""
        try:
            pinned = index.get("techniques_sha256")
            if not (isinstance(pinned, str) and re.fullmatch(r"[a-f0-9]{64}", pinned)):
                raise ValueError("techniques_unpinned")
            relative = self._files["techniques"]
            self._hashes[relative] = self._digest(self._read(relative))
            if self._hashes[relative] != pinned:
                raise KnowledgeError("knowledge_hash_mismatch")
            self._techniques = self._load_techniques()
        except (KnowledgeError, KeyError, TypeError, ValueError, AttributeError) as exc:
            self._techniques, self._technique_meta = [], {}
            self.techniques_error = (
                str(exc) if isinstance(exc, KnowledgeError) else "knowledge_techniques_invalid"
            )
            self._hashes.pop(self._files.pop("techniques", None), None)

    def _load_techniques(self):
        """Structured technique cards: validated once at load, hash re-checked on every read."""
        value = json.loads(self._verified(self._files["techniques"]))
        scenes = value["scenes"]
        categories = value["categories"]
        sources = value["sources"]
        cards = value["cards"]
        if not (
            isinstance(scenes, dict)
            and isinstance(categories, list)
            and isinstance(sources, dict)
            and isinstance(cards, list)
            and 0 < len(cards) <= self.MAX_TECHNIQUES
            and value.get("count", len(cards)) == len(cards)
        ):
            raise ValueError()
        seen, out = set(), []
        for card in cards:
            if not isinstance(card, dict) or not isinstance(card.get("id"), str):
                raise ValueError()
            if not re.fullmatch(r"KT-\d{3,4}", card["id"]) or card["id"] in seen:
                raise ValueError()
            seen.add(card["id"])
            if card["category"] not in categories or card["confidence"] not in self.CONFIDENCE:
                raise ValueError()
            tags = card.get("scenes") or []
            if not isinstance(tags, list) or any(tag not in scenes for tag in tags):
                raise ValueError()
            refs = card.get("sources")
            if (
                not isinstance(refs, list)
                or not refs
                or not all(isinstance(ref, dict) and str(ref.get("ref")) in sources for ref in refs)
                or not all(isinstance(sources[str(ref["ref"])], dict) for ref in refs)
            ):
                raise ValueError()
            if card.get("platform", "通用") not in self.PLATFORMS:
                raise ValueError()
            for key in ("when", "conflict"):
                if not isinstance(card.get(key, ""), str):
                    raise ValueError()
            for key in ("points", "lines", "avoid", "keywords"):
                if not isinstance(card.get(key, []), list) or any(
                    not isinstance(x, str) or not x.strip() for x in card.get(key, [])
                ):
                    raise ValueError()
            if not str(card.get("title", "")).strip() or not card.get("points"):
                raise ValueError()
            out.append(
                {
                    "id": card["id"],
                    "category": card["category"],
                    "title": str(card["title"]),
                    "scenes": list(tags),
                    "when": str(card.get("when", "")),
                    "points": list(card["points"]),
                    "lines": list(card.get("lines", [])),
                    "avoid": list(card.get("avoid", [])),
                    "keywords": [str(k) for k in card.get("keywords", [])],
                    "platform": str(card.get("platform", "通用")),
                    "confidence": card["confidence"],
                    "conflict": str(card.get("conflict", "")),
                    "sources": [
                        {**sources[str(ref["ref"])], **{k: v for k, v in ref.items() if k != "ref"}}
                        for ref in refs
                    ],
                }
            )
        self._technique_meta = {
            "version": str(value.get("version", "")),
            "scenes": dict(scenes),
            "categories": list(categories),
        }
        return out

    def techniques(self):
        """All technique cards (deep copies). Empty when the library has none or the card file
        was rejected at load (`techniques_error`). Raises KnowledgeError when the file changed
        after load."""
        if "techniques" not in self._files:
            return []
        self._verified(self._files["techniques"])  # refuse a file changed after load
        return copy.deepcopy(self._techniques)

    def technique_meta(self):
        """{version, scenes: {tag: meaning}, categories: [...]} or {} without technique cards."""
        if "techniques" not in self._files:
            return {}
        self._verified(self._files["techniques"])
        return copy.deepcopy(self._technique_meta)

    # -- platform facts (_后台/平台事实.json, T11) ----------------------------------------------

    MAX_FACTS = 500
    FACT_SOURCES = ("official", "teacher")
    FACT_ID = re.compile(r"PF-\d{3,4}")
    DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

    def _init_facts(self, index):
        """Platform rule facts are optional like technique cards: a bad file disables only the
        facts. Pinned by `facts_sha256` in the manifest."""
        try:
            pinned = index.get("facts_sha256")
            if not (isinstance(pinned, str) and re.fullmatch(r"[a-f0-9]{64}", pinned)):
                raise ValueError("facts_unpinned")
            relative = self._files["facts"]
            self._hashes[relative] = self._digest(self._read(relative))
            if self._hashes[relative] != pinned:
                raise KnowledgeError("knowledge_hash_mismatch")
            self._facts = self._load_facts()
        except (KnowledgeError, KeyError, TypeError, ValueError, AttributeError) as exc:
            self._facts, self._facts_meta = [], {}
            self.facts_error = (
                str(exc) if isinstance(exc, KnowledgeError) else "knowledge_facts_invalid"
            )
            self._hashes.pop(self._files.pop("facts", None), None)

    def _load_facts(self):
        value = json.loads(self._verified(self._files["facts"]))
        rows = value["facts"]
        topics = value["topics"]
        if not (
            isinstance(rows, list)
            and isinstance(topics, list)
            and 0 < len(rows) <= self.MAX_FACTS
            and value.get("count", len(rows)) == len(rows)
        ):
            raise ValueError()
        seen, out = set(), []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                raise ValueError()
            if not self.FACT_ID.fullmatch(row["id"]) or row["id"] in seen:
                raise ValueError()
            seen.add(row["id"])
            if row["topic"] not in topics or row.get("platform", "通用") not in self.PLATFORMS:
                raise ValueError()
            if row["source_type"] not in self.FACT_SOURCES:
                raise ValueError()
            fact = row["fact"]
            if not isinstance(fact, str) or not fact.strip():
                raise ValueError()
            for key in ("verified_at", "review_by"):
                if not (isinstance(row[key], str) and self.DATE.fullmatch(row[key])):
                    raise ValueError()
            source = row["source"]
            if not isinstance(source, dict) or not str(source.get("title", "")).strip():
                raise ValueError()
            if row["source_type"] == "official" and not str(source.get("url", "")).startswith(
                "http"
            ):
                raise ValueError()
            supersedes = row.get("supersedes")
            if supersedes is not None and not isinstance(supersedes, str):
                raise ValueError()
            for key in ("keywords", "scenes"):
                if not isinstance(row.get(key, []), list) or any(
                    not isinstance(x, str) or not x.strip() for x in row.get(key, [])
                ):
                    raise ValueError()
            out.append(
                {
                    "id": row["id"],
                    "topic": row["topic"],
                    "platform": str(row.get("platform", "通用")),
                    "fact": fact.strip(),
                    "source_type": row["source_type"],
                    "source": {
                        "title": str(source["title"]),
                        **({"url": str(source["url"])} if source.get("url") else {}),
                    },
                    "verified_at": row["verified_at"],
                    "review_by": row["review_by"],
                    "supersedes": supersedes,
                    "keywords": list(row.get("keywords", [])),
                    "scenes": list(row.get("scenes", [])),
                    # 待运营确认 — usable for understanding, never a known rule
                    "pending": bool(row.get("pending")),
                }
            )
        self._facts_meta = {"version": str(value.get("version", "")), "topics": list(topics)}
        return out

    def facts(self):
        """All platform rule facts (deep copies); [] without a fact file or when it was
        rejected at load (`facts_error`). Raises KnowledgeError when it changed after load."""
        if "facts" not in self._files:
            return []
        self._verified(self._files["facts"])
        return copy.deepcopy(self._facts)

    def facts_meta(self):
        if "facts" not in self._files:
            return {}
        self._verified(self._files["facts"])
        return copy.deepcopy(self._facts_meta)

    # -- style lines (_后台/风格话术.json, 决策 1) ----------------------------------------

    MAX_STYLE_LINES = 2000
    STYLE_LINE_ID = re.compile(r"SL-\d{3,4}")

    def _init_style_lines(self, index):
        """The style reference library is optional like technique cards: a bad file disables
        only the library. Pinned by `style_lines_sha256` in the manifest."""
        try:
            pinned = index.get("style_lines_sha256")
            if not (isinstance(pinned, str) and re.fullmatch(r"[a-f0-9]{64}", pinned)):
                raise ValueError("style_lines_unpinned")
            relative = self._files["style_lines"]
            self._hashes[relative] = self._digest(self._read(relative))
            if self._hashes[relative] != pinned:
                raise KnowledgeError("knowledge_hash_mismatch")
            self._style_lines = self._load_style_lines()
        except (KnowledgeError, KeyError, TypeError, ValueError, AttributeError) as exc:
            self._style_lines = {}
            self.style_lines_error = (
                str(exc) if isinstance(exc, KnowledgeError) else "knowledge_style_lines_invalid"
            )
            self._hashes.pop(self._files.pop("style_lines", None), None)

    def _load_style_lines(self):
        value = json.loads(self._verified(self._files["style_lines"]))
        scenes, styles, rows = value["scenes"], value["styles"], value["lines"]
        if not (
            isinstance(scenes, dict)
            and isinstance(styles, dict)
            and isinstance(rows, list)
            and 0 < len(rows) <= self.MAX_STYLE_LINES
        ):
            raise ValueError()
        out_styles = {}
        for name, style in styles.items():
            if not isinstance(style, dict) or not str(style.get("what", "")).strip():
                raise ValueError()
            tips = style.get("tips", [])
            if not isinstance(tips, list) or any(not isinstance(x, str) for x in tips):
                raise ValueError()
            out_styles[str(name)] = {"what": str(style["what"]), "tips": list(tips)}
        seen, out = set(), []
        for row in rows:
            if not isinstance(row, dict) or not self.STYLE_LINE_ID.fullmatch(str(row.get("id"))):
                raise ValueError()
            if row["id"] in seen or row["style"] not in out_styles or row["scene"] not in scenes:
                raise ValueError()
            line = row["line"]
            if not isinstance(line, str) or not line.strip():
                raise ValueError()
            seen.add(row["id"])
            if not isinstance(row.get("small", False), bool):
                raise ValueError()
            out.append(
                {
                    "id": row["id"],
                    "style": row["style"],
                    "scene": row["scene"],
                    "line": line,
                    "small": bool(row.get("small", False)),
                }
            )
        return {
            "version": str(value.get("version", "")),
            "scenes": {str(k): str(v) for k, v in scenes.items()},
            "styles": out_styles,
            "lines": out,
        }

    def style_lines(self):
        """{version, scenes, styles: {name: {what, tips}}, lines: [{id, style, scene, line}]}
        (deep copy); {} without the file or when it was rejected at load. Raises
        KnowledgeError when the file changed after load."""
        if "style_lines" not in self._files:
            return {}
        self._verified(self._files["style_lines"])
        return copy.deepcopy(self._style_lines)
