"""Compact HTTP payload for GET /accounts/{key}/profile.

``service.profile`` returns the same portrait three times (``analysis``, ``persona``,
``confirmation``) plus its source manifests and program bookkeeping: 500–700 KB for a
portrait with real data. Internal callers keep the full view; only the HTTP response is
compacted, and the web client (``frontend/src/entertainment/profile-payload.ts``) restores
exactly the shape the pages always read:

* ``analysis`` is not sent (it is the same object as ``persona``);
* ``confirmation`` is sent as ``{"same_as": "persona"}`` when a portrait exists;
* ``DETAIL_FIELDS`` below are left out of ``persona`` (no page reads them); their names are
  listed in ``persona.detail_omitted`` so a reader can tell "not sent" from "not there";
* ``persona.citations`` only keeps the ids something that is sent refers to (the rest were
  only referred to by the omitted bookkeeping), and drops a citation's empty ``transcript``
  (``""``) / ``by_author`` (``null``), noting which in ``"~"`` (bit 1 / bit 2);
* ``persona.entries`` goes as ``{columns, rows, absent, enums}``: one key list, a value array
  per entry, ``absent`` = for each row the column indexes that entry did not have, ``enums`` =
  for a column of a few repeated strings, the distinct values (rows hold their index);
  ``persona.citations`` goes the same way with an ``ids`` list, and entries' ``evidence_ids``
  hold positions in that list (``refs``; an id not in it stays a string);
* the parts that are the same for every portrait (``tag_library``, ``persona.slot_titles``,
  ``persona.module_titles``) are left out when they equal the current constants; the answer
  carries ``static_ref`` and the client reads them once from ``GET /profile-static``.

H-6 target: a real 104-entry portrait from 93 KB to under 50 KB (before gzip).
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache

from .persona import taglib
from .persona.schema import MODULE_TITLES, SLOT_TITLES

PAYLOAD_VERSION = "compact-2"
LEGACY_VERSION = "compact-1"
LEGACY_DETAIL_FIELDS = ("source_manifest", "input_manifest")
# Only a client that sends this header gets compact-2; an old tab open during a release (and
# any other reader) keeps the compact-1 shape it understands.
REQUEST_HEADER = "x-profile-payload"
DETAIL_FIELDS = (
    "source_manifest",
    "input_manifest",
    "tag_candidates_rejected",
    "read_evidence_ids",
    "dropped",
)
CITATION_DEFAULTS = {"transcript": "", "by_author": None}
CITATION_BITS = {"transcript": 1, "by_author": 2}


def _strings(value, out: set):
    if isinstance(value, str):
        out.add(value)
    elif isinstance(value, dict):
        for item in value.values():
            _strings(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _strings(item, out)


def _slim_citation(value):
    """Leave out an empty ``transcript`` / ``by_author``; ``"~"`` says which (bit 1 / bit 2),
    so the client restores exactly those and never adds a field the citation did not have."""
    if not isinstance(value, dict) or "~" in value:
        return value
    mask, out = 0, {}
    for name, item in value.items():
        bit = CITATION_BITS.get(name)
        if bit and item == CITATION_DEFAULTS[name] and type(item) is type(CITATION_DEFAULTS[name]):
            mask |= bit
        else:
            out[name] = item
    return {**out, "~": mask} if mask else value


def _citations(persona: dict, citations: dict) -> dict:
    referred: set = set()
    _strings({key: value for key, value in persona.items() if key != "citations"}, referred)
    return {key: _slim_citation(value) for key, value in citations.items() if key in referred}


def _columns(entries):
    """One key list plus a value array per entry (JSON keys are most of an entry's bytes).

    ``absent``: per row, the column indexes that entry did not have. ``enums``: for a column
    whose values are a few repeated strings (status, origin, slot…), the distinct values once,
    with each row holding the index instead."""
    if not isinstance(entries, list) or len(entries) < 2:
        return entries
    if not all(isinstance(item, dict) for item in entries):
        return entries
    columns: list = []
    for item in entries:
        columns.extend(key for key in item if key not in columns)
    rows, absent = [], {}
    for index, item in enumerate(entries):
        rows.append([item.get(key) for key in columns])
        missing = [n for n, key in enumerate(columns) if key not in item]
        if missing:
            absent[str(index)] = missing
    enums = {}
    for n, key in enumerate(columns):
        present = [item[key] for item in entries if key in item]
        if len(present) < 8 or not all(isinstance(value, str) for value in present):
            continue
        values = list(dict.fromkeys(present))
        if len(values) * 2 > len(present):
            continue
        position = {value: i for i, value in enumerate(values)}
        enums[str(n)] = values
        for item, row in zip(entries, rows, strict=True):
            if key in item:
                row[n] = position[item[key]]
    return {"columns": columns, "rows": rows, "absent": absent, "enums": enums}


def _keyed_columns(mapping):
    """A dict of same-shaped dicts (citations) as ``{ids, ...columns}``."""
    if not isinstance(mapping, dict) or len(mapping) < 2:
        return mapping
    table = _columns(list(mapping.values()))
    if not isinstance(table, dict):
        return mapping
    return {"ids": list(mapping), **table}


def _refs(table, citations):
    """Entries' ``evidence_ids`` repeat long citation ids: send the position in
    ``citations.ids`` instead (``refs`` names the column); ids not in that list stay strings."""
    if not isinstance(table, dict) or not isinstance(citations, dict) or "ids" not in citations:
        return table
    if "evidence_ids" not in table["columns"]:
        return table
    n = table["columns"].index("evidence_ids")
    absent = table["absent"]
    cells = [
        row[n] for index, row in enumerate(table["rows"]) if n not in absent.get(str(index), [])
    ]
    # Only plain string ids: a number would read back as a position.
    if str(n) in table["enums"] or not all(
        isinstance(cell, list) and all(isinstance(ref, str) for ref in cell) for cell in cells
    ):
        return table
    position = {key: i for i, key in enumerate(citations["ids"])}
    for index, row in enumerate(table["rows"]):
        if n in absent.get(str(index), []):
            continue
        row[n] = [position.get(ref, ref) for ref in row[n]]
    return {**table, "refs": {str(n): "citations"}}


@lru_cache(maxsize=1)
def profile_static() -> dict:
    """What every portrait shares; served by GET /profile-static and cached by the client."""
    body = {
        "tag_library": taglib.library_view(),
        "slot_titles": dict(SLOT_TITLES),
        "module_titles": dict(MODULE_TITLES),
    }
    digest = hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()[:16]
    return {"version": digest, **body}


def _same(value, constant) -> bool:
    # Stored portraits went through JSON: compare by value with string keys.
    return json.loads(json.dumps(value, ensure_ascii=False)) == json.loads(
        json.dumps(constant, ensure_ascii=False)
    )


def compact_profile(view: dict, version: str = LEGACY_VERSION) -> dict:
    if version != PAYLOAD_VERSION:
        return _compact_legacy(view)
    out = {key: value for key, value in view.items() if key != "analysis"}
    persona = view.get("persona")
    if isinstance(persona, dict) and persona:  # an empty one keeps the placeholder
        omitted = [field for field in DETAIL_FIELDS if field in persona]
        slim = {key: value for key, value in persona.items() if key not in DETAIL_FIELDS}
        if isinstance(slim.get("citations"), dict):
            slim["citations"] = _keyed_columns(_citations(slim, slim["citations"]))
        if "entries" in slim:
            slim["entries"] = _refs(_columns(slim["entries"]), slim.get("citations"))
        static = profile_static()
        shared = [
            key
            for key in ("slot_titles", "module_titles")
            if key in slim and _same(slim[key], static[key])
        ]
        for key in shared:
            del slim[key]
        out["persona"] = {**slim, "detail_omitted": omitted, "static_omitted": shared}
        out["confirmation"] = {"same_as": "persona"}
    static = profile_static()
    if "tag_library" in out and _same(out["tag_library"], static["tag_library"]):
        del out["tag_library"]
        out["tag_library_omitted"] = True
    out["static_ref"] = static["version"]
    out["payload"] = PAYLOAD_VERSION
    return out


def _compact_legacy(view: dict) -> dict:
    """compact-1 (F17): the portrait once, without its two source manifests."""
    out = {key: value for key, value in view.items() if key != "analysis"}
    persona = view.get("persona")
    if isinstance(persona, dict) and persona:
        omitted = [field for field in LEGACY_DETAIL_FIELDS if field in persona]
        out["persona"] = {
            **{key: value for key, value in persona.items() if key not in LEGACY_DETAIL_FIELDS},
            "detail_omitted": omitted,
        }
        out["confirmation"] = {"same_as": "persona"}
    out["payload"] = LEGACY_VERSION
    return out
