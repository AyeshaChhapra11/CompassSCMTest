import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend import db, generate_dataset  # noqa: E402

# system temp may be on a full drive; keep test DBs inside the repo
TEST_DB = os.path.join(ROOT, ".scratch", "test_mrp.db")


def _generate() -> None:
    if os.path.exists(TEST_DB):
        os.remove(TEST_DB)
    generate_dataset.main(TEST_DB)


@pytest.fixture(scope="session")
def readonly_conn():
    """One shared dataset for read-only assertions."""
    _generate()
    conn = db.get_conn(TEST_DB)
    yield conn
    conn.close()


@pytest.fixture()
def fresh_conn():
    """A regenerated dataset for tests that mutate state."""
    _generate()
    conn = db.get_conn(TEST_DB)
    yield conn
    conn.close()
