import re
import sqlite3
from html.parser import HTMLParser
from urllib.parse import urlparse

import pytest


class _ReviewFormParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []
        self._current_form = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self._current_form = {
                "attrs": attrs,
                "textareas": [],
                "inputs": [],
                "buttons": [],
            }
        elif self._current_form is not None:
            if tag == "textarea":
                self._current_form["textareas"].append(attrs)
            elif tag == "input":
                self._current_form["inputs"].append(attrs)
            elif tag == "button":
                self._current_form["buttons"].append(attrs)

    def handle_endtag(self, tag):
        if tag == "form" and self._current_form is not None:
            self.forms.append(self._current_form)
            self._current_form = None


class _VisibleTextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        if data.strip():
            self.parts.append(data.strip())

    @property
    def text(self):
        return " ".join(self.parts)


@pytest.fixture
def review_app(tmp_path, monkeypatch):
    import app as application

    db = tmp_path / "test.db"
    monkeypatch.setattr(application, "DB_PATH", db)
    application.init_db()
    application.app.config["TESTING"] = True
    yield application


def _visible_text(html):
    parser = _VisibleTextParser()
    parser.feed(html)
    return parser.text


def _review_form(client, place_id):
    response = client.get(f"/place/{place_id}")
    assert response.status_code == 200

    parser = _ReviewFormParser()
    parser.feed(response.get_data(as_text=True))

    for form in parser.forms:
        method = form["attrs"].get("method", "get").lower()
        named_textareas = [
            textarea for textarea in form["textareas"] if textarea.get("name")
        ]
        if method == "post" and named_textareas:
            return response, form, named_textareas[0]

    raise AssertionError(
        f"No POST review form with a named textarea was found on /place/{place_id}"
    )


def _action_path(action, default_path):
    if not action:
        return default_path
    parsed = urlparse(action)
    path = parsed.path or default_path
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return path


def _payload_for_form(form, textarea_name, content, place_id=None):
    data = {}
    for input_attrs in form["inputs"]:
        name = input_attrs.get("name")
        if not name:
            continue
        input_type = input_attrs.get("type", "text").lower()
        if input_type in {"submit", "button", "reset", "file"}:
            continue
        value = input_attrs.get("value", "")
        if place_id is not None and (
            name in {"place_id", "place"} or (input_type == "hidden" and value == "1")
        ):
            value = str(place_id)
        data[name] = value
    data[textarea_name] = content
    return data


def _form_has_place_field(form):
    return any(
        input_attrs.get("name") in {"place_id", "place"}
        or (
            input_attrs.get("type", "").lower() == "hidden"
            and input_attrs.get("value") == "1"
        )
        for input_attrs in form["inputs"]
    )


def _post_review(client, place_id, content, follow_redirects=False):
    _, form, textarea = _review_form(client, place_id)
    action = _action_path(form["attrs"].get("action"), f"/place/{place_id}")
    data = _payload_for_form(form, textarea["name"], content)
    return client.post(action, data=data, follow_redirects=follow_redirects)


def _post_review_to_unavailable_place(client, unavailable_place_id, content):
    _, form, textarea = _review_form(client, 1)
    action = _action_path(form["attrs"].get("action"), "/place/1/reviews")
    rewritten_action = re.sub(
        r"(?<=/place/)1(?=(?:/|$))", str(unavailable_place_id), action, count=1
    )
    target = rewritten_action
    if rewritten_action == action and not _form_has_place_field(form):
        target = f"/place/{unavailable_place_id}/reviews"
    data = _payload_for_form(
        form, textarea["name"], content, place_id=unavailable_place_id
    )
    return client.post(target, data=data, follow_redirects=False)


def _db_rows(application, sql, params=()):
    conn = sqlite3.connect(application.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _single_db_value(application, sql, params=()):
    rows = _db_rows(application, sql, params)
    assert rows, f"Expected a database row for query: {sql}"
    return rows[0][0]


def _assert_submission_succeeded(response):
    assert response.status_code in {200, 201, 204, 302, 303}


def _assert_unavailable_response(response):
    if response.status_code in {404, 410}:
        return
    body = response.get_data(as_text=True).lower()
    assert response.status_code in {400, 403}
    assert any(
        phrase in body
        for phrase in ("not found", "unavailable", "not available", "inactive")
    )


def _extract_average_rating(html):
    match = re.search(
        r"([0-9]+(?:\.[0-9]+)?)\s+average rating", _visible_text(html), re.I
    )
    assert match, "Homepage average rating statistic should remain visible"
    return match.group(1)


def _extract_first_star_rating(html):
    match = re.search(r"★\s*([0-9]+(?:\.[0-9]+)?)", _visible_text(html))
    assert match, "Place detail numeric/star rating should remain visible"
    return match.group(1)


def test_active_place_detail_shows_review_form(review_app):
    with review_app.app.test_client() as client:
        response, form, textarea = _review_form(client, 1)

    body = response.get_data(as_text=True)
    assert "Old Town Square" in body
    assert form["attrs"].get("method", "").lower() == "post"
    assert textarea.get("name")
    assert "review" in body.lower()
    assert form["buttons"] or any(
        input_attrs.get("type", "").lower() == "submit"
        for input_attrs in form["inputs"]
    )


def test_anonymous_review_submission_persists_for_other_visitors(review_app):
    review_text = "Loved the evening musicians near the fountain."

    with review_app.app.test_client() as first_visitor:
        response = _post_review(first_visitor, 1, review_text)
        _assert_submission_succeeded(response)

    persisted = _db_rows(
        review_app,
        "SELECT place_id, content FROM reviews WHERE place_id = ? AND content = ?",
        (1, review_text),
    )
    assert len(persisted) == 1

    with review_app.app.test_client() as second_visitor:
        response = second_visitor.get("/place/1")

    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert review_text in body


def test_reviews_are_scoped_to_places_and_multiple_reviews_are_listed(review_app):
    first_place_first_review = "Great square for people watching at sunset."
    first_place_second_review = "The architecture made this stop memorable."
    second_place_review = "Riverside paths were calm and shaded."

    with review_app.app.test_client() as client:
        _assert_submission_succeeded(_post_review(client, 1, first_place_first_review))
        _assert_submission_succeeded(_post_review(client, 1, first_place_second_review))
        _assert_submission_succeeded(_post_review(client, 2, second_place_review))

        place_one = client.get("/place/1").get_data(as_text=True)
        place_two = client.get("/place/2").get_data(as_text=True)

    assert first_place_first_review in place_one
    assert first_place_second_review in place_one
    assert second_place_review not in place_one

    assert second_place_review in place_two
    assert first_place_first_review not in place_two
    assert first_place_second_review not in place_two

    place_one_reviews = _db_rows(
        review_app, "SELECT content FROM reviews WHERE place_id = ?", (1,)
    )
    assert {row["content"] for row in place_one_reviews} == {
        first_place_first_review,
        first_place_second_review,
    }


def test_blank_and_whitespace_reviews_are_rejected(review_app):
    with review_app.app.test_client() as client:
        blank_response = _post_review(client, 1, "")
        whitespace_response = _post_review(client, 1, "   \n\t  ")

        for response in (blank_response, whitespace_response):
            body = response.get_data(as_text=True).lower()
            is_rejected_status = response.status_code in {400, 422}
            is_prompted_on_page = response.status_code == 200 and any(
                phrase in body
                for phrase in ("enter", "provide", "required", "blank", "empty")
            )
            assert is_rejected_status or is_prompted_on_page

        page_after_invalid_submissions = client.get("/place/1").get_data(as_text=True)

    assert _single_db_value(review_app, "SELECT COUNT(*) FROM reviews") == 0
    assert "   \n\t  " not in page_after_invalid_submissions


def test_review_html_is_escaped_as_text(review_app):
    review_text = '<script>alert("cityguide")</script><b>bold</b>& useful <i>tag</i>'

    with review_app.app.test_client() as client:
        _assert_submission_succeeded(_post_review(client, 1, review_text))
        response = client.get("/place/1")

    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "<script>" not in body
    assert "</script>" not in body
    assert "<b>bold</b>" not in body
    assert "<i>tag</i>" not in body
    assert "&lt;script&gt;" in body
    assert "alert" in body
    assert "&lt;/script&gt;" in body
    assert "&lt;b&gt;bold&lt;/b&gt;" in body
    assert "&amp; useful" in body
    assert "&lt;i&gt;tag&lt;/i&gt;" in body


def test_reviews_cannot_be_submitted_for_missing_or_inactive_places(review_app):
    missing_place_review = "This review targets a place that does not exist."
    inactive_place_review = "This review targets the inactive gallery."

    with review_app.app.test_client() as client:
        missing_response = _post_review_to_unavailable_place(
            client, 999999, missing_place_review
        )
        inactive_response = _post_review_to_unavailable_place(
            client, 5, inactive_place_review
        )

    _assert_unavailable_response(missing_response)
    _assert_unavailable_response(inactive_response)

    assert _single_db_value(
        review_app,
        "SELECT COUNT(*) FROM reviews WHERE place_id IN (?, ?)",
        (999999, 5),
    ) == 0
    assert _single_db_value(
        review_app,
        "SELECT COUNT(*) FROM reviews WHERE content IN (?, ?)",
        (missing_place_review, inactive_place_review),
    ) == 0


def test_written_reviews_do_not_change_existing_ratings_or_homepage_stats(review_app):
    with review_app.app.test_client() as client:
        home_before = client.get("/").get_data(as_text=True)
        detail_before = client.get("/place/1").get_data(as_text=True)
        displayed_average_before = _extract_average_rating(home_before)
        displayed_place_rating_before = _extract_first_star_rating(detail_before)
        stored_rating_before = _single_db_value(
            review_app, "SELECT rating FROM places WHERE id = ?", (1,)
        )

        _assert_submission_succeeded(
            _post_review(client, 1, "Helpful written review without any numeric score.")
        )
        _assert_submission_succeeded(
            _post_review(client, 1, "Another text-only visitor impression.")
        )

        home_after = client.get("/").get_data(as_text=True)
        detail_after = client.get("/place/1").get_data(as_text=True)

    stored_rating_after = _single_db_value(
        review_app, "SELECT rating FROM places WHERE id = ?", (1,)
    )

    assert stored_rating_after == stored_rating_before
    assert _extract_first_star_rating(detail_after) == displayed_place_rating_before
    assert _extract_average_rating(home_after) == displayed_average_before


def test_existing_browsing_search_and_place_detail_still_work(review_app):
    with review_app.app.test_client() as client:
        homepage = client.get("/")
        search = client.get("/", query_string={"q": "Science"})
        detail = client.get("/place/3")

    homepage_body = homepage.get_data(as_text=True)
    search_body = search.get_data(as_text=True)
    detail_body = detail.get_data(as_text=True)

    assert homepage.status_code == 200
    assert "Old Town Square" in homepage_body
    assert "Riverside Park" in homepage_body
    assert "Details" in homepage_body
    assert "average rating" in homepage_body

    assert search.status_code == 200
    assert "Science Museum" in search_body
    assert "Interactive exhibitions covering science and technology." in search_body

    assert detail.status_code == 200
    assert "Science Museum" in detail_body
    assert "Interactive exhibitions covering science and technology." in detail_body
    assert "★ 4.7" in _visible_text(detail_body)
    assert "review" in detail_body.lower()
