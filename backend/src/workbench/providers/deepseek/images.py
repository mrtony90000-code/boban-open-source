"""Bounded, locally constructed JPEG inputs. No remote image URLs or loggable bytes."""

import base64
import binascii
from dataclasses import dataclass, field

from workbench.execution.models import ExecutionDenied
from workbench.runtime.types import identifier

MAX_IMAGES = 8
MAX_IMAGE_BYTES = 256 * 1024
MAX_IMAGE_SIDE = 1280
MAX_MULTIMODAL_BYTES = 3 * 1024 * 1024
# Official vision guide caps a single image at 1024 tokens. Reserve that ceiling,
# rather than billing the base64 alphabet as text tokens.
IMAGE_TOKEN_CEILING = 1024


def jpeg_dimensions(data):
    if not isinstance(data, bytes) or not 4 <= len(data) <= MAX_IMAGE_BYTES:
        raise ExecutionDenied("flash_image_size_invalid")
    if data[:2] != b"\xff\xd8":
        raise ExecutionDenied("flash_image_requires_jpeg")
    offset = 2
    while offset + 4 <= len(data):
        if data[offset] != 0xFF:
            raise ExecutionDenied("flash_image_jpeg_invalid")
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        marker = data[offset]
        offset += 1
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            continue
        length = int.from_bytes(data[offset : offset + 2], "big")
        if length < 2 or offset + length > len(data):
            raise ExecutionDenied("flash_image_jpeg_invalid")
        if marker in (0xC0, 0xC1, 0xC2):
            height = int.from_bytes(data[offset + 3 : offset + 5], "big")
            width = int.from_bytes(data[offset + 5 : offset + 7], "big")
            if not 1 <= width <= MAX_IMAGE_SIDE or not 1 <= height <= MAX_IMAGE_SIDE:
                raise ExecutionDenied("flash_image_dimensions_invalid")
            return width, height
        offset += length
    raise ExecutionDenied("flash_image_jpeg_invalid")


@dataclass(frozen=True)
class FlashImage:
    frame_id: str
    relative_ms: int
    data: bytes = field(repr=False)

    def __post_init__(self):
        identifier(self.frame_id)
        if type(self.relative_ms) is not int or self.relative_ms < 0:
            raise ExecutionDenied("flash_image_timestamp_invalid")
        jpeg_dimensions(self.data)

    def parts(self):
        return [
            {"type": "text", "text": f"frame_id={self.frame_id}; relative_ms={self.relative_ms}"},
            {
                "type": "image_url",
                "image_url": {
                    "url": "data:image/jpeg;base64," + base64.b64encode(self.data).decode("ascii"),
                    "detail": "original",
                },
            },
        ]


def request_input_units(body, *, text_byte_limit=100_000):
    """Validate user-only bounded data images; return text bytes + image token cap."""
    text_bytes, images = 0, 0
    for message in body["messages"]:
        content = message.get("content")
        if isinstance(content, str):
            text_bytes += len(content.encode())
            continue
        if message.get("role") != "user" or not isinstance(content, list):
            raise ExecutionDenied("flash_image_user_only")
        for part in content:
            if not isinstance(part, dict):
                raise ExecutionDenied("flash_image_part_invalid")
            if part.get("type") == "text" and set(part) == {"type", "text"}:
                if not isinstance(part["text"], str):
                    raise ExecutionDenied("flash_image_part_invalid")
                text_bytes += len(part["text"].encode())
            elif part.get("type") == "image_url" and set(part) == {"type", "image_url"}:
                value = part["image_url"]
                if not isinstance(value, dict) or set(value) != {"url", "detail"}:
                    raise ExecutionDenied("flash_image_part_invalid")
                prefix = "data:image/jpeg;base64,"
                if value["detail"] != "original" or not value["url"].startswith(prefix):
                    raise ExecutionDenied("flash_image_local_only")
                encoded = value["url"][len(prefix) :]
                if len(encoded) > ((MAX_IMAGE_BYTES + 2) // 3) * 4:
                    raise ExecutionDenied("flash_image_size_invalid")
                try:
                    data = base64.b64decode(encoded, validate=True)
                except (ValueError, binascii.Error):
                    raise ExecutionDenied("flash_image_base64_invalid") from None
                jpeg_dimensions(data)
                images += 1
            else:
                raise ExecutionDenied("flash_image_part_invalid")
    if images > MAX_IMAGES or text_bytes > text_byte_limit:
        raise ExecutionDenied("flash_image_input_limit")
    return text_bytes, images * IMAGE_TOKEN_CEILING
