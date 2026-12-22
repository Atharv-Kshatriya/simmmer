import os
import uuid

import pytest
import sqlalchemy as sa

from simmmer import accounts, db


@pytest.fixture(autouse=True)
def quick_passwords(request, monkeypatch):
    """Password hashing is slow on purpose; tests that log in often use a light setting."""
    if "real_hashing" not in request.keywords:
        monkeypatch.setattr(accounts, "N", 2 ** 4)
        monkeypatch.setattr(accounts, "P", 1)


@pytest.fixture
def engine(tmp_path):
    """SQLite by default. Set SIMMMER_TEST_POSTGRES_URL to run the same tests on PostgreSQL; each
    test then gets a new schema of its own, so existing tables are never touched."""
    url = os.environ.get("SIMMMER_TEST_POSTGRES_URL")
    if not url:
        e = db.make_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
        db.init_db(e)
        yield e
        e.dispose()
        return
    schema = f"test_{uuid.uuid4().hex}"
    admin = db.make_engine(url)
    with admin.begin() as conn:
        conn.execute(sa.schema.CreateSchema(schema))
    e = db.make_engine(sa.make_url(db.normalize_url(url)).update_query_dict(
        {"options": f"-csearch_path={schema}"}).render_as_string(hide_password=False))
    try:
        db.init_db(e)
        yield e
    finally:
        e.dispose()
        with admin.begin() as conn:
            conn.execute(sa.schema.DropSchema(schema, cascade=True))
        admin.dispose()
