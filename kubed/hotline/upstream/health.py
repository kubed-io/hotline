"""``Health``: the liveness route, as kubed-mcp's health built-in will serve it.

A component reports through an optional ``health(section)`` member, which returns a
model, a dict or None, cheaply and with no I/O (HLT-2). ``GET /health`` answers 200
with ``{status, name, version, components: {<key>: <health()>}}`` for as long as the
server serves (HLT-4). Hotline's components already define ``health``, so when
kubed-mcp serves the route itself, this file goes and nothing else changes.

Not here: ``/started``, ``/ready`` and ``ready()`` (HLT-3, HLT-5).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from kubed.mcp import Component
from pydantic import BaseModel

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

log = logging.getLogger(__name__)


class HealthBody(BaseModel):
    status: str
    name: str
    version: str
    components: dict[str, Any]


def _key(component: Component) -> str:
    """A component's key: its ``name``, else its section's key, else its class name."""
    name = getattr(component, "name", None)
    if name:
        return name
    section = component.section
    stamp = None if section is None else vars(section).get("__kubed_config_key__")
    return stamp or type(component).__name__


class Health(Component):
    """Serves ``/health`` from what ``reporting`` report."""

    def __init__(self, reporting: Sequence[Component], *, version: str) -> None:
        self._reporting = tuple(reporting)
        self._version = version

    def register(self, mcp: QuickMCP, section: BaseModel | None) -> None:
        from starlette.requests import Request
        from starlette.responses import JSONResponse, Response

        from .routes import resolve, route

        @route(mcp, "GET", "/health", response=HealthBody, public=True, tags=["probes"])
        async def health(_request: Request) -> Response:
            """Liveness: what each component reports. Never calls a backend."""
            reports: dict[str, Any] = {}
            for component in self._reporting:
                report = getattr(component, "health", None)
                if report is None:
                    continue
                try:
                    given = (
                        None
                        if component.section is None
                        else await resolve(mcp, component.section)
                    )
                    value = report(given)
                except Exception as error:  # noqa: BLE001  # one component never fails the probe
                    log.error(
                        "%s.health failed: %s",
                        type(component).__qualname__,
                        type(error).__name__,
                    )
                    value = {"status": "failed"}
                if isinstance(value, BaseModel):
                    value = value.model_dump(mode="json")
                if value is not None:
                    reports[_key(component)] = value
            body = HealthBody(
                status="ok",
                name=mcp.server.name,
                version=self._version,
                components=reports,
            )
            return JSONResponse(body.model_dump(mode="json"))
