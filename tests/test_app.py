import html
import math
import re
import sqlite3

import pytest


SEEDED_ACTIVE_PLACES = {
    1: ("Old Town Square", 4.8),
    2: ("Riverside Park", 4.5),
    3: ("Science Museum", 4.7),
    4: ("Central Market", 4.2),
}
INACTIVE_PLACE_ID = 5
INACTIVE_PLACE_NAME = "Hidden Gallery"


@pytest.fixture
def app_module(tmp_path, monkeypatch):
    import app as application

    db = tmp_path / "test.db"
    monkeypatch.setattr(application, "DB_PATH", db)
    application.init_db()
    application.app.config["TESTING"] = True
    yield application


@pytest.fixture
def client(app_module):
    with app_module.app.test_client() as test_client:
        yield test_client


@pytest.fixture
def db_path(app_module):
    return app_module.DB_PATH


def _response_text(response):
    text = response.get_data(as_text=True)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _assert_page_shows_rating(text, average, count):
    displayed_average = f"{average:.1f}"
    assert re.search(rf"(?<!\d){re.escape(displayed_average)}(?!\d)", text), text
    label = "rating" if count == 1 else "ratings"
    assert f"{count} {label}" in text


def _assert_homepage_stat_average(response, expected_average):
    text = _response_text(response)
    displayed_average = f"{expected_average:.1f}"
    assert f"{displayed_average} average rating" in text


def _connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def _fetch_place(db_path, place_id):
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM places WHERE id = ?", (place_id,)).fetchone()
    finally:
        conn.close()
    assert row is not None, f"Expected place {place_id} to exist"
    return dict(row)


def _set_rating_state(db_path, place_id, *, average, count, total=None):
    total = average * count if total is None else total
    conn = _connect(db_path)
    try:
        conn.execute(
            "UPDATE places SET rating = ?, rating_count = ?, rating_total = ? WHERE id = ?",
            (average, count, total, place_id),
        )
        conn.commit()
    finally:
        conn.close()


def _rating_option_values(response):
    values = []
    for match in re.finditer(r"<input\b(?P<attrs>[^>]+)>", response.get_data(as_text=True), re.IGNORECASE):
        attrs = match.group("attrs")
        if re.search(r"\bname\s*=\s*['\"]rating['\"]", attrs):
            value_match = re.search(r"\bvalue\s*=\s*['\"]([^'\"]+)['\"]", attrs)
            if value_match:
                values.append(value_match.group(1))
    return values


def test_homepage_cards_show_initial_average_and_count_for_active_places(client):
    response = client.get("/")

    assert response.status_code == 200
    text = _response_text(response)
    assert INACTIVE_PLACE_NAME not in text

    for name, initial_rating in SEEDED_ACTIVE_PLACES.values():
        assert name in text
        _assert_page_shows_rating(text, initial_rating, 1)

    # The starting count is one legacy initial rating per active place, not zero.
    assert text.count("1 rating") >= len(SEEDED_ACTIVE_PLACES)


def test_place_detail_matches_homepage_rating_information(client, db_path):
    _set_rating_state(db_path, 2, average=3.6, count=7, total=25.2)

    browse_response = client.get("/", query_string={"q": "Riverside Park"})
    detail_response = client.get("/place/2")

    assert browse_response.status_code == 200
    assert detail_response.status_code == 200
    browse_text = _response_text(browse_response)
    detail_text = _response_text(detail_response)

    assert "Riverside Park" in browse_text
    assert "Riverside Park" in detail_text
    _assert_page_shows_rating(browse_text, 3.6, 7)
    _assert_page_shows_rating(detail_text, 3.6, 7)


def test_valid_rating_submission_updates_average_count_and_persists(client, db_path):
    detail_response = client.get("/place/1")
    assert detail_response.status_code == 200
    assert sorted(_rating_option_values(detail_response), key=int) == ["1", "2", "3", "4", "5"]

    response = client.post("/place/1/rate", data={"rating": "5"}, follow_redirects=True)

    assert response.status_code == 200
    expected_average = (4.8 + 5) / 2
    place = _fetch_place(db_path, 1)
    assert place["rating_count"] == 2
    assert math.isclose(place["rating_total"], 9.8)
    assert math.isclose(place["rating"], expected_average)
    _assert_page_shows_rating(_response_text(response), expected_average, 2)

    # The updated state is durable across normal navigation and later page loads.
    homepage_response = client.get("/", query_string={"q": "Old Town Square"})
    assert homepage_response.status_code == 200
    _assert_page_shows_rating(_response_text(homepage_response), expected_average, 2)

    reloaded_detail_response = client.get("/place/1")
    assert reloaded_detail_response.status_code == 200
    _assert_page_shows_rating(_response_text(reloaded_detail_response), expected_average, 2)


def test_multiple_ratings_for_same_place_are_counted(client, db_path):
    first_response = client.post("/place/1/rate", data={"rating": "1"}, follow_redirects=True)
    second_response = client.post("/place/1/rate", data={"rating": "2"}, follow_redirects=True)

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    expected_average = (4.8 + 1 + 2) / 3
    place = _fetch_place(db_path, 1)
    assert place["rating_count"] == 3
    assert math.isclose(place["rating_total"], 7.8)
    assert math.isclose(place["rating"], expected_average)

    detail_response = client.get("/place/1")
    assert detail_response.status_code == 200
    _assert_page_shows_rating(_response_text(detail_response), expected_average, 3)


def test_invalid_rating_submissions_are_rejected_without_mutation(client, db_path):
    before = _fetch_place(db_path, 1)
    invalid_payloads = [
        {},
        {"rating": "not-a-number"},
        {"rating": "2.5"},
        {"rating": "0"},
        {"rating": "6"},
        {"rating": ""},
    ]

    for payload in invalid_payloads:
        response = client.post("/place/1/rate", data=payload)
        assert 400 <= response.status_code < 500
        assert response.status_code != 404
        after_attempt = _fetch_place(db_path, 1)
        assert after_attempt["rating_count"] == before["rating_count"]
        assert math.isclose(after_attempt["rating_total"], before["rating_total"])
        assert math.isclose(after_attempt["rating"], before["rating"])

    detail_response = client.get("/place/1")
    assert detail_response.status_code == 200
    _assert_page_shows_rating(_response_text(detail_response), before["rating"], before["rating_count"])


def test_inactive_and_nonexistent_places_cannot_be_rated_or_viewed(client, db_path):
    hidden_before = _fetch_place(db_path, INACTIVE_PLACE_ID)

    homepage_response = client.get("/")
    assert homepage_response.status_code == 200
    assert INACTIVE_PLACE_NAME not in _response_text(homepage_response)

    hidden_detail_response = client.get(f"/place/{INACTIVE_PLACE_ID}")
    assert hidden_detail_response.status_code == 404

    hidden_rating_response = client.post(f"/place/{INACTIVE_PLACE_ID}/rate", data={"rating": "5"})
    missing_rating_response = client.post("/place/9999/rate", data={"rating": "5"})
    missing_detail_response = client.get("/place/9999")

    assert hidden_rating_response.status_code == 404
    assert missing_rating_response.status_code == 404
    assert missing_detail_response.status_code == 404

    hidden_after = _fetch_place(db_path, INACTIVE_PLACE_ID)
    assert hidden_after["rating_count"] == hidden_before["rating_count"]
    assert math.isclose(hidden_after["rating_total"], hidden_before["rating_total"])
    assert math.isclose(hidden_after["rating"], hidden_before["rating"])


def test_init_db_migrates_existing_ratings_to_initial_count(tmp_path, monkeypatch):
    import app as application

    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    try:
        conn.executescript(
            """
            CREATE TABLE places (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL,
                city TEXT NOT NULL,
                rating REAL NOT NULL,
                active INTEGER NOT NULL DEFAULT 1
            );
            INSERT INTO places (id, name, category, description, city, rating, active)
            VALUES
                (50, 'Legacy Decimal Place', 'Historic', 'Keeps a decimal legacy rating.', 'Kyiv', 4.8, 1),
                (51, 'Legacy Hidden Place', 'Art', 'Inactive rows also keep their legacy value.', 'Kyiv', 4.5, 0);
            """
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(application, "DB_PATH", db)
    application.init_db()
    application.init_db()

    conn = _connect(db)
    try:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(places)")}
        legacy_rows = {
            row["id"]: dict(row)
            for row in conn.execute("SELECT * FROM places WHERE id IN (50, 51)")
        }
    finally:
        conn.close()

    assert {"rating_count", "rating_total"}.issubset(columns)
    assert legacy_rows[50]["rating_count"] == 1
    assert math.isclose(legacy_rows[50]["rating_total"], 4.8)
    assert math.isclose(legacy_rows[50]["rating"], 4.8)
    assert legacy_rows[51]["rating_count"] == 1
    assert math.isclose(legacy_rows[51]["rating_total"], 4.5)
    assert math.isclose(legacy_rows[51]["rating"], 4.5)


def test_homepage_overall_average_uses_active_visible_unweighted_current_averages(client, db_path):
    # These states distinguish the approved calculation from both count-weighted
    # averaging and including inactive visitor-invisible places.
    _set_rating_state(db_path, 1, average=5.0, count=1, total=5.0)
    _set_rating_state(db_path, 2, average=1.0, count=10, total=10.0)
    _set_rating_state(db_path, 3, average=3.0, count=1, total=3.0)
    _set_rating_state(db_path, 4, average=3.0, count=1, total=3.0)
    _set_rating_state(db_path, INACTIVE_PLACE_ID, average=5.0, count=1, total=5.0)

    initial_response = client.get("/")
    assert initial_response.status_code == 200
    _assert_homepage_stat_average(initial_response, 3.0)

    submission_response = client.post("/place/1/rate", data={"rating": "1"}, follow_redirects=True)
    assert submission_response.status_code == 200

    homepage_response = client.get("/")
    assert homepage_response.status_code == 200
    _assert_homepage_stat_average(homepage_response, 2.5)

    place_one = _fetch_place(db_path, 1)
    assert place_one["rating_count"] == 2
    assert math.isclose(place_one["rating"], 3.0)
    hidden_place = _fetch_place(db_path, INACTIVE_PLACE_ID)
    assert hidden_place["rating_count"] == 1
    assert math.isclose(hidden_place["rating"], 5.0)


def test_browsing_search_and_detail_navigation_still_work_with_rating_info(client):
    homepage_response = client.get("/")
    assert homepage_response.status_code == 200
    homepage_text = _response_text(homepage_response)
    assert "Old Town Square" in homepage_text
    assert "Science Museum" in homepage_text
    _assert_page_shows_rating(homepage_text, 4.8, 1)

    search_response = client.get("/", query_string={"q": "Science Museum"})
    assert search_response.status_code == 200
    search_text = _response_text(search_response)
    assert "Science Museum" in search_text
    assert "Old Town Square" not in search_text
    _assert_page_shows_rating(search_text, 4.7, 1)

    detail_response = client.get("/place/3")
    assert detail_response.status_code == 200
    detail_text = _response_text(detail_response)
    assert "Science Museum" in detail_text
    _assert_page_shows_rating(detail_text, 4.7, 1)

    return_to_browse_response = client.get("/")
    assert return_to_browse_response.status_code == 200
    return_text = _response_text(return_to_browse_response)
    assert "Science Museum" in return_text
    _assert_page_shows_rating(return_text, 4.7, 1)
