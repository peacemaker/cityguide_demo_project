import pytest


@pytest.fixture
def client(tmp_path, monkeypatch):
    import app as application

    monkeypatch.setattr(application, "DB_PATH", tmp_path / "test.db")
    application.init_db()
    application.app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=False)
    with application.app.test_client() as client:
        yield client


def test_missing_place_returns_404(client):
    response = client.get("/place/99999")

    assert response.status_code == 404
