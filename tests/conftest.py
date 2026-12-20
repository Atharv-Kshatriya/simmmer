import pytest

from simmmer import db


@pytest.fixture
def engine(tmp_path):
    e = db.make_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    db.init_db(e)
    return e
