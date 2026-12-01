"""Small media value types."""

from dataclasses import dataclass, field


class MediaError(ValueError):
    """Only a static reason code may cross the media boundary, never a URL/stderr."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class MediaLimits:
    max_input_bytes: int = 256 * 1024 * 1024
    max_output_bytes: int = 256 * 1024 * 1024
    wall_seconds: float = 120
    io_timeout_seconds: float = 10
    max_redirects: int = 3

    def __post_init__(self):
        if not (0 < self.max_input_bytes <= 2**40 and 0 < self.max_output_bytes <= 2**40):
            raise MediaError("invalid_byte_limit")
        if not (0 < self.wall_seconds <= 14400 and 0 < self.io_timeout_seconds <= 60):
            raise MediaError("invalid_time_limit")
        if not 0 <= self.max_redirects <= 5:
            raise MediaError("invalid_redirect_limit")


@dataclass(frozen=True)
class SourceLocator:
    """Constructed by a trusted provider adapter, never from an HTTP request DTO."""

    source_id: str
    url: str = field(repr=False)
