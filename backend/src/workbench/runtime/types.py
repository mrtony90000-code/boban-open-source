from pydantic import TypeAdapter

from workbench.contracts.models import Identifier

_IDENTIFIER = TypeAdapter(Identifier)


def identifier(value: str) -> str:
    return _IDENTIFIER.validate_python(value)
