"""Finding the installed backends: the ``backends.hotline.kubed.io`` entry points."""

from __future__ import annotations

from functools import cache
from importlib.metadata import entry_points
from typing import get_args

from .base import Backend, BackendConfig

# kubed-mcp is to own discovery (its ENT area, kubed-io/quick-mcp#124): this module
# then becomes Group(GROUP, base=Backend, name_attr="kind", required=True).
GROUP = "backends.hotline.kubed.io"


class BackendError(TypeError):
    """An entry point that isn't a usable backend. Names the entry, never a value."""


@cache
def discover() -> dict[str, type[Backend]]:
    """Every installed backend class, by its kind, in name order.

    Loaded once per process: the config's ``backends`` is typed from it, so it must
    not change under a loaded config.

    Raises:
        BackendError: an entry isn't a ``Backend`` subclass, its name isn't its
            ``kind``, its ``config`` doesn't narrow ``kind`` to that one value, two
            distributions register one name, or no backend is installed at all.
    """
    found: dict[str, type[Backend]] = {}
    owners: dict[str, str] = {}
    for entry in sorted(entry_points(group=GROUP), key=lambda e: e.name):
        owner = entry.dist.name if entry.dist is not None else entry.value
        if entry.name in found:
            raise BackendError(
                f"backend {entry.name!r} is registered by two distributions, "
                f"{owners[entry.name]} and {owner}"
            )
        owners[entry.name] = owner
        found[entry.name] = _checked(entry.name, entry.value, entry.load())
    if not found:
        raise BackendError(
            f"no backend is installed: the entry-point group {GROUP!r} is empty. "
            "Install kubed-hotline (pip install -e . in a checkout), which registers "
            "its own."
        )
    return found


def _checked(name: str, where: str, cls: object) -> type[Backend]:
    if not (isinstance(cls, type) and issubclass(cls, Backend)):
        raise BackendError(f"backend {name!r} ({where}) is not a Backend subclass")
    if getattr(cls, "kind", None) != name:
        raise BackendError(
            f"backend {name!r} ({where}) must set kind = {name!r}: the entry point's "
            "name is the kind a backends entry names"
        )
    model = cls.config
    if not (isinstance(model, type) and issubclass(model, BackendConfig)):
        raise BackendError(f"backend {name!r}: config must subclass BackendConfig")
    if get_args(model.model_fields["kind"].annotation) != (name,):
        raise BackendError(
            f"backend {name!r}: {model.__qualname__} must declare "
            f"kind: Literal[{name!r}], so an entry is validated as its own kind"
        )
    return cls
