"""Authentication helpers for the FairFlow Web_App.

Passwords are stored as salted ``hashlib.scrypt`` hashes. Sessions live in a
signed cookie managed by Starlette's ``SessionMiddleware``; this module only
reads and writes the session dictionary. Every POST form carries a
per-session anti-forgery token checked by :func:`check_csrf`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import secrets
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse

__all__ = [
    "DEFAULT_SESSION_HOURS",
    "DUMMY_HASH",
    "LoginRequired",
    "check_csrf",
    "csrf_token",
    "current_user",
    "hash_password",
    "install_auth_handlers",
    "login_redirect",
    "require_member",
    "safe_next",
    "session_middleware_kwargs",
    "sign_in",
    "sign_out",
    "verify_password",
]

DEFAULT_SESSION_HOURS = 8

SESSION_USER = "user"
SESSION_SIGNED_IN_AT = "signed_in_at"
SESSION_CSRF = "csrf"
CSRF_FIELD = "csrf_token"
SESSION_COOKIE = "fairflow_session"

_SCHEME = "scrypt"
_N = 2**14
_R = 8
_P = 1
_DKLEN = 32
_SALT_BYTES = 16
_MAXMEM = 64 * 1024 * 1024
# Upper bounds on parameters accepted from a stored hash, so a tampered
# hash cannot make verification consume unbounded memory or time.
_MAX_N = 2**20
_MAX_R = 32
_MAX_P = 16


def _b64encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64decode(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=dklen, maxmem=_MAXMEM
    )


def hash_password(password: str) -> str:
    """Return ``scrypt$N$r$p$<salt b64>$<hash b64>`` with a fresh random salt."""
    salt = os.urandom(_SALT_BYTES)
    digest = _scrypt(password, salt, _N, _R, _P, _DKLEN)
    return f"{_SCHEME}${_N}${_R}${_P}${_b64encode(salt)}${_b64encode(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    """Return True when ``password`` matches ``encoded``. Never raises."""
    try:
        scheme, n_s, r_s, p_s, salt_s, hash_s = encoded.split("$")
        if scheme != _SCHEME:
            return False
        n, r, p = int(n_s), int(r_s), int(p_s)
        if not (1 < n <= _MAX_N and n & (n - 1) == 0 and 0 < r <= _MAX_R and 0 < p <= _MAX_P):
            return False
        salt = _b64decode(salt_s)
        expected = _b64decode(hash_s)
        if not salt or not expected:
            return False
        actual = _scrypt(password, salt, n, r, p, len(expected))
    except (AttributeError, TypeError, ValueError, binascii.Error, MemoryError):
        return False
    return hmac.compare_digest(actual, expected)


# Hash of a random password, used to equalise the time of failed sign-ins
# for unknown usernames (Req 16.5).
DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


# --- sessions -------------------------------------------------------------


def _session_hours(request: Request) -> float:
    settings = getattr(request.app.state, "settings", None)
    hours = getattr(settings, "session_hours", None)
    return DEFAULT_SESSION_HOURS if hours is None else hours


def current_user(request: Request) -> str | None:
    """Return the signed-in username, or None when absent or expired.

    An expired session is cleared.
    """
    session = request.session
    user = session.get(SESSION_USER)
    signed_in_at = session.get(SESSION_SIGNED_IN_AT)
    if not isinstance(user, str) or not isinstance(signed_in_at, (int, float)):
        return None
    age = time.time() - float(signed_in_at)
    # Written so that a NaN age (from a NaN timestamp) fails the check.
    if not 0 <= age <= _session_hours(request) * 3600:
        session.clear()
        return None
    return user


def sign_in(request: Request, username: str) -> None:
    """Start a fresh session for ``username`` with a new anti-forgery token."""
    session = request.session
    session.clear()
    session[SESSION_USER] = username
    session[SESSION_SIGNED_IN_AT] = time.time()
    session[SESSION_CSRF] = secrets.token_urlsafe(32)


def sign_out(request: Request) -> None:
    """End the session."""
    request.session.clear()


# --- access control -------------------------------------------------------


class LoginRequired(Exception):
    """Raised when a Visitor requests a Committee_Member action."""

    def __init__(self, next: str = "/") -> None:  # noqa: A002 - matches the query name
        super().__init__(next)
        self.next = next


def require_member(request: Request) -> str:
    """Return the signed-in username or raise :class:`LoginRequired`."""
    user = current_user(request)
    if user is None:
        target = request.url.path
        if request.url.query:
            target += "?" + request.url.query
        raise LoginRequired(next=target)
    return user


def login_redirect(next: str | None = None) -> RedirectResponse:  # noqa: A002
    """Return a 303 redirect to the sign-in page, keeping a safe ``next``."""
    target = safe_next(next)
    return RedirectResponse(f"/login?next={quote(target, safe='')}", status_code=303)


async def _login_required_handler(request: Request, exc: Exception) -> RedirectResponse:
    return login_redirect(getattr(exc, "next", "/"))


def install_auth_handlers(app: FastAPI) -> None:
    """Register the handler that turns :class:`LoginRequired` into a redirect."""
    app.add_exception_handler(LoginRequired, _login_required_handler)


# --- anti-forgery tokens --------------------------------------------------


def csrf_token(request: Request) -> str:
    """Return the session's anti-forgery token, creating it once."""
    token = request.session.get(SESSION_CSRF)
    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        request.session[SESSION_CSRF] = token
    return token


def check_csrf(request: Request, form: Mapping[str, Any]) -> None:
    """Raise HTTP 403 unless ``form`` carries the session's anti-forgery token."""
    expected = request.session.get(SESSION_CSRF)
    submitted = form.get(CSRF_FIELD)
    if (
        not isinstance(expected, str)
        or not expected
        or not isinstance(submitted, str)
        or not hmac.compare_digest(submitted.encode("utf-8"), expected.encode("utf-8"))
    ):
        raise HTTPException(status_code=403, detail="Invalid or missing anti-forgery token.")


# --- redirects ------------------------------------------------------------


def safe_next(target: str | None) -> str:
    """Return ``target`` when it is a local path, otherwise ``"/"``."""
    if not target or not isinstance(target, str):
        return "/"
    # Requiring a leading "/" rules out "https://..." and "javascript:..."
    # targets. "//host" is protocol-relative, browsers treat "\" like "/",
    # and control characters can be stripped by browsers to form "//".
    if not target.startswith("/") or target.startswith("//"):
        return "/"
    if "\\" in target or any(ord(ch) < 32 or ord(ch) == 127 for ch in target):
        return "/"
    return target


def session_middleware_kwargs(settings: Any) -> dict[str, Any]:
    """Keyword arguments for Starlette's ``SessionMiddleware``."""
    return {
        "secret_key": settings.secret_key,
        "max_age": int(settings.session_hours * 3600),
        "same_site": "lax",
        "https_only": bool(settings.https_only),
        "session_cookie": SESSION_COOKIE,
    }
