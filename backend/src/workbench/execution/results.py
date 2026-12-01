"""Keep credentials and signed URLs out of stored diagnostics."""

import re

from .models import ExecutionDenied

DENIED = {
    "authorization", "api_key", "access_token", "cookie", "set_cookie", "secret", "signed_url",
}


def reject_sensitive(value, secrets=()):
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower().replace("-", "_") in DENIED:
                raise ExecutionDenied("sensitive_result_field")
            reject_sensitive(child, secrets)
    elif isinstance(value, (list, tuple)):
        for child in value:
            reject_sensitive(child, secrets)
    elif isinstance(value, str):
        if any(secret and secret in value for secret in secrets):
            raise ExecutionDenied("credential_echo_rejected")
        if re.search(r"https?://[^\s]*[?]", value, re.I):
            raise ExecutionDenied("signed_or_query_url_rejected")
