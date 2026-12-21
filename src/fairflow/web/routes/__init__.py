"""Route modules of the Web_App, one per page group.

Each module defines ``router = APIRouter()``. Add a new module's router to
``ROUTERS`` so that ``create_app`` includes it.
"""

from __future__ import annotations

from fastapi import APIRouter

from fairflow.web.routes import auth, overview
from fairflow.web.routes import cycles
from fairflow.web.routes import farmers
from fairflow.web.routes import history, settings
from fairflow.web.routes import scenarios

ROUTERS: tuple[APIRouter, ...] = (
    auth.router,
    overview.router,
    cycles.router,
    farmers.router,
    scenarios.router,
    history.router,
    settings.router,
)
