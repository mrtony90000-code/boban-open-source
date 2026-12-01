"""Speaker attribution (voiceprints) is not part of the open edition."""

ENROLL_READY = 8
MODEL_SHA256 = ""


def shared_embedder(model_path, threads=2):
    raise RuntimeError("speaker_not_available")


class SpeakerAttributor:
    def __init__(self, embed, **_):
        raise RuntimeError("speaker_not_available")
