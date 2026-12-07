import re
import sqlite3

import pytest


ACTIVE_PLACES = {
    1: {
        "name": "Old Town Square",
        "category": "Historic",
        "description": "A lively historic square with cafés and beautiful architecture.",
        "city": "Kyiv",
        "rating": "4.8",
    },
    2: {
        "name": "Riverside Park",
        "category": "Nature",
        "description": "A quiet green area for walking, cycling, and relaxing.",
        "city": "Kyiv",
        "rating": "4.5",
    },
    3: {
        "name": "Science Museum",
        "category": "Museum",
        "description": "Interactive exhibitions covering science and technology.",
        "city": "Kyiv",
        "rating": "4.7",
    },
    4: {
        "name": "Central Market",
        "category": "Food",
        "description": "A traditional market with local food and small vendors.",
        "city": "Kyiv",
        "rating": "4.2",
    },
}

RATING_ORDERED_PLACE_NAMES = [
    "Old Town Square",
    "Science Museum",
    "Riverside Park",
    "Central Market",
]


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
    with app_module.app.test_client() as client:
        yield client


def response_text(response):
    return response.get_data(as_text=True)


def assert_contains_place_details(body, place):
    assert place["name"] in body
    assert place["category"] in body
    assert place["description"] in body
    assert place["city"] in body
    assert place["rating"] in body


def assert_review_form_for_place(body, place_id):
    assert re.search(r"<textarea\b[^>]*\bname=[\"']review_text[\"']", body, re.IGNORECASE)

    form_match = re.search(r"<form\b[^>]*>", body, re.IGNORECASE)
    assert form_match, "place page should contain a review submission form"
    form_tag = form_match.group(0)
    assert re.search(r"\bmethod=[\"']post[\"']", form_tag, re.IGNORECASE)

    action_match = re.search(r"\baction=[\"']([^\"']+)[\"']", form_tag, re.IGNORECASE)
    if action_match:
        assert f"/place/{place_id}" in action_match.group(1)

    assert re.search(r"<button\b[^>]*>.*submit", body, re.IGNORECASE | re.DOTALL) or re.search(
        r"<input\b[^>]*\btype=[\"']submit[\"']", body, re.IGNORECASE
    )


def review_rows(db_path, place_id=None):
    with sqlite3.connect(db_path) as conn:
        if place_id is None:
            return conn.execute(
                "SELECT place_id, review_text FROM reviews ORDER BY id"
            ).fetchall()
        return conn.execute(
            "SELECT place_id, review_text FROM reviews WHERE place_id = ? ORDER BY id",
            (place_id,),
        ).fetchall()


def place_ratings(db_path):
    with sqlite3.connect(db_path) as conn:
        return dict(conn.execute("SELECT id, rating FROM places ORDER BY id").fetchall())


def assert_homepage_rating_order(body):
    positions = [body.index(name) for name in RATING_ORDERED_PLACE_NAMES]
    assert positions == sorted(positions)


def submit_review(client, place_id, text, follow_redirects=True):
    return client.post(
        f"/place/{place_id}",
        data={"review_text": text},
        follow_redirects=follow_redirects,
    )


def test_active_place_detail_shows_review_form_and_empty_reviews_state(client, app_module):
    response = client.get("/place/1")

    assert response.status_code == 200
    assert review_rows(app_module.DB_PATH, place_id=1) == []
    body = response_text(response)
    assert_contains_place_details(body, ACTIVE_PLACES[1])
    assert_review_form_for_place(body, 1)
    assert "no reviews" in body.lower() or "be the first" in body.lower()


def test_submit_review_for_active_place_is_visible_to_other_client(app_module):
    review_text = "AC02-AC03 visitor review: beautiful square and friendly cafés."

    with app_module.app.test_client() as submitting_visitor:
        response = submit_review(submitting_visitor, 1, review_text)
        assert response.status_code == 200
        body = response_text(response)
        assert "Old Town Square" in body
        assert review_text in body

    with app_module.app.test_client() as other_visitor:
        response = other_visitor.get("/place/1")
        assert response.status_code == 200
        body = response_text(response)
        assert review_text in body
        assert "Old Town Square" in body


def test_reviews_are_displayed_only_on_their_place(client):
    old_town_review = "AC04 review only for Old Town Square."
    riverside_review = "AC04 review only for Riverside Park."

    assert submit_review(client, 1, old_town_review).status_code == 200
    assert submit_review(client, 2, riverside_review).status_code == 200

    old_town_page = response_text(client.get("/place/1"))
    riverside_page = response_text(client.get("/place/2"))

    assert old_town_review in old_town_page
    assert riverside_review not in old_town_page
    assert riverside_review in riverside_page
    assert old_town_review not in riverside_page


def test_blank_and_whitespace_reviews_are_rejected(client, app_module):
    for submitted_text in ("", "   \n\t  "):
        response = submit_review(client, 1, submitted_text)
        assert response.status_code == 200
        body = response_text(response)
        assert "Old Town Square" in body
        assert "review" in body.lower()
        assert "required" in body.lower()
        assert review_rows(app_module.DB_PATH, place_id=1) == []


def test_review_text_is_escaped_when_displayed(client):
    malicious_text = "<script>alert('cityguide-xss')</script><b>bold</b> & stay text"

    response = submit_review(client, 1, malicious_text)

    assert response.status_code == 200
    body = response_text(response)
    assert malicious_text not in body
    assert "<b>bold</b>" not in body
    assert "&lt;script&gt;alert" in body
    assert "cityguide-xss" in body
    assert "&lt;/script&gt;" in body
    assert "&lt;b&gt;bold&lt;/b&gt;" in body
    assert "&amp; stay text" in body


def test_review_submission_preserves_rating_values_and_rating_order(client, app_module):
    before_home = response_text(client.get("/"))
    before_detail = response_text(client.get("/place/4"))
    before_db_ratings = place_ratings(app_module.DB_PATH)

    assert_homepage_rating_order(before_home)
    assert_contains_place_details(before_detail, ACTIVE_PLACES[4])

    assert submit_review(client, 4, "AC08 first written review for Central Market.").status_code == 200
    assert submit_review(client, 4, "AC08 second written review for Central Market.").status_code == 200

    after_home = response_text(client.get("/"))
    after_detail = response_text(client.get("/place/4"))
    after_db_ratings = place_ratings(app_module.DB_PATH)

    assert after_db_ratings == before_db_ratings
    assert_homepage_rating_order(after_home)
    assert before_home.index("Central Market") > before_home.index("Riverside Park")
    assert after_home.index("Central Market") > after_home.index("Riverside Park")
    assert_contains_place_details(after_detail, ACTIVE_PLACES[4])
    assert "★ 4.2" in before_detail
    assert "★ 4.2" in after_detail


def test_review_submissions_for_nonexistent_and_inactive_places_are_rejected(client, app_module):
    nonexistent_review = "AC09 review for no such place must not be stored."
    inactive_review = "AC09 review for inactive Hidden Gallery must not be stored."

    nonexistent_response = submit_review(client, 999999, nonexistent_review, follow_redirects=False)
    inactive_get_response = client.get("/place/5")
    inactive_post_response = submit_review(client, 5, inactive_review, follow_redirects=False)

    assert nonexistent_response.status_code == 404
    assert inactive_get_response.status_code == 404
    assert inactive_review not in response_text(inactive_get_response)
    assert inactive_post_response.status_code == 404
    assert review_rows(app_module.DB_PATH, place_id=999999) == []
    assert review_rows(app_module.DB_PATH, place_id=5) == []

    homepage = response_text(client.get("/"))
    assert "Hidden Gallery" not in homepage


def test_discovery_workflows_continue_after_reviews_are_added(client):
    assert submit_review(client, 1, "AC10 discovery should still show Old Town.").status_code == 200
    assert submit_review(client, 3, "AC10 discovery should still show Science Museum.").status_code == 200

    homepage_response = client.get("/")
    assert homepage_response.status_code == 200
    homepage = response_text(homepage_response)
    assert_homepage_rating_order(homepage)
    for place_id, place in ACTIVE_PLACES.items():
        assert_contains_place_details(homepage, place)
        assert f"/place/{place_id}" in homepage

    search_response = client.get("/", query_string={"q": "Riverside"})
    assert search_response.status_code == 200
    search_page = response_text(search_response)
    assert "Riverside Park" in search_page
    assert "A quiet green area for walking, cycling, and relaxing." in search_page
    assert "/place/2" in search_page

    detail_response = client.get("/place/2")
    assert detail_response.status_code == 200
    detail_page = response_text(detail_response)
    assert_contains_place_details(detail_page, ACTIVE_PLACES[2])
    assert_review_form_for_place(detail_page, 2)
