"""Web_App settings read from environment variables.

* ``FAIRFLOW_DB_PATH``: path of the SQLite Data_Store, default ``fairflow.db``
  in the working directory (Req 15.1).
* ``FAIRFLOW_SECRET_KEY``: key that signs session cookies (Req 16.10). When it
  is missing or empty a random key is generated and a warning is logged, so
  sessions will not survive a restart. The key itself is never logged.
* ``FAIRFLOW_HTTPS_ONLY``: ``"1"`` or ``"true"`` (any case) marks session
  cookies Secure.
"""

from __future__ import annotations

import logging
import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = "fairflow.db"
DEFAULT_SESSION_HOURS = 8

ENV_DB_PATH = "FAIRFLOW_DB_PATH"
ENV_SECRET_KEY = "FAIRFLOW_SECRET_KEY"
ENV_HTTPS_ONLY = "FAIRFLOW_HTTPS_ONLY"

_TRUE_VALUES = frozenset({"1", "true"})


@dataclass(frozen=True)
class AppSettings:
    db_path: Path
    secret_key: str
    https_only: bool = False
    session_hours: int = DEFAULT_SESSION_HOURS


def load_settings(env: Mapping[str, str] | None = None) -> AppSettings:
    """Build ``AppSettings`` from ``env`` (default ``os.environ``)."""
    if env is None:
        env = os.environ

    db_path = Path(env.get(ENV_DB_PATH) or DEFAULT_DB_PATH)

    secret_key = env.get(ENV_SECRET_KEY) or ""
    if not secret_key:
        secret_key = secrets.token_urlsafe(32)
        logger.warning(
            "%s is not set; using a random secret key. Sessions will not survive a restart.",
            ENV_SECRET_KEY,
        )

    https_only = (env.get(ENV_HTTPS_ONLY) or "").strip().lower() in _TRUE_VALUES

    return AppSettings(db_path=db_path, secret_key=secret_key, https_only=https_only)
