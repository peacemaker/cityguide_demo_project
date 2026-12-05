import re
import sqlite3

import pytest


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


def _connect(app_module):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _fetch_place(app_module, place_id):
    with _connect(app_module) as conn:
        return conn.execute("SELECT * FROM places WHERE id = ?", (place_id,)).fetchone()


def _all_places(app_module):
    with _connect(app_module) as conn:
        return conn.execute("SELECT * FROM places ORDER BY id").fetchall()


def _set_place(app_module, place_id, *, rating=None, rating_count=None, active=None):
    assignments = []
    values = []
    if rating is not None:
        assignments.append("rating = ?")
        values.append(rating)
    if rating_count is not None:
        assignments.append("rating_count = ?")
        values.append(rating_count)
    if active is not None:
        assignments.append("active = ?")
        values.append(1 if active else 0)
    assert assignments, "test helper requires at least one field to update"
    values.append(place_id)

    with _connect(app_module) as conn:
        conn.execute(
            f"UPDATE places SET {', '.join(assignments)} WHERE id = ?",
            values,
        )
        conn.commit()


def _set_only_active_places(app_module, active_place_ids):
    with _connect(app_module) as conn:
        conn.execute("UPDATE places SET active = 0")
        for place_id in active_place_ids:
            conn.execute("UPDATE places SET active = 1 WHERE id = ?", (place_id,))
        conn.commit()


def _html(response):
    return response.get_data(as_text=True)


def _assert_average_and_count_visible(html, rating, rating_count):
    assert f"{rating:.1f}" in html
    assert re.search(rf"\b{rating_count}\s+ratings?\b", html, re.IGNORECASE), html


def _assert_place_average_and_count_visible(html, name, rating, rating_count):
    assert name in html
    _assert_average_and_count_visible(html, rating, rating_count)


def _homepage_average(html):
    match = re.search(
        r"<strong>\s*([0-9]+(?:\.[0-9]+)?)\s*</strong>\s*<span>\s*average rating\s*</span>",
        html,
        re.IGNORECASE,
    )
    assert match, "homepage must display the overall average rating in the stats section"
    return float(match.group(1))


def _post_rating(client, place_id, rating):
    data = {} if rating is None else {"rating": str(rating)}
    return client.post(f"/place/{place_id}/rate", data=data, follow_redirects=False)


def _assert_stored_rating(app_module, place_id, expected_rating, expected_count):
    place = _fetch_place(app_module, place_id)
    assert place is not None
    assert place["rating_count"] == expected_count
    assert float(place["rating"]) == pytest.approx(expected_rating)


def test_ac01_existing_ratings_start_with_count_one_and_preserve_decimal(app_module):
    expected_seed_ratings = {
        1: 4.8,
        2: 4.5,
        3: 4.7,
        4: 4.2,
        5: 4.6,
    }

    places = {row["id"]: row for row in _all_places(app_module)}

    assert set(expected_seed_ratings).issubset(places)
    for place_id, expected_rating in expected_seed_ratings.items():
        place = places[place_id]
        assert place["rating_count"] == 1
        assert float(place["rating"]) == pytest.approx(expected_rating)
        assert not float(place["rating"]).is_integer()


def test_ac02_browse_displays_average_and_count_for_active_places(client, app_module):
    active_expectations = {
        1: ("Old Town Square", 4.8, 1),
        2: ("Riverside Park", 3.6, 2),
        3: ("Science Museum", 4.1, 3),
        4: ("Central Market", 2.7, 4),
    }
    for place_id, (_name, rating, rating_count) in active_expectations.items():
        _set_place(app_module, place_id, rating=rating, rating_count=rating_count, active=True)
    _set_place(app_module, 5, rating=4.9, rating_count=9, active=False)

    response = client.get("/")
    assert response.status_code == 200
    html = _html(response)

    for name, rating, rating_count in active_expectations.values():
        _assert_place_average_and_count_visible(html, name, rating, rating_count)
    assert "Hidden Gallery" not in html


def test_ac03_detail_displays_average_and_count_consistent_with_browse(client, app_module):
    _set_place(app_module, 2, rating=3.6, rating_count=4, active=True)

    browse_response = client.get("/?q=Riverside")
    detail_response = client.get("/place/2")

    assert browse_response.status_code == 200
    assert detail_response.status_code == 200
    for html in (_html(browse_response), _html(detail_response)):
        _assert_place_average_and_count_visible(html, "Riverside Park", 3.6, 4)


def test_ac04_accepts_each_whole_star_value_for_active_place(client, app_module):
    _set_place(app_module, 1, rating=4.0, rating_count=1, active=True)

    detail_html = _html(client.get("/place/1"))
    for star in range(1, 6):
        assert re.search(rf"value=[\"']{star}[\"']", detail_html)

    expected_rating = 4.0
    expected_count = 1
    for star in range(1, 6):
        response = _post_rating(client, 1, star)
        assert response.status_code in {200, 201, 204, 302, 303}
        expected_rating = ((expected_rating * expected_count) + star) / (expected_count + 1)
        expected_count += 1
        _assert_stored_rating(app_module, 1, expected_rating, expected_count)


def test_ac05_valid_rating_updates_average_and_count_using_stored_precision(client, app_module):
    _set_place(app_module, 1, rating=4.25, rating_count=2, active=True)

    response = _post_rating(client, 1, 5)

    assert response.status_code in {200, 201, 204, 302, 303}
    expected_rating = ((4.25 * 2) + 5) / 3
    _assert_stored_rating(app_module, 1, expected_rating, 3)

    for path in ("/?q=Old", "/place/1"):
        page = client.get(path)
        assert page.status_code == 200
        _assert_place_average_and_count_visible(_html(page), "Old Town Square", expected_rating, 3)


def test_ac06_rating_submission_persists_across_page_loads(client, app_module):
    _set_place(app_module, 3, rating=2.0, rating_count=1, active=True)

    response = _post_rating(client, 3, 4)
    assert response.status_code in {200, 201, 204, 302, 303}
    _assert_stored_rating(app_module, 3, 3.0, 2)

    client.get("/?q=Old")
    for path in ("/", "/?q=Science", "/place/3", "/place/3"):
        page = client.get(path)
        assert page.status_code == 200
        _assert_place_average_and_count_visible(_html(page), "Science Museum", 3.0, 2)


def test_ac07_invalid_ratings_do_not_change_rating_data(client, app_module):
    _set_place(app_module, 1, rating=3.75, rating_count=8, active=True)
    invalid_values = [None, "not-a-number", "3.5", "0", "6"]

    for invalid_value in invalid_values:
        response = _post_rating(client, 1, invalid_value)
        assert response.status_code < 500
        _assert_stored_rating(app_module, 1, 3.75, 8)


def test_ac08_inactive_place_not_browseable_viewable_or_rateable(client, app_module):
    hidden_before = _fetch_place(app_module, 5)
    assert hidden_before["active"] == 0

    for path in ("/", "/?q=Hidden"):
        response = client.get(path)
        assert response.status_code == 200
        assert "Hidden Gallery" not in _html(response)

    detail_response = client.get("/place/5")
    assert detail_response.status_code in {403, 404}
    assert "Rate this place" not in _html(detail_response)

    post_response = _post_rating(client, 5, 5)
    assert post_response.status_code in {400, 403, 404}
    hidden_after = _fetch_place(app_module, 5)
    assert float(hidden_after["rating"]) == pytest.approx(float(hidden_before["rating"]))
    assert hidden_after["rating_count"] == hidden_before["rating_count"]


def test_ac09_homepage_average_excludes_inactive_places(client, app_module):
    for place_id in (1, 2, 3, 4):
        _set_place(app_module, place_id, rating=4.0, rating_count=1, active=True)
    _set_place(app_module, 5, rating=1.0, rating_count=1, active=False)

    response = client.get("/")

    assert response.status_code == 200
    html = _html(response)
    assert _homepage_average(html) == pytest.approx(4.0)
    assert "Hidden Gallery" not in html


def test_ac10_homepage_average_remains_unweighted_by_rating_count(client, app_module):
    _set_only_active_places(app_module, [1, 2])
    _set_place(app_module, 1, rating=5.0, rating_count=1)
    _set_place(app_module, 2, rating=1.0, rating_count=9)

    response = client.get("/")

    assert response.status_code == 200
    unweighted_average = (5.0 + 1.0) / 2
    count_weighted_average = ((5.0 * 1) + (1.0 * 9)) / 10
    assert _homepage_average(_html(response)) == pytest.approx(unweighted_average)
    assert _homepage_average(_html(response)) != pytest.approx(count_weighted_average)


def test_ac11_submission_recalculates_homepage_average_unweighted(client, app_module):
    _set_only_active_places(app_module, [1, 2])
    _set_place(app_module, 1, rating=4.0, rating_count=1)
    _set_place(app_module, 2, rating=2.0, rating_count=3)

    before_response = client.get("/")
    assert before_response.status_code == 200
    assert _homepage_average(_html(before_response)) == pytest.approx(3.0)

    response = _post_rating(client, 1, 2)
    assert response.status_code in {200, 201, 204, 302, 303}
    _assert_stored_rating(app_module, 1, 3.0, 2)

    after_response = client.get("/")
    assert after_response.status_code == 200
    assert _homepage_average(_html(after_response)) == pytest.approx(2.5)


def test_ac12_browse_ordering_uses_updated_current_average(client, app_module):
    _set_only_active_places(app_module, [1, 2])
    _set_place(app_module, 1, rating=4.0, rating_count=1)
    _set_place(app_module, 2, rating=4.4, rating_count=1)

    before_html = _html(client.get("/"))
    assert before_html.index("Riverside Park") < before_html.index("Old Town Square")

    response = _post_rating(client, 1, 5)
    assert response.status_code in {200, 201, 204, 302, 303}
    _assert_stored_rating(app_module, 1, 4.5, 2)

    after_response = client.get("/")
    assert after_response.status_code == 200
    after_html = _html(after_response)
    assert after_html.index("Old Town Square") < after_html.index("Riverside Park")
    _assert_place_average_and_count_visible(after_html, "Old Town Square", 4.5, 2)
