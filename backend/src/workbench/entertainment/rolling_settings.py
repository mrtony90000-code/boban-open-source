"""Settings keys a rolling release may change.

During ``the release script --rolling-workers`` the controller and the already-rolled workers run
with the new settings file while the other workers still hold the old values in memory,
for a few minutes. A live session moved by the roll switches to the new values at that
moment. A key may be listed here only when both are harmless:

* no other process depends on this process having the same value (not cross-process);
* a session that switches value halfway keeps working (read per round or per answer).

Adding a key: say in the PR why both hold for it (where it is read, what a mixed value
does), and the independent review checks it. Every other key needs the whole-service
release (no ``--rolling-workers``). the release script reads this table from the NEW package.
"""

from __future__ import annotations

ROLLABLE_SETTINGS = {
    # Only together with --with-knowledge (the release script checks it equals the packaged
    # manifest). Each process pins the manifest it loaded from its own release directory;
    # sessions keep the manifest they started with across the move (knowledge_pin.py).
    "knowledge_manifest_sha256": "per process; sessions are pinned by knowledge_pin.py",
    # Read per card round (advice_v2_runtime.fact_overrides) and per assistant answer
    # (assistant_agent); no state is kept between rounds, nothing is shared across processes.
    "knowledge_fact_overrides": "read per round / per answer; no cross-process state",
    # Turns the technique re-rank on/off per round (advice_v2 config -> technique_stats.py);
    # a switched session just gets re-ranked cards from the next round on, or stops.
    "advice_v2_technique_stats": "per-round re-rank switch; no cross-process state",
}


def refused(keys):
    """Keys of a settings change list that need the whole-service release, sorted."""
    return sorted(set(keys) - set(ROLLABLE_SETTINGS))
