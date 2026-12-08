import pytest

from app import create_app


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "test.sqlite3")


@pytest.fixture
def app(db_path):
    """An app using a temporary database file instead of the real one."""
    return create_app(
        {"TESTING": True, "DATABASE": db_path, "SECRET_KEY": "test-only-key"}
    )


@pytest.fixture
def client(app):
    """Flask's test client, used by every web behavior test (REQ-025)."""
    return app.test_client()
