import pytest


@pytest.fixture
def client(tmp_path, monkeypatch):
    import app as application

    monkeypatch.setattr(application, "DB_PATH", tmp_path / "test.db")
    application.init_db()
    application.app.config["TESTING"] = True
    with application.app.test_client() as test_client:
        yield test_client


def test_search_matches_words_when_they_are_not_contiguous(client):
    response = client.get("/?q=Old%20Square")

    assert response.status_code == 200
    assert b"Old Town Square" in response.data
