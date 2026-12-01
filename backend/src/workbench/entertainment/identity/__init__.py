"""User layer above workspaces.

The workspace ``owner`` keeps its meaning; this package adds users, sessions and memberships in
a separate database ``identity.sqlite3``.  ``auth_mode`` (off | optional | required) decides
how the HTTP layer resolves ``request.state.owner``.
"""

from .errors import IdentityError

__all__ = ["IdentityError"]
