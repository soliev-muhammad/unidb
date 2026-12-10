"""Tests use a throwaway database file and never touch data/unidb.sqlite or the internet."""
import os
import tempfile
from pathlib import Path

_tmp = Path(tempfile.mkdtemp(prefix="unidb-test-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.sqlite').as_posix()}"
os.environ["ADMIN_PASSWORD"] = "test-password"
os.environ["SECRET_KEY"] = "test-secret"
os.environ["API_TOKEN"] = ""

import pytest  # noqa: E402

from unidb.db import engine, get_session, init_db  # noqa: E402
from unidb.models import Base  # noqa: E402


@pytest.fixture()
def session():
    Base.metadata.drop_all(engine)
    init_db()
    with get_session() as s:
        yield s
