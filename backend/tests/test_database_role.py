"""The app's queries run as a restricted role; only the ingest script uses the admin login (log D99)."""

import re

import pytest

from app import db, main
from app.config import Settings
from app.db import SCHEMA_PATH

APP_URL = "postgresql://support_app@db/postgres"
ADMIN_URL = "postgresql://postgres@db/postgres"


class FakePool:
    async def open(self) -> None: ...

    async def close(self) -> None: ...


def settings(**urls: str) -> Settings:
    return Settings(_env_file=None, gemini_api_key="test", nvidia_api_key="", **urls)


@pytest.mark.parametrize(("admin_url", "expected"), [(ADMIN_URL, ADMIN_URL), ("", APP_URL)])
def test_schema_login_is_the_admin_url_or_the_only_url(admin_url, expected):
    assert settings(database_url=APP_URL, database_admin_url=admin_url).schema_database_url == expected


async def test_startup_connects_only_as_the_app_role(monkeypatch):
    """The server never holds or uses the admin login; scripts/ingest.py applies the schema."""
    used = []

    def make_pool(url: str) -> FakePool:
        used.append(url)
        return FakePool()

    async def connect(url: str, **_: object) -> None:
        used.append(url)
        raise AssertionError("startup opened a connection outside the pool")

    monkeypatch.setattr(main, "make_pool", make_pool)
    monkeypatch.setattr(db.AsyncConnection, "connect", connect)
    app = main.create_app(settings=settings(database_url=APP_URL, database_admin_url=ADMIN_URL))

    async with app.router.lifespan_context(app):
        pass

    assert used == [APP_URL]


def test_app_role_is_never_granted_delete_or_ownership():
    grants = re.findall(r"^grant (.+?) on .+? to support_app;", SCHEMA_PATH.read_text(), re.MULTILINE | re.DOTALL)
    granted = {privilege.strip() for grant in grants for privilege in grant.split(",")}
    assert granted == {"usage", "select", "insert", "update"}
