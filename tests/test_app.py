import math
import re
import sqlite3
from html.parser import HTMLParser
from urllib.parse import urlparse

import pytest


ACTIVE_PLACE_NAMES = [
    "Old Town Square",
    "Riverside Park",
    "Science Museum",
    "Central Market",
]


@pytest.fixture
def application(tmp_path, monkeypatch):
    import app as application_module

    db = tmp_path / "test.db"
    monkeypatch.setattr(application_module, "DB_PATH", db)
    application_module.app.config["TESTING"] = True
    return application_module


@pytest.fixture
def initialized_app(application):
    application.init_db()
    return application


@pytest.fixture
def client(initialized_app):
    with initialized_app.app.test_client() as test_client:
        yield test_client


def _connect(application):
    conn = sqlite3.connect(application.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _get_place(application, place_id):
    conn = _connect(application)
    try:
        row = conn.execute("SELECT * FROM places WHERE id = ?", (place_id,)).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def _update_place(application, place_id, **values):
    assert values, "at least one column must be updated"
    assignments = ", ".join(f"{column} = ?" for column in values)
    params = list(values.values()) + [place_id]
    conn = _connect(application)
    try:
        conn.execute(f"UPDATE places SET {assignments} WHERE id = ?", params)
        conn.commit()
    finally:
        conn.close()


def _post_rating(client, place_id, rating, *, follow_redirects=False):
    return client.post(
        f"/place/{place_id}/rate",
        data={"rating": str(rating)},
        follow_redirects=follow_redirects,
    )


def _assert_float_close(actual, expected, *, abs_tol=1e-9):
    assert math.isclose(actual, expected, rel_tol=0, abs_tol=abs_tol), (
        f"expected {expected}, got {actual}"
    )


def _assert_rating_visible(text, expected_rating):
    assert f"{expected_rating:.1f}" in text, text


def _assert_count_visible(text, expected_count):
    assert f"{expected_count} rating" in text.lower(), text


class _CardTextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.cards = []
        self._in_card_depth = 0
        self._current_text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get("class", "").split()
        if tag == "article" and "card" in classes:
            self._in_card_depth = 1
            self._current_text = []
        elif self._in_card_depth:
            self._in_card_depth += 1

    def handle_endtag(self, tag):
        if not self._in_card_depth:
            return
        self._in_card_depth -= 1
        if self._in_card_depth == 0:
            self.cards.append(" ".join(" ".join(self._current_text).split()))

    def handle_data(self, data):
        if self._in_card_depth and data.strip():
            self._current_text.append(data.strip())


def _card_texts(html):
    parser = _CardTextParser()
    parser.feed(html)
    return parser.cards


def _card_for(html, place_name):
    for card in _card_texts(html):
        if place_name in card:
            return card
    raise AssertionError(f"No card found for {place_name!r}; cards were {_card_texts(html)!r}")


def _card_names_in_order(html):
    names = []
    for card in _card_texts(html):
        for name in ACTIVE_PLACE_NAMES:
            if name in card:
                names.append(name)
                break
    return names


class _RatingFormParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []
        self._current_form = None
        self._current_select_name = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self._current_form = {
                "method": attrs.get("method", "get").lower(),
                "action": attrs.get("action", ""),
                "rating_values": [],
                "has_submit": False,
                "text": [],
            }
            return

        if self._current_form is None:
            return

        if tag == "input":
            input_name = attrs.get("name")
            input_type = attrs.get("type", "text").lower()
            if input_name == "rating" and "value" in attrs:
                self._current_form["rating_values"].append(attrs["value"])
            if input_type == "submit":
                self._current_form["has_submit"] = True
        elif tag == "button":
            button_type = attrs.get("type", "submit").lower()
            if button_type == "submit":
                self._current_form["has_submit"] = True
            if attrs.get("name") == "rating" and "value" in attrs:
                self._current_form["rating_values"].append(attrs["value"])
        elif tag == "select":
            self._current_select_name = attrs.get("name")
        elif tag == "option" and self._current_select_name == "rating" and "value" in attrs:
            self._current_form["rating_values"].append(attrs["value"])

    def handle_endtag(self, tag):
        if tag == "form" and self._current_form is not None:
            self.forms.append(self._current_form)
            self._current_form = None
            self._current_select_name = None
        elif tag == "select":
            self._current_select_name = None

    def handle_data(self, data):
        if self._current_form is not None and data.strip():
            self._current_form["text"].append(data.strip())


def _rating_forms(html):
    parser = _RatingFormParser()
    parser.feed(html)
    return parser.forms


def _rating_form_from_detail(client, place_id):
    response = client.get(f"/place/{place_id}")
    assert response.status_code == 200
    forms = _rating_forms(response.get_data(as_text=True))
    valid_values = {"1", "2", "3", "4", "5"}
    matching_forms = [
        form
        for form in forms
        if set(form["rating_values"]) == valid_values and form["method"] == "post"
    ]
    assert matching_forms, f"expected a POST rating form with values 1 through 5, got {forms!r}"
    return matching_forms[0]


def _path_from_action(action, fallback):
    if not action:
        return fallback
    parsed = urlparse(action)
    return parsed.path + (f"?{parsed.query}" if parsed.query else "")


def _homepage_average_value(html):
    match = re.search(
        r"<strong>\s*([^<]+?)\s*</strong>\s*<span>\s*average rating\s*</span>",
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    assert match, "homepage average rating statistic was not found"
    return float(match.group(1).strip())


def test_existing_place_ratings_seed_rating_count_one_and_preserve_decimals(application):
    conn = _connect(application)
    try:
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
            INSERT INTO places (id, name, category, description, city, rating, active)
            VALUES (?, ?, 'Test', 'Legacy place', 'Kyiv', ?, ?)
            """,
            [
                (101, "Legacy Decimal Low", 3.25, 1),
                (102, "Legacy Decimal High", 4.75, 0),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    application.init_db()

    migrated_low = _get_place(application, 101)
    migrated_high = _get_place(application, 102)
    assert migrated_low["rating_count"] == 1
    assert migrated_high["rating_count"] == 1
    _assert_float_close(migrated_low["rating"], 3.25)
    _assert_float_close(migrated_high["rating"], 4.75)


def test_place_detail_exposes_five_star_rating_form_for_active_place(client):
    form = _rating_form_from_detail(client, 1)

    assert set(form["rating_values"]) == {"1", "2", "3", "4", "5"}
    assert form["has_submit"]
    assert "rate" in " ".join(form["text"]).lower()


def test_each_valid_whole_star_rating_is_accepted_for_active_place(client, initialized_app):
    form = _rating_form_from_detail(client, 1)
    action = _path_from_action(form["action"], "/place/1")

    for expected_count, rating in enumerate(range(1, 6), start=2):
        response = client.post(action, data={"rating": str(rating)}, follow_redirects=False)
        assert response.status_code < 400
        place = _get_place(initialized_app, 1)
        assert place["rating_count"] == expected_count

    place = _get_place(initialized_app, 1)
    _assert_float_close(place["rating"], (4.8 + 1 + 2 + 3 + 4 + 5) / 6)


def test_valid_rating_updates_average_count_and_persists_across_requests(client, initialized_app):
    before = _get_place(initialized_app, 1)
    assert before["rating_count"] == 1
    _assert_float_close(before["rating"], 4.8)

    response = _post_rating(client, 1, 3)
    assert response.status_code < 400

    expected_average = ((4.8 * 1) + 3) / 2
    after = _get_place(initialized_app, 1)
    assert after["rating_count"] == 2
    _assert_float_close(after["rating"], expected_average)

    with initialized_app.app.test_client() as second_client:
        detail_response = second_client.get("/place/1")
        home_response = second_client.get("/")

    assert detail_response.status_code == 200
    assert home_response.status_code == 200
    detail_html = detail_response.get_data(as_text=True)
    home_html = home_response.get_data(as_text=True)
    _assert_rating_visible(detail_html, expected_average)
    _assert_count_visible(detail_html, 2)
    old_town_card = _card_for(home_html, "Old Town Square")
    _assert_rating_visible(old_town_card, expected_average)
    _assert_count_visible(old_town_card, 2)


def test_multiple_valid_ratings_cumulatively_update_average_and_count(client, initialized_app):
    first_response = _post_rating(client, 2, 1)
    assert first_response.status_code < 400
    after_first = _get_place(initialized_app, 2)
    assert after_first["rating_count"] == 2
    _assert_float_close(after_first["rating"], ((4.5 * 1) + 1) / 2)

    second_response = _post_rating(client, 2, 5)
    assert second_response.status_code < 400
    after_second = _get_place(initialized_app, 2)
    assert after_second["rating_count"] == 3
    _assert_float_close(after_second["rating"], ((4.5 * 1) + 1 + 5) / 3)

    third_response = _post_rating(client, 2, 2)
    assert third_response.status_code < 400
    after_third = _get_place(initialized_app, 2)
    assert after_third["rating_count"] == 4
    _assert_float_close(after_third["rating"], ((4.5 * 1) + 1 + 5 + 2) / 4)


def test_invalid_rating_submissions_are_rejected_without_changes(client, initialized_app):
    original = _get_place(initialized_app, 1)
    invalid_payloads = [
        {},
        {"rating": ""},
        {"rating": "not-a-number"},
        {"rating": "3.5"},
        {"rating": "0"},
        {"rating": "6"},
    ]

    for payload in invalid_payloads:
        response = client.post("/place/1/rate", data=payload, follow_redirects=False)
        assert response.status_code < 500
        unchanged = _get_place(initialized_app, 1)
        assert unchanged["rating_count"] == original["rating_count"]
        _assert_float_close(unchanged["rating"], original["rating"])


def test_homepage_cards_show_current_average_and_rating_count(client, initialized_app):
    initial_response = client.get("/")
    assert initial_response.status_code == 200
    initial_html = initial_response.get_data(as_text=True)
    assert "Hidden Gallery" not in initial_html

    expected_seed_ratings = {
        "Old Town Square": 4.8,
        "Riverside Park": 4.5,
        "Science Museum": 4.7,
        "Central Market": 4.2,
    }
    for place_name, expected_rating in expected_seed_ratings.items():
        card = _card_for(initial_html, place_name)
        _assert_rating_visible(card, expected_rating)
        _assert_count_visible(card, 1)

    response = _post_rating(client, 1, 2)
    assert response.status_code < 400
    updated_response = client.get("/")
    assert updated_response.status_code == 200
    updated_card = _card_for(updated_response.get_data(as_text=True), "Old Town Square")
    _assert_rating_visible(updated_card, ((4.8 * 1) + 2) / 2)
    _assert_count_visible(updated_card, 2)


def test_place_detail_shows_current_average_and_rating_count(client):
    initial_response = client.get("/place/4")
    assert initial_response.status_code == 200
    initial_html = initial_response.get_data(as_text=True)
    assert "Central Market" in initial_html
    _assert_rating_visible(initial_html, 4.2)
    _assert_count_visible(initial_html, 1)

    response = _post_rating(client, 4, 2)
    assert response.status_code < 400

    updated_response = client.get("/place/4")
    assert updated_response.status_code == 200
    updated_html = updated_response.get_data(as_text=True)
    _assert_rating_visible(updated_html, ((4.2 * 1) + 2) / 2)
    _assert_count_visible(updated_html, 2)


def test_homepage_overall_average_excludes_inactive_and_is_unweighted(client, initialized_app):
    _update_place(initialized_app, 1, rating=2.0, rating_count=100, active=1)
    _update_place(initialized_app, 2, rating=4.0, rating_count=1, active=1)
    _update_place(initialized_app, 3, rating=5.0, rating_count=1, active=0)
    _update_place(initialized_app, 4, rating=5.0, rating_count=1, active=0)
    _update_place(initialized_app, 5, rating=5.0, rating_count=1, active=0)

    response = client.get("/")
    assert response.status_code == 200
    html = response.get_data(as_text=True)

    assert _card_names_in_order(html) == ["Riverside Park", "Old Town Square"]
    _assert_float_close(_homepage_average_value(html), 3.0)
    assert "Science Museum" not in html
    assert "Central Market" not in html
    assert "Hidden Gallery" not in html


def test_inactive_places_are_not_viewable_or_rateable_and_do_not_change_averages(
    client, initialized_app
):
    inactive_before = _get_place(initialized_app, 5)
    home_before = client.get("/").get_data(as_text=True)
    average_before = _homepage_average_value(home_before)

    list_response = client.get("/")
    assert "Hidden Gallery" not in list_response.get_data(as_text=True)

    detail_response = client.get("/place/5")
    assert detail_response.status_code == 404

    rate_response = client.post("/place/5/rate", data={"rating": "5"}, follow_redirects=False)
    assert rate_response.status_code >= 400
    assert rate_response.status_code < 500

    inactive_after = _get_place(initialized_app, 5)
    assert inactive_after["rating_count"] == inactive_before["rating_count"]
    _assert_float_close(inactive_after["rating"], inactive_before["rating"])

    home_after = client.get("/").get_data(as_text=True)
    _assert_float_close(_homepage_average_value(home_after), average_before)


def test_browsing_and_search_order_by_current_average_after_ratings(client, initialized_app):
    _update_place(initialized_app, 1, rating=1.0, rating_count=1, active=1)
    _update_place(initialized_app, 2, rating=4.0, rating_count=1, active=1)
    _update_place(initialized_app, 3, rating=3.0, rating_count=1, active=1)
    _update_place(initialized_app, 4, rating=2.0, rating_count=1, active=1)

    assert _card_names_in_order(client.get("/").get_data(as_text=True))[0] == "Riverside Park"

    for _ in range(4):
        response = _post_rating(client, 1, 5)
        assert response.status_code < 400

    updated_old_town = _get_place(initialized_app, 1)
    _assert_float_close(updated_old_town["rating"], (1 + 5 + 5 + 5 + 5) / 5)
    assert updated_old_town["rating_count"] == 5

    homepage_names = _card_names_in_order(client.get("/").get_data(as_text=True))
    search_names = _card_names_in_order(client.get("/?q=e").get_data(as_text=True))
    assert homepage_names[0] == "Old Town Square"
    assert search_names[0] == "Old Town Square"
