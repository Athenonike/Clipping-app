import os

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://postgres@localhost:5432/clipping_test")


@pytest.fixture
def db_url() -> str:
    url = os.environ.get("DATABASE_URL", "")
    if not os.environ.get("MEDIA_DB_TESTS"):
        pytest.skip("set MEDIA_DB_TESTS=1 with DATABASE_URL pointing at a migrated test database")
    return url
