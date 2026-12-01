#!/usr/bin/env python3
"""Update the checksums after editing the knowledge library, then check that it still loads."""

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / "knowledge" / "entertainment-v2"
PARTS = {
    "techniques": "techniques_sha256",
    "facts": "facts_sha256",
    "style_lines": "style_lines_sha256",
}


def update(library):
    manifest_path = library / "_后台" / "目录清单.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    def digest(name):
        return hashlib.sha256((library / name).read_bytes()).hexdigest()

    for topic in manifest["topics"]:
        topic["sha256"] = digest(topic["file"])
    manifest["topic_count"] = len(manifest["topics"])
    for part, key in PARTS.items():
        if manifest.get(part):
            manifest[key] = digest(manifest[part])
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )


def check(library):
    """Load the library the way the app does. Returns the problems found."""
    sys.path.insert(0, str(ROOT / "backend" / "src"))
    from workbench.entertainment.knowledge_reader import KnowledgeError, KnowledgeReader
    from workbench.entertainment.persona import style_tags

    try:
        reader = KnowledgeReader(library)
        reader.banned_words()
    except KnowledgeError as error:
        return [str(error)]
    errors = (reader.techniques_error, reader.facts_error, reader.style_lines_error)
    return [error for error in (*errors, style_tags.LOAD_ERROR) if error]


if __name__ == "__main__":
    folder = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else LIBRARY
    update(folder)
    problems = check(folder)
    if problems:
        raise SystemExit("Problems: " + ", ".join(problems))
    print("Knowledge library updated and checked.")
