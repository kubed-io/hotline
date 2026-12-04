"""Finding the installed backends: the ``backends.hotline.kubed.io`` entry points,
read by kubed-mcp's ``Group``, and Hotline's own checks on each."""

from __future__ import annotations

from typing import get_args

from kubed.mcp.entrypoints import Group

from .base import Backend, BackendConfig

GROUP = "backends.hotline.kubed.io"

# Refuses an entry that isn't a Backend subclass or whose name isn't its kind, two
# distributions registering one name, and an empty group; imports each entry once.
BACKENDS = Group(
    GROUP, base=Backend, name_attr="kind", required=True, distribution="kubed-hotline"
)


class BackendError(TypeError):
    """An entry point that isn't a usable backend. Names the entry, never a value."""


def discover() -> dict[str, type[Backend]]:
    """Every installed backend class, and every one a test added, by its kind, in
    name order.

    Not cached: ``BACKENDS`` imports each entry once and fixes the union a loaded
    config is typed by, and these checks are cheap. A test's ``BACKENDS.add`` is seen
    only while it lasts.

    Raises:
        TypeError: from ``BACKENDS``: an entry isn't a ``Backend`` subclass, its
            name isn't its ``kind``, or two distributions register one name.
        RuntimeError: from ``BACKENDS``: no backend is installed at all.
        BackendError: an entry's ``config`` isn't a ``BackendConfig``, doesn't
            narrow ``kind`` to its name, or lacks a field ``agent_fields`` names.
    """
    return {name: _checked(name, cls) for name, cls in BACKENDS.discover().items()}


def _checked(name: str, cls: type[Backend]) -> type[Backend]:
    """``cls``, once its ``config`` and ``agent_fields`` are what the config needs."""
    where = f"backend {name!r} ({BACKENDS.registered_by(cls)}): "
    model = cls.config
    if not (isinstance(model, type) and issubclass(model, BackendConfig)):
        raise BackendError(f"{where}config must subclass BackendConfig")
    if get_args(model.model_fields["kind"].annotation) != (name,):
        raise BackendError(
            f"{where}{model.__qualname__} must declare kind: Literal[{name!r}], so an "
            "entry is validated as its own kind"
        )
    for field in cls.agent_fields:
        if field not in model.model_fields:
            raise BackendError(
                f"{where}agent_fields names {field}, which {model.__qualname__} does "
                "not have"
            )
    return cls
