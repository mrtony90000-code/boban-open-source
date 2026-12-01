"""Voiceprints are not part of the open edition: nothing is collected or stored."""


class VoiceprintVault:
    @classmethod
    def from_settings(cls, store, settings):
        return None


def status(store, owner, account_id, current_marker=None):
    return {"stored": False}


def delete_row(store, owner, account_id):
    return 0
