import re
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import app as application  # noqa: E402


def _connect(app_module=application):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


@pytest.fixture
def fresh_app(tmp_path, monkeypatch):
    db_path = tmp_path / "cityguide.db"
    monkeypatch.setattr(application, "DB_PATH", db_path)
    application.app.config.update(TESTING=True)
    application.init_db()
    return application


@pytest.fixture
def client(fresh_app):
    with fresh_app.app.test_client() as test_client:
        yield test_client


def _place(app_module, place_id):
    with _connect(app_module) as conn:
        return conn.execute("SELECT * FROM places WHERE id = ?", (place_id,)).fetchone()


def _all_places(app_module):
    with _connect(app_module) as conn:
        return conn.execute("SELECT * FROM places ORDER BY id").fetchall()


def _set_place_rating(app_module, place_id, rating, rating_count):
    with _connect(app_module) as conn:
        conn.execute(
            "UPDATE places SET rating = ?, rating_count = ? WHERE id = ?",
            (rating, rating_count, place_id),
        )
        conn.commit()


def _rating_label(rating, rating_count):
    noun = "rating" if rating_count == 1 else "ratings"
    return f"★ {rating:.1f} ({rating_count} {noun})"


def _average_stat(html):
    match = re.search(
        r'<div class="stat"><strong>([^<]+)</strong><span>average rating</span></div>',
        html,
    )
    assert match, "homepage average-rating statistic was not rendered"
    return match.group(1)


def _card_order(html):
    return re.findall(r"<h2>([^<]+)</h2>", html)


def _rating_radio_values(html):
    radio_tags = []
    for tag in re.findall(r"<input\b[^>]*>", html, flags=re.IGNORECASE):
        if re.search(r'\bname=["\']rating["\']', tag, flags=re.IGNORECASE) and re.search(
            r'\btype=["\']radio["\']', tag, flags=re.IGNORECASE
        ):
            radio_tags.append(tag)

    values = []
    for tag in radio_tags:
        match = re.search(r'\bvalue=["\']([^"\']+)["\']', tag, flags=re.IGNORECASE)
        assert match, f"rating radio input lacks a value: {tag}"
        values.append(match.group(1))
    return sorted(values, key=int)


def test_existing_places_initialize_with_one_preserved_rating_and_reinit_is_idempotent(
    tmp_path, monkeypatch
):
    """AC-01: rollout/migration preserves existing rating as one initial contribution."""
    db_path = tmp_path / "legacy_cityguide.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE places (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL,
                city TEXT NOT NULL,
                rating REAL NOT NULL,
                active INTEGER NOT NULL DEFAULT 1
            )
            """
        )
        conn.executemany(
            """
            INSERT INTO places
                (id, name, category, description, city, rating, active)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    101,
                    "Legacy Decimal Plaza",
                    "Historic",
                    "A pre-feature place with a non-integer rating.",
                    "Kyiv",
                    3.25,
                    1,
                ),
                (
                    102,
                    "Legacy Hidden Decimal",
                    "Art",
                    "A pre-feature inactive place that still has an initial rating.",
                    "Kyiv",
                    2.75,
                    0,
                ),
            ],
        )

    monkeypatch.setattr(application, "DB_PATH", db_path)
    application.init_db()

    with _connect(application) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(places)").fetchall()}
        assert "rating_count" in columns
        rows = conn.execute(
            "SELECT id, rating, rating_count, active FROM places ORDER BY id"
        ).fetchall()

    assert rows, "migration should leave existing and seeded places available"
    assert all(row["rating_count"] == 1 for row in rows)
    assert _place(application, 1)["rating"] == pytest.approx(4.8)
    assert _place(application, 101)["rating"] == pytest.approx(3.25)
    assert _place(application, 102)["rating"] == pytest.approx(2.75)

    before_second_init = {
        row["id"]: (row["rating"], row["rating_count"], row["active"]) for row in rows
    }
    application.init_db()
    after_second_init = {
        row["id"]: (row["rating"], row["rating_count"], row["active"])
        for row in _all_places(application)
    }
    assert after_second_init == before_second_init


def test_active_place_detail_exposes_five_star_rating_control(client):
    """AC-02: an unauthenticated visitor can submit one of five star values."""
    response = client.get("/place/1")
    assert response.status_code == 200

    html = response.get_data(as_text=True)
    assert "Rate this place" in html
    assert 'method="post"' in html.lower()
    assert 'action="/place/1/rate"' in html
    assert _rating_radio_values(html) == ["1", "2", "3", "4", "5"]
    assert "Submit rating" in html


def test_valid_rating_updates_average_count_display_and_persists_after_reinit(
    fresh_app, client
):
    """AC-03/AC-06/AC-10: accepted rating uses the decimal initial rating and persists."""
    initial = _place(fresh_app, 1)
    assert initial["rating"] == pytest.approx(4.8)
    assert initial["rating_count"] == 1

    response = client.post("/place/1/rate", data={"rating": "4"})
    assert response.status_code < 400

    updated = _place(fresh_app, 1)
    assert updated["rating_count"] == 2
    assert updated["rating"] == pytest.approx((4.8 + 4) / 2)

    detail_html = client.get("/place/1").get_data(as_text=True)
    assert _rating_label(4.4, 2) in detail_html

    browse_html = client.get("/").get_data(as_text=True)
    assert _rating_label(4.4, 2) in browse_html

    # Re-running database initialization simulates an application restart against
    # the same persistent database: submitted ratings must remain and the initial
    # rating must not be applied a second time.
    application.init_db()
    persisted = _place(fresh_app, 1)
    assert persisted["rating_count"] == 2
    assert persisted["rating"] == pytest.approx(4.4)
    assert _rating_label(4.4, 2) in client.get("/place/1").get_data(as_text=True)


def test_invalid_ratings_are_rejected_without_mutation(fresh_app, client):
    """AC-04: invalid direct submissions fail safely and do not alter rating data."""
    invalid_payloads = [
        {"rating": "0"},
        {"rating": "6"},
        {"rating": "-1"},
        {"rating": ""},
        {},
        {"rating": "not-a-number"},
        {"rating": "3.5"},
    ]

    original = _place(fresh_app, 1)
    for payload in invalid_payloads:
        response = client.post("/place/1/rate", data=payload)
        assert response.status_code == 400
        unchanged = _place(fresh_app, 1)
        assert unchanged["rating"] == pytest.approx(original["rating"])
        assert unchanged["rating_count"] == original["rating_count"]


def test_browse_cards_show_rating_counts_before_and_after_submission(fresh_app, client):
    """AC-05: browse/search cards show the current average and total rating count."""
    homepage = client.get("/")
    assert homepage.status_code == 200
    html = homepage.get_data(as_text=True)

    for place in _all_places(fresh_app):
        if place["active"]:
            assert place["name"] in html
            assert _rating_label(place["rating"], 1) in html
        else:
            assert place["name"] not in html

    response = client.post("/place/1/rate", data={"rating": "4"})
    assert response.status_code < 400

    updated_label = _rating_label(4.4, 2)
    updated_home = client.get("/").get_data(as_text=True)
    assert "Old Town Square" in updated_home
    assert updated_label in updated_home

    search_results = client.get("/?q=Old").get_data(as_text=True)
    assert "Old Town Square" in search_results
    assert updated_label in search_results


def test_homepage_average_uses_active_places_unweighted_with_and_without_search(
    fresh_app, client
):
    """AC-07: homepage average includes active visitor-visible places once each."""
    with _connect(fresh_app) as conn:
        conn.executemany(
            "UPDATE places SET rating = ?, rating_count = ? WHERE id = ?",
            [
                (5.0, 100, 1),
                (1.0, 1, 2),
                (3.0, 2, 3),
                (4.2, 7, 4),
                (5.0, 500, 5),  # inactive and visitor-hidden; must be excluded
            ],
        )
        conn.commit()

    expected_active_unweighted_display = "3.3"  # (5.0 + 1.0 + 3.0 + 4.2) / 4
    homepage_html = client.get("/").get_data(as_text=True)
    assert _average_stat(homepage_html) == expected_active_unweighted_display

    searched_html = client.get("/?q=Science").get_data(as_text=True)
    assert "Science Museum" in searched_html
    assert _average_stat(searched_html) == expected_active_unweighted_display


def test_inactive_places_are_not_viewable_or_rateable_and_excluded_from_overall_average(
    fresh_app, client
):
    """AC-08: inactive places are not visitor targets and cannot be mutated by POST."""
    _set_place_rating(fresh_app, 5, 1.0, 1)
    hidden_before = _place(fresh_app, 5)

    homepage_html = client.get("/").get_data(as_text=True)
    assert "Hidden Gallery" not in homepage_html
    assert _average_stat(homepage_html) == "4.5"

    detail_response = client.get("/place/5")
    assert detail_response.status_code == 404

    rating_response = client.post("/place/5/rate", data={"rating": "5"})
    assert rating_response.status_code == 404
    hidden_after = _place(fresh_app, 5)
    assert hidden_after["rating"] == pytest.approx(hidden_before["rating"])
    assert hidden_after["rating_count"] == hidden_before["rating_count"]
    assert _average_stat(client.get("/").get_data(as_text=True)) == "4.5"


def test_browse_order_uses_current_average_after_ratings(fresh_app, client):
    """AC-09: displayed ratings and rating-descending ordering use current averages."""
    with _connect(fresh_app) as conn:
        conn.executemany(
            "UPDATE places SET name = ? WHERE id = ?",
            [
                ("Rating Order Old Town", 1),
                ("Rating Order Market", 4),
            ],
        )
        conn.commit()

    # Central Market starts below Old Town (4.2 vs 4.8). Repeated accepted
    # visitor ratings raise its current community average above Old Town.
    for _ in range(10):
        response = client.post("/place/4/rate", data={"rating": "5"})
        assert response.status_code < 400

    updated_market = _place(fresh_app, 4)
    assert updated_market["rating_count"] == 11
    assert updated_market["rating"] == pytest.approx((4.2 + (10 * 5)) / 11)

    homepage_html = client.get("/").get_data(as_text=True)
    homepage_order = _card_order(homepage_html)
    assert homepage_order.index("Rating Order Market") < homepage_order.index(
        "Rating Order Old Town"
    )
    assert _rating_label(updated_market["rating"], 11) in homepage_html

    search_html = client.get("/?q=Rating%20Order").get_data(as_text=True)
    search_order = _card_order(search_html)
    assert search_order.index("Rating Order Market") < search_order.index(
        "Rating Order Old Town"
    )
    assert _rating_label(updated_market["rating"], 11) in search_html
