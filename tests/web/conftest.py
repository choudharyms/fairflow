"""Fixtures for Web_App HTTP tests.

Every app uses a temporary Data_Store, so tests never touch the user's
database (Req 12.9). Test modules that define their own ``app``, ``client``,
or ``store`` fixtures override these within that module.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fairflow.web.app import create_app
from fairflow.web.auth import hash_password
from fairflow.web.settings import AppSettings
from fairflow.web.store import Store
from web.helpers import MEMBER_PASSWORD, MEMBER_USERNAME, csrf_from, sign_in


@pytest.fixture
def app_settings(tmp_path: Path) -> AppSettings:
    return AppSettings(db_path=tmp_path / "test.db", secret_key="test-secret")


@pytest.fixture
def app(app_settings: AppSettings) -> FastAPI:
    return create_app(app_settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    """A Visitor: no session. The lifespan (and so the Store) runs inside ``with``."""
    with TestClient(app) as c:
        yield c


@pytest.fixture
def store(client: TestClient, app: FastAPI) -> Store:
    """The app's Data_Store, opened by the lifespan startup of ``client``."""
    return app.state.store


@pytest.fixture
def member_client(app: FastAPI, store: Store) -> Iterator[TestClient]:
    """A client signed in as the Committee_Member ``member``."""
    store.add_user(MEMBER_USERNAME, hash_password(MEMBER_PASSWORD))
    with TestClient(app) as c:
        response = sign_in(c)
        assert response.status_code == 303, response.text
        yield c


@pytest.fixture(name="csrf_from")
def csrf_from_fixture():
    """The :func:`web.helpers.csrf_from` helper, for tests that prefer a fixture."""
    return csrf_from
