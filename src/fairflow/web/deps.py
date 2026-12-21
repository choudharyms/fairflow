"""Shared helpers for Web_App route modules.

Every route module in ``fairflow.web.routes`` uses these helpers instead of
touching ``app.state`` or building responses by hand:

* :func:`get_store` returns the application's :class:`~fairflow.web.store.Store`.
* :func:`render` renders a template inside the shared layout. It adds the
  layout context (``user``, ``csrf_token``, ``nav``, ``nav_items``,
  ``flashes``, ``login_url``, ``current_path``) to the page context.
* :func:`flash` queues a one-time message that the next rendered page shows.
* :func:`redirect` returns a ``303 See Other`` response, the only response a
  successful POST may give, so a browser refresh never repeats an action.

See the module docstring of :mod:`fairflow.web.app` for the full conventions.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from fairflow.web.auth import csrf_token, current_user
from fairflow.web.store import Store

__all__ = [
    "FLASH_KINDS",
    "NAV_ITEMS",
    "NavItem",
    "flash",
    "get_store",
    "layout_context",
    "redirect",
    "render",
]


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str
    href: str


NAV_ITEMS: tuple[NavItem, ...] = (
    NavItem("overview", "Overview", "/"),
    NavItem("farmers", "Farmers", "/farmers"),
    NavItem("cycles", "Cycles", "/cycles"),
    NavItem("scenarios", "Scenarios", "/scenarios"),
    NavItem("history", "History", "/history"),
    NavItem("settings", "Settings", "/settings"),
)
"""Navigation bar entries. Pass ``nav=<key>`` to :func:`render` to mark one current."""

FLASH_KINDS = frozenset({"success", "error", "info"})
SESSION_FLASHES = "flashes"

_store_lock = threading.Lock()


# --------------------------------------------------------------------------- store


def ensure_store(app: FastAPI) -> Store:
    """Return ``app.state.store``, opening the Data_Store on first use.

    The lifespan startup of :func:`fairflow.web.app.create_app` normally opens
    the store, so an unsupported schema version stops the server (Req 15.8).
    This fallback only matters when a client sends requests without running
    the lifespan (for example ``TestClient(app)`` outside a ``with`` block).
    """
    store = getattr(app.state, "store", None)
    if store is None:
        with _store_lock:
            store = getattr(app.state, "store", None)
            if store is None:
                store = Store(app.state.settings.db_path)
                app.state.store = store
    return store


def get_store(request: Request) -> Store:
    """Return the Data_Store of the application that handles ``request``."""
    return ensure_store(request.app)


# --------------------------------------------------------------------------- flash messages


def flash(request: Request, message: str, kind: str = "success") -> None:
    """Queue ``message`` for the next rendered page. ``kind`` is success, error, or info."""
    if kind not in FLASH_KINDS:
        raise ValueError(f"unknown flash kind {kind!r}")
    queued = list(request.session.get(SESSION_FLASHES) or [])
    queued.append({"kind": kind, "message": str(message)})
    request.session[SESSION_FLASHES] = queued


def _pop_flashes(request: Request) -> list[dict[str, str]]:
    queued = request.session.pop(SESSION_FLASHES, None) or []
    return [
        {"kind": str(item.get("kind")), "message": str(item.get("message"))}
        for item in queued
        if isinstance(item, Mapping) and item.get("kind") in FLASH_KINDS
    ]


# --------------------------------------------------------------------------- responses


def _current_path(request: Request) -> str:
    path = request.url.path
    if request.url.query:
        path += "?" + request.url.query
    return path


def _login_url(request: Request) -> str:
    if request.url.path == "/login":
        return "/login"
    return "/login?next=" + quote(_current_path(request), safe="")


def layout_context(request: Request, nav: str | None = None) -> dict[str, Any]:
    """The context every page needs for ``base.html``.

    Reads the session, so it may only be called inside ``SessionMiddleware``.
    """
    return {
        "user": current_user(request),
        "csrf_token": csrf_token(request),
        "nav": nav,
        "nav_items": NAV_ITEMS,
        "flashes": _pop_flashes(request),
        "login_url": _login_url(request),
        "current_path": _current_path(request),
    }


def render(
    request: Request,
    template: str,
    context: Mapping[str, Any] | None = None,
    *,
    status_code: int = 200,
    nav: str | None = None,
) -> HTMLResponse:
    """Render ``template`` with the layout context plus ``context``.

    Keys in ``context`` override layout keys of the same name.
    """
    full = layout_context(request, nav)
    if context:
        full.update(context)
    templates = request.app.state.templates
    return templates.TemplateResponse(request, template, full, status_code=status_code)


def redirect(url: str) -> RedirectResponse:
    """Return a ``303 See Other`` redirect to ``url`` (a local path)."""
    return RedirectResponse(url, status_code=303)
