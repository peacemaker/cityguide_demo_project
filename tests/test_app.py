import re
import sqlite3
from pathlib import Path

import pytest


@pytest.fixture
def client(tmp_path, monkeypatch):
    import app as application

    db = tmp_path / "test.db"
    monkeypatch.setattr(application, "DB_PATH", db)
    application.init_db()

    application.app.config["TESTING"] = True
    with application.app.test_client() as test_client:
        yield test_client


def db_row(application, place_id):
    conn = sqlite3.connect(application.DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT rating, rating_total, rating_count FROM places WHERE id = ?", (place_id,)
    ).fetchone()
    conn.close()
    return row


def place_link_position(response, place_id):
    return response.data.index(f'/place/{place_id}'.encode())


def test_homepage(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Old Town Square" in response.data


def test_place_details(client):
    response = client.get("/place/1")
    assert response.status_code == 200
    assert b"Old Town Square" in response.data


def test_detail_exposes_whole_star_rating_controls(client):
    response = client.get("/place/1")

    assert response.status_code == 200
    assert b'<form class="rating-form" method="post" action="/place/1/rate">' in response.data
    assert re.findall(rb'<option value="([1-5])">', response.data) == [b"1", b"2", b"3", b"4", b"5"]


def test_repeated_valid_ratings_are_independent_and_update_average_and_count(client):
    import app as application

    first = client.post("/place/1/rate", data={"rating": "5"})
    second = client.post("/place/1/rate", data={"rating": "1"})

    assert first.status_code == 302
    assert second.status_code == 302
    stored = db_row(application, 1)
    assert stored["rating_count"] == 3
    assert stored["rating_total"] == pytest.approx(10.8)

    detail = client.get("/place/1")
    assert b"\xe2\x98\x85 3.6" in detail.data
    assert b"(3 ratings)" in detail.data


def test_legacy_decimal_rating_is_migrated_as_single_initial_rating(tmp_path, monkeypatch):
    import app as application

    db = tmp_path / "legacy.db"
    monkeypatch.setattr(application, "DB_PATH", db)
    conn = sqlite3.connect(db)
    conn.execute(
        """CREATE TABLE places (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            category TEXT NOT NULL, description TEXT NOT NULL, city TEXT NOT NULL,
            rating REAL NOT NULL, active INTEGER NOT NULL DEFAULT 1
        )"""
    )
    conn.execute(
        "INSERT INTO places VALUES (41, 'Decimal Legacy', 'Test', 'Legacy place', 'Kyiv', 3.7, 1)"
    )
    conn.commit()
    conn.close()

    application.init_db()
    before = db_row(application, 41)
    assert before["rating"] == pytest.approx(3.7)
    assert before["rating_total"] == pytest.approx(3.7)
    assert before["rating_count"] == 1

    application.app.config["TESTING"] = True
    with application.app.test_client() as test_client:
        response = test_client.post("/place/41/rate", data={"rating": "5"})
    assert response.status_code == 302
    after = db_row(application, 41)
    assert after["rating_total"] == pytest.approx(8.7)
    assert after["rating_count"] == 2


def test_current_rating_and_count_are_consistent_on_browse_search_and_detail(client):
    client.post("/place/1/rate", data={"rating": "1"})
    expected = b"\xe2\x98\x85 2.9 <span class=\"rating-count\">(2 ratings)</span>"

    browse = client.get("/")
    search = client.get("/?q=Old%20Town")
    detail = client.get("/place/1")
    for response in (browse, search, detail):
        assert response.status_code == 200
        assert expected in response.data


def test_browse_and_search_order_by_current_average_after_ratings(client):
    import app as application

    conn = sqlite3.connect(application.DB_PATH)
    conn.execute("UPDATE places SET name = 'Ordered One' WHERE id = 1")
    conn.execute("UPDATE places SET name = 'Ordered Two' WHERE id = 2")
    conn.commit()
    conn.close()
    # Place 1 starts above place 2 (4.8 vs 4.5), but this accepted rating drops it below.
    assert client.post("/place/1/rate", data={"rating": "1"}).status_code == 302

    browse = client.get("/")
    search = client.get("/?q=Ordered")
    assert place_link_position(browse, 2) < place_link_position(browse, 1)
    assert place_link_position(search, 2) < place_link_position(search, 1)


def test_inactive_places_are_unavailable_and_cannot_be_rated(client):
    import app as application

    before = db_row(application, 5)
    browse = client.get("/")
    search = client.get("/?q=Hidden%20Gallery")
    detail = client.get("/place/5")
    submission = client.post("/place/5/rate", data={"rating": "5"})

    assert b'/place/5' not in browse.data
    # The search field echoes the query, so absence is checked in the results via its detail link.
    assert b'/place/5' not in search.data
    assert detail.status_code == 404
    assert submission.status_code == 404
    after = db_row(application, 5)
    assert (after["rating_total"], after["rating_count"]) == (
        before["rating_total"], before["rating_count"]
    )


def test_homepage_statistics_include_only_active_places_independent_of_search(client):
    # This changes one active place to 2.9 with two ratings.  The active-place
    # mean is (2.9 + 4.5 + 4.7 + 4.2) / 4 = 4.075, displayed as 4.1.
    assert client.post("/place/1/rate", data={"rating": "1"}).status_code == 302

    homepage = client.get("/")
    filtered = client.get("/?q=Old%20Town")
    expected_stats = b'<strong>4</strong><span>places</span>'
    expected_average = b'<strong>4.1</strong><span>average rating</span>'
    for response in (homepage, filtered):
        assert response.status_code == 200
        assert expected_stats in response.data
        assert expected_average in response.data
