"""The notifier interface: what tells an outside system that mail waits (MAIL-38).

A notifier is a class that subclasses ``Notifier``, names its ``kind``, and is named
in the ``notifiers.hotline.kubed.io`` entry-point group of its distribution::

    [project.entry-points."notifiers.hotline.kubed.io"]
    my_kind = "my_package.notifier:MyNotifier"

That is the whole registration, as it is for a backend (PKG-12). Hotline's own
``webhook`` is registered the same way.

Hotline decides when to notify; a notifier only sends. One instance serves every
``notifiers`` entry of its kind, and the container builds it, so its ``__init__``
takes what it needs by annotation (``httpx2.AsyncClient``, a config section).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar, Generic, TypeVar

from pydantic import BaseModel, Field, field_validator

from ..backends.base import STRICT
from ..domain import InvalidSelection, Notification, Selection, addresses_of


class NotifierConfig(BaseModel):
    """One entry of the config's ``notifiers``, what every kind has (CFG-19).

    A notifier subclasses it, narrows ``kind`` to a ``Literal`` of its own, and adds
    its own fields. Keep ``model_config = STRICT`` in the subclass.
    """

    model_config = STRICT

    kind: str = Field(description="The installed notifier this entry is for.")
    addresses: str = Field(
        description="The names it covers (MAIL-41): a selection in Hotline-Agents' "
        "grammar, names and globs, with no alias, no label: item and no full address. "
        "An exact name of a configured agent fails the load; a glob passes over one."
    )

    listener: str | None = Field(
        None,
        description="The subject (a JWT's sub, never its user name) that reads the "
        "names it covers (MAIL-26); admin is the server token's admin, never a JWT. "
        "Required when oidc.issuer is set, and left out without it: without OIDC "
        "every caller is the listener.",
    )

    @field_validator("addresses")
    @classmethod
    def _addresses_is_a_selection(cls, addresses: str) -> str:
        """Names its item by position only, never its text (CFG-19)."""
        try:
            addresses_of(addresses)
        except InvalidSelection as refused:
            raise ValueError(str(refused)) from None
        return addresses

    @field_validator("listener")
    @classmethod
    def _listener_is_not_blank(cls, listener: str | None) -> str | None:
        """A subject, never blank (CFG-19); quotes no value."""
        if listener is not None and not listener.strip():
            raise ValueError("must not be blank")
        return listener

    @property
    def selection(self) -> Selection:
        """``addresses``, parsed."""
        return addresses_of(self.addresses)


class NotifyFailed(Exception):
    """A notification that did not go out. Its text names no URL, host or token, so
    whoever logs it leaks nothing."""


C = TypeVar("C", bound=NotifierConfig)


class Notifier(ABC, Generic[C]):
    """One kind of notifier (MAIL-38). ``notify`` raises on any failure, and never
    retries: the next repeat tries again."""

    kind: ClassVar[str]
    """The ``kind`` a notifiers entry names, and this class's entry-point name."""

    config: ClassVar[type[NotifierConfig]] = NotifierConfig
    """The model a notifiers entry of this kind is validated as."""

    @abstractmethod
    async def notify(self, entry: C, notification: Notification) -> None:
        """Sends ``notification`` as ``entry`` says.

        Raises:
            NotifyFailed: it did not go out. Any other exception is a failure too.
        """
