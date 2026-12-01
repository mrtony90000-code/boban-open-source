"""Formal transcript straight from the streamed recognition (降本 1).

Every 20-second piece is already streamed for the live preview with ``enable_nonstream``
(二遍识别): once the last packet is sent the stream's final frame carries the whole piece,
every utterance re-recognised and marked ``definite``. With the setting
``live_asr_final_source = "stream"`` that final frame becomes the piece's formal transcript and
the separate file recognition (极速版) is only called when the stream did not deliver a usable
final. The default ``"flash"`` keeps the old behaviour (file recognition for every piece).

Measured on 3,372 stored pieces plus 60 replays:
the text matches the file recognition for the streamer's own speech; the differences are
punctuation, number style and background-song lyrics. The streamed utterances are coarse
(several sentences, end time stretched to the piece end), so they are re-split here at word
pauses with the per-word timings the stream returns; the voiceprint needs tight spans.
"""

from __future__ import annotations

# A pause this long between two words starts a new utterance (turbo-like sentence spans).
SPLIT_PAUSE_MS = 800
# Opening marks belong to the next sentence, not to the punctuation that ends this one.
OPENING = frozenset("“‘「『《（([【〈")


def final_source(settings) -> str:
    """``"stream"`` only when explicitly configured; anything else is the old ``"flash"``."""
    value = settings.get("live_asr_final_source", "flash") if settings else "flash"
    return "stream" if isinstance(value, str) and value.strip().lower() == "stream" else "flash"


def _ms(value):
    return value if type(value) is int and value >= 0 else None


def _words(item):
    words = item.get("words")
    if not isinstance(words, list):
        return []
    valid = []
    for word in words:
        if not isinstance(word, dict) or not isinstance(word.get("text"), str):
            return []
        if not word["text"].strip():
            continue  # the stream's blank separators between English words (timed -1)
        start = word.get("start_time")
        # Like utterances, a word starting at 0 ms may come without its start time.
        start = 0 if start is None and not valid else _ms(start)
        end = _ms(word.get("end_time"))
        if start is None or end is None or end < start:
            return []
        if valid and start < valid[-1]["start_time"]:
            return []
        valid.append({"text": word["text"], "start_time": start, "end_time": end})
    return valid


def _align(text, words):
    """Character index in ``text`` just after each word, or None if they do not line up.

    Words carry no punctuation; letters/digits/CJK must appear in the text in order.
    """
    ends, position = [], 0
    for word in words:
        letters = [char.lower() for char in word["text"] if char.isalnum()]
        for letter in letters:
            while position < len(text) and not text[position].isalnum():
                position += 1
            if position >= len(text) or text[position].lower() != letter:
                return None
            position += 1
        ends.append(position)
    return ends


def _span(start, end, duration_ms, floor):
    start = max(start, floor)
    end = min(end, duration_ms)
    if end <= start:
        return None
    return start, end


def _split(item, duration_ms, floor):
    text = item.get("text")
    if not isinstance(text, str) or not text.strip():
        return []  # a silent placeholder utterance: nothing to label or show
    start = item.get("start_time")
    # The stream omits a zero start time (default value), it does not mean "unknown".
    start = 0 if start is None else _ms(start)
    end = _ms(item.get("end_time"))
    words = _words(item)
    ends = _align(text, words) if words else None
    if not words or ends is None:
        if words:  # cannot split the text, but the word timings still tighten the span
            start, end = words[0]["start_time"], words[-1]["end_time"]
        span = _span(start, end, duration_ms, floor) if start is not None and end else None
        if span is None:
            return [{"text": text.strip(), "definite": True}]
        return [
            {"text": text.strip(), "start_time": span[0], "end_time": span[1], "definite": True}
        ]
    groups, current = [], [0]
    for index in range(1, len(words)):
        if words[index]["start_time"] - words[index - 1]["end_time"] >= SPLIT_PAUSE_MS:
            groups.append(current)
            current = []
        current.append(index)
    groups.append(current)
    pieces, cut = [], 0
    for number, group in enumerate(groups):
        stop = ends[group[-1]]
        if number == len(groups) - 1:
            stop = len(text)
        else:
            while (
                stop < len(text)
                and not text[stop].isalnum()
                and not text[stop].isspace()
                and text[stop] not in OPENING
            ):
                stop += 1  # keep the sentence's own punctuation with it
        piece_text = text[cut:stop].strip()
        cut = stop
        span = _span(
            words[group[0]]["start_time"], words[group[-1]]["end_time"], duration_ms, floor
        )
        if not piece_text:
            continue
        if span is None:
            pieces.append({"text": piece_text, "definite": True})
            continue
        floor = span[1]
        pieces.append(
            {"text": piece_text, "start_time": span[0], "end_time": span[1], "definite": True}
        )
    return pieces


def stream_final(body, duration_ms):
    """``(text, utterances)`` from the stream's last frame, or None to use file recognition.

    None when: no result, an empty text (file recognition decides silence, as before), or any
    utterance not yet ``definite`` (the second pass did not finish).
    """
    result = body.get("result") if isinstance(body, dict) else None
    if isinstance(result, list):
        result = result[0] if len(result) == 1 else None
    if not isinstance(result, dict):
        return None
    text, utterances = result.get("text"), result.get("utterances")
    if not isinstance(text, str) or not text.strip() or not isinstance(utterances, list):
        return None
    if not utterances or not all(
        isinstance(item, dict) and item.get("definite") is True for item in utterances
    ):
        return None
    out, floor = [], 0
    for item in utterances:
        for piece in _split(item, duration_ms, floor):
            out.append(piece)
            if "end_time" in piece:
                floor = piece["end_time"]
    if not out:
        return None
    return text[:16_000], out
