"""The FairFlow Web_App: ``create_app(settings)`` and the module-level ``app``.

Run it with ``fairflow-web`` or ``uvicorn fairflow.web.app:app``.

Conventions for route modules
=============================

Layout of the package
    ``fairflow.web.routes`` holds one module per page group (``auth``,
    ``overview``, ``farmers``, ``cycles``, ``scenarios``, ``history``,
    ``settings``). Each module defines ``router = APIRouter()``
    and is listed in ``fairflow.web.routes.ROUTERS``; ``create_app`` includes
    every router in that list. Templates live in ``web/templates/`` (one per
    page, extending ``base.html``; reusable macros in ``templates/partials/``)
    and the stylesheet and icon in ``web/static/``.

Helpers (``fairflow.web.deps``)
    * ``get_store(request)`` returns the shared ``Store``.
    * ``render(request, "page.html", {...}, status_code=200, nav="farmers")``
      renders a page in the shared layout. ``nav`` is the key of the
      navigation entry to mark with ``aria-current="page"`` (``overview``,
      ``farmers``, ``cycles``, ``scenarios``, ``history``, ``settings``).
      The layout context adds ``user``, ``csrf_token``, ``flashes``,
      ``login_url``, ``current_path``, and ``request``.
    * ``flash(request, "Saved.", kind="success" | "error" | "info")`` shows a
      message on the next rendered page.
    * ``redirect(url)`` returns ``303 See Other``.

POST routes
    Every POST handler is ``async``, reads ``form = await request.form()``, and calls
    ``auth.check_csrf(request, form)`` before any other work, including the
    member check (Req 16.9). Member actions then call
    ``auth.require_member(request)``, which raises ``LoginRequired``; the
    handler installed by ``install_auth_handlers`` turns it into a 303 to
    ``/login?next=<path>`` (Req 16.3). A successful POST answers with
    ``redirect(...)``. A POST with invalid values re-renders its form with
    status 422, the submitted values, and field messages (Req 11.11). Forms
    include ``{% include "partials/csrf.html" %}``. Scenario forms use GET.
    Blocking work (SQLite, scrypt, ``plan_cycle``) inside an ``async``
    handler goes through ``starlette.concurrency.run_in_threadpool``; GET
    handlers that only read are plain ``def`` functions, which FastAPI runs
    in its thread pool.

Templates
    Jinja2 autoescaping is on for every template. Use the macros in
    ``partials/form_field.html`` (``field``, ``select_field``) so labels,
    errors, ``aria-invalid``, and ``aria-describedby`` are consistent. Wrap
    every table in ``<div class="table-wrap">`` so it scrolls inside its own
    box at narrow widths (Req 11.13). Charts from ``web.charts`` are inserted
    as ``{{ chart }}`` (they are ``Markup``) inside ``<figure class="chart-box">``.
    Number filters: ``m3`` (volume), ``pct`` (fraction as percent), ``num``.
    Layout classes in ``app.css``: ``card``, ``card-grid`` (responsive,
    one column below 720 px), ``grid-2``, ``page-header``, ``actions``,
    ``form-stack``, ``form-grid``, ``details`` (``<dl>``), ``button``
    (+ ``button-secondary``, ``button-danger``, ``button-small``), ``num``
    for numeric table cells. Do not use the bare class ``grid`` for layout:
    the SVG charts use it for grid lines.
    Pages must not reference external resources or need JavaScript
    (Req 11.14, 11.15).

Errors
    ``HTTPException(404)`` renders ``404.html`` with status 404 (Req 11.12),
    ``HTTPException(403)`` renders ``403.html``, and any unhandled exception
    is logged with its traceback and renders ``500.html`` with no details.

Store lifetime
    ``create_app`` does not touch the database. The Data_Store is opened in
    the lifespan startup, so ``SchemaVersionError`` stops the server from
    starting (Req 15.8). Tests must therefore use
    ``with TestClient(app) as client:``. ``deps.ensure_store`` opens the store
    lazily if a request arrives without the lifespan having run.

Module-level ``app``
    ``app`` is created on first attribute access (module ``__getattr__``)
    from ``load_settings()``. Importing this module therefore neither reads
    the environment nor creates ``fairflow.db``; ``uvicorn
    fairflow.web.app:app`` and ``from fairflow.web.app import app`` both
    trigger creation.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import jinja2
from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from fairflow.web.auth import install_auth_handlers, session_middleware_kwargs
from fairflow.web.deps import NAV_ITEMS, render
from fairflow.web.settings import AppSettings, load_settings
from fairflow.web.store import Store

__all__ = ["STATIC_DIR", "TEMPLATES_DIR", "create_app"]

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"


# --------------------------------------------------------------------------- template filters


def _num(value: Any, digits: int = 2) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return str(number)
    return f"{number:,.{digits}f}"


def _m3(value: Any) -> str:
    """Volume in cubic metres: one decimal below 100 m³, whole numbers above."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return str(number)
    if abs(number) < 100:
        return f"{number:,.1f} m³"
    return f"{number:,.0f} m³"


def _pct(value: Any, digits: int = 0) -> str:
    """A fraction (0.25) as a percentage ("25%")."""
    try:
        number = float(value) * 100
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return str(number)
    return f"{number:.{digits}f}%"


def _make_templates() -> Jinja2Templates:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["num"] = _num
    env.filters["m3"] = _m3
    env.filters["pct"] = _pct
    return Jinja2Templates(env=env)


# --------------------------------------------------------------------------- error handlers


async def _http_error(request: Request, exc: Exception) -> Response:
    status = getattr(exc, "status_code", 500)
    if status == 404:
        return render(request, "404.html", status_code=404)
    if status == 403:
        return render(request, "403.html", status_code=403)
    return await http_exception_handler(request, exc)  # type: ignore[arg-type]


async def _server_error(request: Request, exc: Exception) -> Response:
    # Runs in Starlette's outermost ServerErrorMiddleware, outside
    # SessionMiddleware, so the page is rendered without the session.
    logger.error("Unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
    context = {
        "user": None,
        "csrf_token": "",
        "nav": None,
        "nav_items": NAV_ITEMS,
        "flashes": [],
        "login_url": "/login",
        "current_path": request.url.path,
    }
    templates: Jinja2Templates = request.app.state.templates
    return templates.TemplateResponse(request, "500.html", context, status_code=500)


# --------------------------------------------------------------------------- factory


def create_app(settings: AppSettings) -> FastAPI:
    """Build the Web_App for ``settings``. The Data_Store opens at startup."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Raises SchemaVersionError for an unsupported Data_Store, which
        # aborts startup (Req 15.8).
        app.state.store = Store(settings.db_path)
        yield

    app = FastAPI(
        title="FairFlow",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.store = None
    app.state.templates = _make_templates()

    app.add_middleware(SessionMiddleware, **session_middleware_kwargs(settings))
    install_auth_handlers(app)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(Exception, _server_error)

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    from fairflow.web.routes import ROUTERS

    for router in ROUTERS:
        app.include_router(router)
    return app


# --------------------------------------------------------------------------- module-level app

_app_lock = threading.Lock()


def __getattr__(name: str) -> Any:
    if name == "app":
        with _app_lock:
            existing = globals().get("app")
            if existing is None:
                existing = create_app(load_settings())
                globals()["app"] = existing
        return existing
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
