"""Vendor-name check for generated text."""


def names_vendor(text):
    from .errors.public_text import VENDOR_PATTERN

    return bool(VENDOR_PATTERN.search(text))


def apply(snapshot, portrait):
    return snapshot
