"""Real-time recognition request; no direct network or key access."""

from workbench.execution.models import CallRequest, canonical

STREAM_RESOURCE = "volc.seedasr.sauc.duration"


STREAM_OPERATION = "asr.stream"


def build_live_stream_request(feed, limit):
    body = {
        "user": {"uid": "boban-open"},
        "audio": {"format": "pcm", "codec": "raw", "rate": 16000, "bits": 16, "channel": 1},
        "request": {
            "model_name": "bigmodel",
            "enable_itn": True,
            "enable_punc": True,
            "enable_ddc": False,
            "show_utterances": True,
            "enable_nonstream": True,
            "result_type": "full",
            "end_window_size": 800,
        },
        "_workbench_live_feed": feed.identity,
        "_workbench_packet_ms": 200,
    }
    request = CallRequest(
        "doubao",
        STREAM_OPERATION,
        "doubao-live-pcm-v1",
        body=canonical(body),
        headers=(("X-Api-Resource-Id", STREAM_RESOURCE),),
        audio_ms=feed.maximum_ms,
        live_audio=feed,
    )
    request.validate(limit)
    return request
