"""Per-session knowledge pin.

A rolling release with ``--with-knowledge`` moves live sessions from old worker processes
(old library) to new ones (new library). So that every session reads one manifest from
start to end, the advice state records the manifest sha256 when the session starts
(``knowledge_manifest_sha256``), and readers for an older pin come from the archive the
release script leaves in the new release directory:

    <release>/knowledge/entertainment-v2                  this process's library
    <release>/knowledge/_pinned/<sha256>/entertainment-v2  up to ARCHIVE_KEEP earlier ones

An archived reader is opened with the pin as its manifest pin, so KnowledgeReader checks
every file against the manifest exactly as for the live library. The manifest does not list
every file (banned words, compact index, directory), so the release script also writes
``_pinned/<sha256>/files.json`` (every file's sha256) and an archive is used only when its
files match that list exactly. When the pin is not in
the archive (more than ARCHIVE_KEEP knowledge releases during one session, or a local
run), the session falls back to this process's library and one log line says so; live
advice never stops for this.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

# Bump only together with the release script: the release script checks the running release
# carries this marker before it rolls a knowledge change (the first rollout of the pin
# itself must be a rolling release without --with-knowledge).
PIN_PROTOCOL = "knowledge-pin-1"
ARCHIVE_DIR = "_pinned"
ARCHIVE_KEEP = 3  # keep the last 3 manifests
FILE_LIST = "files.json"  # next to <sha>/entertainment-v2, written by the release script
SHA256 = re.compile(r"[0-9a-f]{64}")


def manifest_digest(reader):
    """The sha256 of the loaded manifest file (what settings' pin is compared with)."""
    if not reader:
        return None
    return reader._hashes.get(reader.INDEX_PATH)


def archive_root(reader, pin):
    """Where the archived library for ``pin`` lives next to ``reader``'s library."""
    return Path(reader.root).parent / ARCHIVE_DIR / pin / Path(reader.root).name


def file_list(root):
    """{relative posix path: sha256} of every file under ``root`` (no symlinks allowed)."""
    root = Path(root)
    out = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"symlink in archive: {path.relative_to(root)}")
        if path.is_file():
            out[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def check_file_list(library):
    """The archived library's files are exactly the ones the release script recorded."""
    from .knowledge_reader import KnowledgeError

    try:
        recorded = json.loads((Path(library).parent / FILE_LIST).read_text(encoding="utf-8"))
        actual = file_list(library)
    except (OSError, ValueError):
        raise KnowledgeError("knowledge_archive_files_unavailable") from None
    if recorded != actual:
        raise KnowledgeError("knowledge_archive_files_mismatch")


class PinnedKnowledge:
    """Resolve a session's pin to a reader; cache readers by sha and pins by session."""

    def __init__(self):
        self.readers = {}  # sha -> KnowledgeReader | False (unavailable)
        self.errors = {}  # sha -> why it is unavailable
        self.logged = set()  # (sha, sid) already logged as falling back
        self.pins = {}  # (owner, sid) -> pin | None

    def pin(self, store, owner, sid):
        key = (owner, sid)
        if key not in self.pins:
            try:
                state = store.get(owner, sid) or {}
            except Exception as exc:  # a failed read never stops live advice (not cached)
                if ("read", sid) not in self.logged:  # one line per session, not per poll
                    self.logged.add(("read", sid))
                    log.warning("knowledge pin read failed sid=%s (%s)", (sid or "")[:8], exc)
                return None
            value = state.get("knowledge_manifest_sha256")
            if not (isinstance(value, str) and SHA256.fullmatch(value)):
                value = None  # sessions started before the pin existed use this process's
            if state:  # unknown sessions are not cached (the state may appear later)
                self.pins[key] = value
            return value
        return self.pins[key]

    def reader(self, own, pin, *, sid=None):
        if not own or not pin or pin == manifest_digest(own):
            return own
        if pin not in self.readers:
            from .knowledge_reader import KnowledgeError, KnowledgeReader

            try:
                root = archive_root(own, pin)
                check_file_list(root)
                self.readers[pin] = KnowledgeReader(root, manifest_sha256=pin)
                self.errors.pop(pin, None)
            except (KnowledgeError, OSError) as exc:
                self.readers[pin] = False
                self.errors[pin] = str(exc)
        if self.readers[pin]:
            return self.readers[pin]
        if (pin, sid) not in self.logged:  # one line per session that falls back
            self.logged.add((pin, sid))
            log.warning(
                "knowledge pin unavailable sid=%s pinned=%s using=%s (%s)",
                (sid or "")[:8],
                pin[:12],
                (manifest_digest(own) or "")[:12],
                self.errors.get(pin),
            )
        return own

    def forget(self, owner, sid):
        self.pins.pop((owner, sid), None)
        self.logged = {item for item in self.logged if item[1] != sid}


def merged_banned(own, pinned):
    """Banned words for a pinned session: this process's list plus the pinned one's.

    A newer list must not be weakened by a pin, and an older one must not lose a word the
    session already relied on; the union keeps both.
    """
    seen = {(row["lower"], row["severity"], row["scope"]) for row in own}
    extra = [row for row in pinned if (row["lower"], row["severity"], row["scope"]) not in seen]
    return [*own, *extra]
