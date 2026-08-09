import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend import db, generate_dataset  # noqa: E402

# system temp may be on a full drive; keep test DBs inside the repo.
# The session-scoped readonly fixture holds its file open for the whole run,
# which on Windows blocks deletion — so it gets its own file, separate from
# the one fresh_conn regenerates per test.
TEST_DB = os.path.join(ROOT, ".scratch", "test_mrp.db")
TEST_DB_RO = os.path.join(ROOT, ".scratch", "test_mrp_ro.db")


def _generate(path: str) -> None:
    if os.path.exists(path):
        os.remove(path)
    generate_dataset.main(path)


@pytest.fixture(scope="session")
def readonly_conn():
    """One shared dataset for read-only assertions."""
    _generate(TEST_DB_RO)
    conn = db.get_conn(TEST_DB_RO)
    yield conn
    conn.close()


@pytest.fixture()
def fresh_conn():
    """A regenerated dataset for tests that mutate state."""
    _generate(TEST_DB)
    conn = db.get_conn(TEST_DB)
    yield conn
    conn.close()
