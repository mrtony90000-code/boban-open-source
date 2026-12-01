"""JSON responses for the entertainment app: every payload passes ``scrub_public`` first."""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

from .public_text import scrub_public


class PublicJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        return super().render(scrub_public(content))
