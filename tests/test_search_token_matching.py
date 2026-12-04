import pytest


@pytest.fixture
def client(tmp_path, monkeypatch):
    import app as application

    db = tmp_path / "test.db"
    monkeypatch.setattr(application, "DB_PATH", db)
    application.init_db()

    application.app.config["TESTING"] = True
    with application.app.test_client() as client:
        yield client


def test_search_matches_non_contiguous_query_words(client):
    contiguous_response = client.get("/?q=Old+Town")
    assert contiguous_response.status_code == 200
    assert b"Old Town Square" in contiguous_response.data

    non_contiguous_response = client.get("/?q=Old+Square")
    assert non_contiguous_response.status_code == 200
    assert b"Old Town Square" in non_contiguous_response.data
