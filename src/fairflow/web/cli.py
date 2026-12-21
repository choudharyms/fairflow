"""Command line entry points of the FairFlow Web_App.

``fairflow-admin init-db [--db PATH]``
    Create the Data_Store (or open an existing one and check its schema).

``fairflow-admin create-user USERNAME [--db PATH]``
    Prompt twice for a password with ``getpass`` and store a Committee_Member
    account (Req 16.11). A mismatched or short password, an invalid username,
    or an existing username prints an error and exits with status 1 without
    storing anything (Req 16.12).

``fairflow-web [--host 127.0.0.1] [--port 8000] [--reload]``
    Run the Web_App with Uvicorn.

``--db`` defaults to ``FAIRFLOW_DB_PATH`` or ``fairflow.db``. The password is
never printed or logged.
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

import uvicorn

from fairflow.errors import FairFlowError, ValidationError
from fairflow.web.auth import hash_password
from fairflow.web.settings import DEFAULT_DB_PATH, ENV_DB_PATH
from fairflow.web.store import SchemaVersionError, Store

__all__ = ["MIN_PASSWORD_LENGTH", "admin_main", "web_main"]

MIN_PASSWORD_LENGTH = 8
_USERNAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
APP_IMPORT = "fairflow.web.app:app"


def _default_db_path() -> Path:
    # Same rule as ``load_settings().db_path``, but reads only the database
    # path, so a missing FAIRFLOW_SECRET_KEY does not log a session warning
    # for commands that never start a session.
    return Path(os.environ.get(ENV_DB_PATH) or DEFAULT_DB_PATH)


def _error(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 1


def _open_store(db: Path) -> Store:
    return Store(db)


def _init_db(args: argparse.Namespace) -> int:
    try:
        store = _open_store(args.db)
    except SchemaVersionError as exc:
        return _error(str(exc))
    print(f"Data_Store ready at {store.db_path}")
    return 0


def _create_user(args: argparse.Namespace) -> int:
    username: str = args.username
    if not _USERNAME_RE.fullmatch(username):
        return _error(
            "username must be 1 to 64 characters of letters, digits, '_', '.', or '-'"
        )
    try:
        store = _open_store(args.db)
    except SchemaVersionError as exc:
        return _error(str(exc))
    if store.get_password_hash(username) is not None:
        return _error(f"user {username!r} already exists")

    try:
        password = getpass.getpass("Password: ")
        repeated = getpass.getpass("Repeat password: ")
    except (EOFError, KeyboardInterrupt):
        return _error("password entry cancelled")
    if password != repeated:
        return _error("passwords do not match")
    if len(password) < MIN_PASSWORD_LENGTH:
        return _error(f"password must be at least {MIN_PASSWORD_LENGTH} characters")

    try:
        store.add_user(username, hash_password(password))
    except ValidationError as exc:
        return _error(exc.message)
    except FairFlowError as exc:
        return _error(str(exc))
    print(f"Created user {username!r} in {store.db_path}")
    return 0


def _admin_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fairflow-admin", description="Manage the FairFlow Data_Store."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    db_help = f"path of the Data_Store (default: ${ENV_DB_PATH} or {DEFAULT_DB_PATH})"

    init = sub.add_parser("init-db", help="create or check the Data_Store")
    init.add_argument("--db", type=Path, default=None, help=db_help)
    init.set_defaults(handler=_init_db)

    create = sub.add_parser("create-user", help="add a Committee_Member account")
    create.add_argument("username")
    create.add_argument("--db", type=Path, default=None, help=db_help)
    create.set_defaults(handler=_create_user)
    return parser


def admin_main(argv: Sequence[str] | None = None) -> int:
    """Entry point of ``fairflow-admin``. Returns the process exit status."""
    args = _admin_parser().parse_args(argv)
    if args.db is None:
        args.db = _default_db_path()
    return args.handler(args)


def web_main(argv: Sequence[str] | None = None) -> int:
    """Entry point of ``fairflow-web``: run the Web_App with Uvicorn."""
    parser = argparse.ArgumentParser(prog="fairflow-web", description="Run the FairFlow Web_App.")
    parser.add_argument("--host", default="127.0.0.1", help="interface to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="port to listen on (default: 8000)")
    parser.add_argument("--reload", action="store_true", help="restart on code changes (development)")
    args = parser.parse_args(argv)
    uvicorn.run(APP_IMPORT, host=args.host, port=args.port, reload=args.reload)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(admin_main())
