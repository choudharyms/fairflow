"""Sign-in and sign-out routes (Req 16.4, 16.5, 16.7, 16.9).

* ``GET /login?next=<path>`` shows the sign-in form. A signed-in user is
  redirected to ``next``.
* ``POST /login`` checks the anti-forgery token first. A matching username and
  password start a fresh session and redirect (303) to ``safe_next(next)``.
  Any failure re-renders the form with status 401 and one generic message. An
  unknown username is still checked against ``DUMMY_HASH`` so both failures
  take similar time. The username is kept in the form; the password never is.
* ``POST /logout`` checks the anti-forgery token, clears the session, and
  redirects to ``/``.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from fairflow.web.auth import (
    DUMMY_HASH,
    check_csrf,
    current_user,
    safe_next,
    sign_in,
    sign_out,
    verify_password,
)
from fairflow.web.deps import flash, get_store, redirect, render

router = APIRouter()

LOGIN_FAILED = "Incorrect username or password."
MAX_FIELD_LENGTH = 256


def _field(form, name: str) -> str:
    value = form.get(name)
    return value if isinstance(value, str) else ""


@router.get("/login")
async def login_page(request: Request, next: str | None = None) -> Response:  # noqa: A002
    target = safe_next(next)
    if current_user(request) is not None:
        return redirect(target)
    return render(request, "login.html", {"next": target, "username": "", "error": None})


@router.post("/login")
async def login_submit(request: Request) -> Response:
    form = await request.form()
    check_csrf(request, form)
    username = _field(form, "username").strip()[:MAX_FIELD_LENGTH]
    password = _field(form, "password")[:MAX_FIELD_LENGTH]
    target = safe_next(_field(form, "next"))

    store = get_store(request)

    def check() -> bool:
        stored = store.get_password_hash(username) if username else None
        # Always run one scrypt verification so unknown and known usernames
        # take similar time (Req 16.5).
        ok = verify_password(password, stored if stored is not None else DUMMY_HASH)
        return stored is not None and ok

    if not await run_in_threadpool(check):
        return render(
            request,
            "login.html",
            {"next": target, "username": username, "error": LOGIN_FAILED},
            status_code=401,
        )

    sign_in(request, username)
    flash(request, f"Signed in as {username}.")
    return redirect(target)


@router.post("/logout")
async def logout(request: Request) -> Response:
    form = await request.form()
    check_csrf(request, form)
    sign_out(request)
    flash(request, "Signed out.", kind="info")
    return redirect("/")
