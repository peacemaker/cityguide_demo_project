import pytest


@pytest.fixture
def client(tmp_path, monkeypatch):
    import app as application

    monkeypatch.setattr(application, "DB_PATH", tmp_path / "test.db")
    application.init_db()
    application.app.config["TESTING"] = True
    with application.app.test_client() as test_client:
        yield test_client


def test_multiword_search_matches_name_terms_in_any_order(client):
    response = client.get("/?q=Square+Town")

    assert response.status_code == 200
    assert b"Old Town Square" in response.data
