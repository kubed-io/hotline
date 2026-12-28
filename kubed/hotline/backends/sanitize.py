"""Taking credentials out of text a caller may read (BCK-15)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from kubed.mcp import ConfigError
from pydantic import BaseModel, SecretStr

# The userinfo of a URL: everything between ``://`` and the ``@`` before the host.
USERINFO = re.compile(r"(?<=://)[^/\s'\"]+@")


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """``text`` with URL userinfo as ``***@`` and each secret as ``***``."""
    text = USERINFO.sub("***@", text)
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(secret, "***")
    return text


def redact_data(value: Any, secrets: Iterable[str] = ()) -> Any:
    """``value`` with every string in it redacted, through its dicts and lists: a
    data part's JSON or a pending input's metadata. Keys and other values are kept."""
    secrets = tuple(secrets)
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, Mapping):
        return {key: redact_data(item, secrets) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_data(item, secrets) for item in value]
    return value


def secrets_of(config: BaseModel) -> list[str]:
    """Every ``SecretStr`` value in ``config``, through its nested models, lists and
    dicts, once each and in order: what ``redact`` takes out for any backend.

    A reference is read now; one that finds nothing has nothing to take out, and is
    skipped (CFG-21), so redaction never fails what it guards."""
    found: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, SecretStr):
            try:
                secret = value.get_secret_value()
            except ConfigError:
                return  # its text names the reference: nothing of it goes on
            if secret and secret not in found:
                found.append(secret)
        elif isinstance(value, BaseModel):
            for name in type(value).model_fields:
                walk(getattr(value, name))
        elif isinstance(value, Mapping):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                walk(item)

    walk(config)
    return found
