"""Taking credentials out of text a caller may read (BCK-15)."""

from __future__ import annotations

import re
from collections.abc import Iterable

# The userinfo of a URL: everything between ``://`` and the ``@`` before the host.
USERINFO = re.compile(r"(?<=://)[^/\s'\"]+@")


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """``text`` with URL userinfo as ``***@`` and each secret as ``***``."""
    text = USERINFO.sub("***@", text)
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(secret, "***")
    return text
