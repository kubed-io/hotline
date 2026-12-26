"""Finding the installed notifiers: the ``notifiers.hotline.kubed.io`` entry points,
read by kubed-mcp's ``Group``, and Hotline's own checks on each, as for backends."""

from __future__ import annotations

from typing import get_args

from kubed.mcp.entrypoints import Group

from .base import Notifier, NotifierConfig

GROUP = "notifiers.hotline.kubed.io"

# Refuses an entry that isn't a Notifier subclass or whose name isn't its kind, two
# distributions registering one name, and an empty group; imports each entry once.
NOTIFIERS = Group(
    GROUP, base=Notifier, name_attr="kind", required=True, distribution="kubed-hotline"
)


class NotifierError(TypeError):
    """An entry point that isn't a usable notifier. Names the entry, never a value."""


def discover_notifiers() -> dict[str, type[Notifier]]:
    """Every installed notifier class, and every one a test added, by its kind, in
    name order. Not cached, as ``backends.discover`` isn't.

    Raises:
        TypeError: from ``NOTIFIERS``: an entry isn't a ``Notifier`` subclass, its
            name isn't its ``kind``, or two distributions register one name.
        RuntimeError: from ``NOTIFIERS``: no notifier is installed at all.
        NotifierError: an entry's ``config`` isn't a ``NotifierConfig`` or doesn't
            narrow ``kind`` to its name.
    """
    return {name: _checked(name, cls) for name, cls in NOTIFIERS.discover().items()}


def _checked(name: str, cls: type[Notifier]) -> type[Notifier]:
    """``cls``, once its ``config`` is what the config needs."""
    where = f"notifier {name!r} ({NOTIFIERS.registered_by(cls)}): "
    model = cls.config
    if not (isinstance(model, type) and issubclass(model, NotifierConfig)):
        raise NotifierError(f"{where}config must subclass NotifierConfig")
    if get_args(model.model_fields["kind"].annotation) != (name,):
        raise NotifierError(
            f"{where}{model.__qualname__} must declare kind: Literal[{name!r}], so an "
            "entry is validated as its own kind"
        )
    return cls
