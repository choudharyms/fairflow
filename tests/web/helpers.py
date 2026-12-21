"""Helpers shared by the Web_App HTTP tests.

Import with ``from web.helpers import csrf_from, sign_in`` (``tests`` is on
the pytest ``pythonpath`` and ``tests/web`` is a namespace package).
"""

from __future__ import annotations

import re

from fastapi.testclient import TestClient
from httpx import Response

MEMBER_USERNAME = "member"
MEMBER_PASSWORD = "correct horse"

_CSRF_RE = re.compile(r'name="csrf_token"\s+value="([^"]+)"')


def csrf_from(html: str) -> str:
    """Return the anti-forgery token from the first form in ``html``."""
    match = _CSRF_RE.search(html)
    if match is None:
        raise AssertionError("no csrf_token field in the page")
    return match.group(1)


def sign_in(
    client: TestClient,
    username: str = MEMBER_USERNAME,
    password: str = MEMBER_PASSWORD,
    next: str = "/",  # noqa: A002 - matches the form field
) -> Response:
    """Submit the sign-in form with a valid token; return the raw response (no redirects)."""
    token = csrf_from(client.get("/login").text)
    return client.post(
        "/login",
        data={"csrf_token": token, "username": username, "password": password, "next": next},
        follow_redirects=False,
    )
