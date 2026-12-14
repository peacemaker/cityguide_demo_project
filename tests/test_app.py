import re
import sqlite3

import pytest
from werkzeug.datastructures import MultiDict


@pytest.fixture
def client(tmp_path, monkeypatch):
    import app as application

    db = tmp_path / "test.db"
    monkeypatch.setattr(application, "DB_PATH", db)
    application.init_db()

    application.app.config["TESTING"] = True
    with application.app.test_client() as test_client:
        yield test_client


def aggregate(db_path, place_id):
    connection = sqlite3.connect(db_path)
    try:
        return connection.execute(
            "SELECT rating, rating_total, rating_count FROM places WHERE id = ?",
            (place_id,),
        ).fetchone()
    finally:
        connection.close()


def add_place(db_path, name, rating, active=1, rating_count=1):
    connection = sqlite3.connect(db_path)
    try:
        cursor = connection.execute(
            """
            INSERT INTO places
                (name, category, description, city, rating, active, rating_total, rating_count)
            VALUES (?, 'Test', 'Acceptance-test place', 'Kyiv', ?, ?, ?, ?)
            """,
            (name, rating, active, rating * rating_count, rating_count),
        )
        connection.commit()
        return cursor.lastrowid
    finally:
        connection.close()


def card_for(response, name):
    match = re.search(
        r'<article class="card">.*?<h2>' + re.escape(name) + r"</h2>.*?</article>",
        response.get_data(as_text=True),
        re.DOTALL,
    )
    assert match, f"No browse/search card found for {name!r}"
    return match.group(0)


def statistics_for(response):
    match = re.search(
        r'<section class="stats">(.*?)</section>', response.get_data(as_text=True), re.DOTALL
    )
    assert match, "Homepage statistics section was not rendered"
    return match.group(1)


def test_homepage(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Old Town Square" in response.data


def test_place_details(client):
    response = client.get("/place/1")
    assert response.status_code == 200
    assert b"Old Town Square" in response.data


def test_legacy_rating_migration_preserves_decimal_and_initial_count(tmp_path, monkeypatch):
    """AC-01: each persisted legacy value becomes one unaltered contribution."""
    import app as application

    database = tmp_path / "legacy.db"
    connection = sqlite3.connect(database)
    try:
        connection.executescript(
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
            """
        )
        connection.executemany(
            """
            INSERT INTO places (id, name, category, description, city, rating, active)
            VALUES (?, ?, 'Legacy', 'Legacy place', 'Kyiv', ?, 1)
            """,
            [(71, "Decimal legacy place", 4.75), (72, "Low decimal legacy place", 2.125)],
        )
        connection.commit()
    finally:
        connection.close()

    monkeypatch.setattr(application, "DB_PATH", database)
    application.init_db()
    # Initialization is also expected to be safe on a subsequent application start.
    application.init_db()

    assert aggregate(database, 71) == pytest.approx((4.75, 4.75, 1))
    assert aggregate(database, 72) == pytest.approx((2.125, 2.125, 1))


def test_anonymous_repeat_ratings_update_current_aggregate(client):
    """AC-02: repeat anonymous whole-star submissions remain independent."""
    import app as application

    database = application.DB_PATH
    assert aggregate(database, 1) == pytest.approx((4.8, 4.8, 1))

    first = client.post("/place/1/rate", data={"rating": "1"})
    assert first.status_code == 302
    assert aggregate(database, 1) == pytest.approx((2.9, 5.8, 2))

    # The same anonymous client submits again; this must not replace its first rating.
    second = client.post("/place/1/rate", data={"rating": "5"})
    assert second.status_code == 302
    assert aggregate(database, 1) == pytest.approx((3.6, 10.8, 3))


def test_invalid_ratings_do_not_change_aggregate(client):
    """AC-03: non-selectable and malformed input has no aggregate side effect."""
    import app as application

    database = application.DB_PATH
    before = aggregate(database, 1)
    invalid_payloads = [
        {"rating": "0"},
        {"rating": "6"},
        {"rating": "not-a-number"},
        {"rating": "3.5"},
        {},
        MultiDict([("rating", "2"), ("rating", "3")]),
    ]

    for payload in invalid_payloads:
        response = client.post("/place/1/rate", data=payload)
        assert response.status_code == 400
        assert aggregate(database, 1) == pytest.approx(before)


def test_rating_aggregate_and_count_display_on_browse_search_and_detail(client):
    """AC-04: all active visitor surfaces show the same updated aggregate."""
    client.post("/place/1/rate", data={"rating": "1"})
    expected_rating = "★ 2.9"
    expected_count = "2 ratings"

    browse_card = card_for(client.get("/"), "Old Town Square")
    search_card = card_for(client.get("/?q=Old+Town+Square"), "Old Town Square")
    detail = client.get("/place/1")

    for rendered_card in (browse_card, search_card):
        assert expected_rating in rendered_card
        assert expected_count in rendered_card
    detail_text = detail.get_data(as_text=True)
    assert detail.status_code == 200
    assert expected_rating in detail_text
    assert expected_count in detail_text


def test_browse_and_search_sort_by_current_average(client):
    """AC-05: accepted ratings change descending current-average ordering."""
    import app as application

    database = application.DB_PATH
    alpha = "Ranking Alpha"
    bravo = "Ranking Bravo"
    alpha_id = add_place(database, alpha, 4.9)
    add_place(database, bravo, 4.0)

    initial_browse = client.get("/").get_data(as_text=True)
    assert initial_browse.index(alpha) < initial_browse.index(bravo)

    assert client.post(f"/place/{alpha_id}/rate", data={"rating": "1"}).status_code == 302
    assert aggregate(database, alpha_id) == pytest.approx((2.95, 5.9, 2))

    changed_browse = client.get("/").get_data(as_text=True)
    changed_search = client.get("/?q=Ranking").get_data(as_text=True)
    assert changed_browse.index(bravo) < changed_browse.index(alpha)
    assert changed_search.index(bravo) < changed_search.index(alpha)


def test_inactive_places_are_unavailable_and_cannot_be_rated(client):
    """AC-06: inactive is the sole visitor visibility and eligibility control."""
    import app as application

    database = application.DB_PATH
    before = aggregate(database, 5)

    browse = client.get("/")
    assert "Hidden Gallery" not in browse.get_data(as_text=True)

    # The query echo contains the requested name, so absence is scoped to the card link.
    search = client.get("/?q=Hidden+Gallery")
    assert "/place/5" not in search.get_data(as_text=True)

    detail = client.get("/place/5")
    assert detail.status_code == 404
    rejected_rating = client.post("/place/5/rate", data={"rating": "5"})
    assert rejected_rating.status_code == 404
    assert aggregate(database, 5) == pytest.approx(before)


def test_homepage_active_place_count_is_query_independent(client):
    """AC-07: homepage place count is all active places, not result-card count."""
    import app as application

    database = application.DB_PATH
    add_place(database, "Subset Count Place", 3.0, active=1)
    add_place(database, "Excluded Count Place", 5.0, active=0)

    for url in ("/", "/?q=Subset+Count", "/?q=no+matching+place"):
        response = client.get(url)
        assert response.status_code == 200
        assert '<strong>5</strong><span>places</span>' in statistics_for(response)


def test_homepage_active_unweighted_average_is_query_independent(client):
    """AC-08: each active place contributes one current average to the statistic."""
    import app as application

    database = application.DB_PATH
    connection = sqlite3.connect(database)
    try:
        # Active current averages are 1, 5, 3, and 3: arithmetic mean = 3.0.
        # Their counts intentionally differ, so a rating-count-weighted mean is not 3.0.
        connection.executemany(
            "UPDATE places SET rating = ?, rating_total = ?, rating_count = ? WHERE id = ?",
            [(1.0, 10.0, 10, 1), (5.0, 5.0, 1, 2), (3.0, 6.0, 2, 3), (3.0, 3.0, 1, 4)],
        )
        # A high inactive average must not be included.
        connection.execute(
            "UPDATE places SET rating = 5.0, rating_total = 5.0, rating_count = 1 WHERE id = 5")
        connection.commit()
    finally:
        connection.close()

    for url in ("/", "/?q=Old+Town", "/?q=no+matching+place"):
        response = client.get(url)
        assert response.status_code == 200
        stats = statistics_for(response)
        assert '<strong>4</strong><span>places</span>' in stats
        assert '<strong>3.0</strong><span>average rating</span>' in stats
