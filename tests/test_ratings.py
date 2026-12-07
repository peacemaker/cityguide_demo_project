import sqlite3
from html.parser import HTMLParser

import pytest


class FormParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []
        self._current_form = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self._current_form = {"attrs": attrs, "inputs": [], "buttons": []}
        elif self._current_form is not None and tag == "input":
            self._current_form["inputs"].append(attrs)
        elif self._current_form is not None and tag == "button":
            self._current_form["buttons"].append(attrs)

    def handle_endtag(self, tag):
        if tag == "form" and self._current_form is not None:
            self.forms.append(self._current_form)
            self._current_form = None


class TextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def visible_text(html):
    parser = TextParser()
    parser.feed(html)
    return " ".join(" ".join(parser.parts).split())


def forms_in(html):
    parser = FormParser()
    parser.feed(html)
    return parser.forms


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    import app as application

    db_path = tmp_path / "ratings_acceptance.db"
    monkeypatch.setattr(application, "DB_PATH", db_path)
    application.init_db()
    application.app.config["TESTING"] = True

    with application.app.test_client() as client:
        yield {"app": application.app, "client": client, "db_path": db_path}


def db_row(db_path, place_id):
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            "SELECT id, name, rating, rating_count, active FROM places WHERE id = ?",
            (place_id,),
        ).fetchone()


def replace_places(db_path, rows):
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM places")
        conn.executemany(
            """
            INSERT INTO places
                (id, name, category, description, city, rating, rating_count, active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.commit()


def assert_place_state(db_path, place_id, *, expected_rating, expected_count):
    row = db_row(db_path, place_id)
    assert row is not None
    assert float(row["rating"]) == pytest.approx(expected_rating)
    assert int(row["rating_count"]) == expected_count


def assert_page_shows_rating_and_count(html, *, expected_rating_text, expected_count_text):
    text = visible_text(html)
    assert expected_rating_text in text
    assert expected_count_text in text


def test_active_place_detail_has_five_star_rating_form_and_initial_rating_count(app_env):
    response = app_env["client"].get("/place/1")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    text = visible_text(html)
    assert "Old Town Square" in text
    assert_page_shows_rating_and_count(
        html,
        expected_rating_text="4.8",
        expected_count_text="1 rating",
    )
    assert_place_state(
        app_env["db_path"],
        1,
        expected_rating=4.8,
        expected_count=1,
    )

    rating_forms = []
    for form in forms_in(html):
        rating_inputs = [
            input_attrs
            for input_attrs in form["inputs"]
            if input_attrs.get("name") == "rating"
            and input_attrs.get("type") == "radio"
        ]
        if rating_inputs:
            rating_forms.append((form, rating_inputs))

    assert len(rating_forms) == 1
    form, rating_inputs = rating_forms[0]
    assert form["attrs"].get("method", "").lower() == "post"
    assert form["attrs"].get("action", "").endswith("/place/1")
    assert sorted(input_attrs.get("value") for input_attrs in rating_inputs) == [
        "1",
        "2",
        "3",
        "4",
        "5",
    ]
    assert any(
        button_attrs.get("type", "submit") == "submit"
        for button_attrs in form["buttons"]
    )


def test_valid_rating_submission_updates_average_count_and_persists_across_navigation(app_env):
    client = app_env["client"]
    db_path = app_env["db_path"]

    first_response = client.post("/place/1", data={"rating": "2"}, follow_redirects=True)
    assert first_response.status_code == 200
    assert_page_shows_rating_and_count(
        first_response.get_data(as_text=True),
        expected_rating_text="3.4",
        expected_count_text="2 ratings",
    )
    assert_place_state(db_path, 1, expected_rating=(4.8 + 2) / 2, expected_count=2)

    second_response = client.post("/place/1", data={"rating": "5"}, follow_redirects=True)
    assert second_response.status_code == 200
    expected_average = (4.8 + 2 + 5) / 3
    assert_page_shows_rating_and_count(
        second_response.get_data(as_text=True),
        expected_rating_text="3.9",
        expected_count_text="3 ratings",
    )
    assert_place_state(db_path, 1, expected_rating=expected_average, expected_count=3)

    home_response = client.get("/")
    assert home_response.status_code == 200
    home_text = visible_text(home_response.get_data(as_text=True))
    assert "Old Town Square" in home_text
    assert "3.9" in home_text
    assert "3 ratings" in home_text

    search_response = client.get("/?q=Old+Town")
    assert search_response.status_code == 200
    search_text = visible_text(search_response.get_data(as_text=True))
    assert "Old Town Square" in search_text
    assert "3.9" in search_text
    assert "3 ratings" in search_text

    with app_env["app"].test_client() as later_client:
        later_response = later_client.get("/place/1")
    assert later_response.status_code == 200
    assert_page_shows_rating_and_count(
        later_response.get_data(as_text=True),
        expected_rating_text="3.9",
        expected_count_text="3 ratings",
    )


def test_invalid_rating_submissions_are_rejected_without_changing_average_or_count(app_env):
    client = app_env["client"]
    db_path = app_env["db_path"]
    invalid_payloads = [
        {},
        {"rating": "not-a-number"},
        {"rating": "0"},
        {"rating": "6"},
        {"rating": "3.5"},
    ]

    for payload in invalid_payloads:
        before = db_row(db_path, 1)
        response = client.post("/place/1", data=payload, follow_redirects=False)
        after = db_row(db_path, 1)

        assert 400 <= response.status_code < 500
        assert float(after["rating"]) == pytest.approx(float(before["rating"]))
        assert int(after["rating_count"]) == int(before["rating_count"])

    assert_place_state(db_path, 1, expected_rating=4.8, expected_count=1)


def test_homepage_browse_and_search_results_show_average_and_rating_count(app_env):
    replace_places(
        app_env["db_path"],
        [
            (
                101,
                "Alpha Garden",
                "Nature",
                "A public garden used to verify browse rating display.",
                "Kyiv",
                4.4,
                1,
                1,
            ),
            (
                102,
                "Beta Museum",
                "Museum",
                "A museum used to verify browse rating-count display.",
                "Kyiv",
                3.2,
                4,
                1,
            ),
            (
                103,
                "Gamma Hidden Club",
                "Hidden",
                "An inactive place that visitors should not see.",
                "Kyiv",
                5.0,
                9,
                0,
            ),
        ],
    )

    browse_response = app_env["client"].get("/")
    assert browse_response.status_code == 200
    browse_text = visible_text(browse_response.get_data(as_text=True))
    assert "Alpha Garden" in browse_text
    assert "4.4" in browse_text
    assert "1 rating" in browse_text
    assert "Beta Museum" in browse_text
    assert "3.2" in browse_text
    assert "4 ratings" in browse_text
    assert "Gamma Hidden Club" not in browse_text

    search_response = app_env["client"].get("/?q=Alpha")
    assert search_response.status_code == 200
    search_text = visible_text(search_response.get_data(as_text=True))
    assert "Alpha Garden" in search_text
    assert "4.4" in search_text
    assert "1 rating" in search_text
    assert "Beta Museum" not in search_text
    assert "Gamma Hidden Club" not in search_text


def test_homepage_overall_average_uses_active_unweighted_current_averages(app_env):
    replace_places(
        app_env["db_path"],
        [
            (
                201,
                "Many Ratings Low Average",
                "Historic",
                "Eligible active place with many ratings and a lower current average.",
                "Kyiv",
                2.0,
                101,
                1,
            ),
            (
                202,
                "Few Ratings High Average",
                "Food",
                "Eligible active place with few ratings and a higher current average.",
                "Kyiv",
                5.0,
                1,
                1,
            ),
            (
                203,
                "Inactive Low Average",
                "Closed",
                "Inactive place that must not affect the homepage overall average.",
                "Kyiv",
                1.0,
                50,
                0,
            ),
        ],
    )

    response = app_env["client"].get("/")

    assert response.status_code == 200
    text = visible_text(response.get_data(as_text=True))
    assert "3.5 average rating" in text
    assert "Inactive Low Average" not in text


def test_inactive_places_are_not_browsable_or_ratable(app_env):
    client = app_env["client"]
    db_path = app_env["db_path"]

    home_response = client.get("/")
    assert home_response.status_code == 200
    assert "Hidden Gallery" not in visible_text(home_response.get_data(as_text=True))

    search_response = client.get("/?q=Hidden")
    assert search_response.status_code == 200
    assert "Hidden Gallery" not in visible_text(search_response.get_data(as_text=True))

    before = db_row(db_path, 5)
    get_response = client.get("/place/5")
    assert get_response.status_code == 404
    post_response = client.post("/place/5", data={"rating": "5"})
    assert post_response.status_code == 404
    after = db_row(db_path, 5)

    assert float(after["rating"]) == pytest.approx(float(before["rating"]))
    assert int(after["rating_count"]) == int(before["rating_count"])
