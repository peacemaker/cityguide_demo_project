import sqlite3
from pathlib import Path

import pytest

# Starter tests. The hidden bugs are intentionally not covered yet.


@pytest.fixture
def application(tmp_path, monkeypatch):
    import app as application

    db = tmp_path / "test.db"
    monkeypatch.setattr(application, "DB_PATH", db)
    application.init_db()

    application.app.config["TESTING"] = True
    yield application


@pytest.fixture
def client(application):
    with application.app.test_client() as client:
        yield client


def _html(response):
    return response.get_data(as_text=True)


def _submit_review(client, place_id, review_text, follow_redirects=True):
    return client.post(
        f"/place/{place_id}/reviews",
        data={"review_text": review_text},
        follow_redirects=follow_redirects,
    )


def _stored_review_texts(application, place_id):
    conn = sqlite3.connect(application.DB_PATH)
    try:
        rows = conn.execute(
            "SELECT review_text FROM reviews WHERE place_id = ? ORDER BY id",
            (place_id,),
        ).fetchall()
    finally:
        conn.close()
    return [row[0] for row in rows]


def _place_rating(application, place_id):
    conn = sqlite3.connect(application.DB_PATH)
    try:
        return conn.execute(
            "SELECT rating FROM places WHERE id = ?",
            (place_id,),
        ).fetchone()[0]
    finally:
        conn.close()


def _place_count(application):
    conn = sqlite3.connect(application.DB_PATH)
    try:
        return conn.execute("SELECT COUNT(*) FROM places").fetchone()[0]
    finally:
        conn.close()


def test_homepage(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Old Town Square" in response.data


def test_place_details(client):
    response = client.get("/place/1")
    assert response.status_code == 200
    assert b"Old Town Square" in response.data


def test_place_details_shows_review_form_for_unauthenticated_visitor(client):
    response = client.get("/place/1")

    assert response.status_code == 200
    page = _html(response)
    assert "Old Town Square" in page
    assert "<form" in page
    assert 'method="post"' in page.lower()
    assert 'action="/place/1/reviews"' in page
    assert "<textarea" in page
    assert 'name="review_text"' in page
    assert "required" in page
    assert "Submit review" in page


def test_submit_review_persists_and_displays_after_reload(client, application):
    review_text = (
        "We visited after lunch and the square was full of music. "
        "The cafés nearby made it a relaxing stop for our family."
    )

    submit_response = _submit_review(client, 1, review_text)

    assert submit_response.status_code == 200
    assert review_text in _html(submit_response)
    assert review_text in _stored_review_texts(application, 1)

    reload_response = client.get("/place/1")
    assert reload_response.status_code == 200
    assert review_text in _html(reload_response)


def test_reviews_are_visible_to_separate_client_session(client, application):
    review_text = "Separate visitor should still be able to read this Old Town Square review."
    response = _submit_review(client, 1, review_text)
    assert response.status_code == 200

    with application.app.test_client() as other_visitor:
        other_response = other_visitor.get("/place/1")

    assert other_response.status_code == 200
    assert review_text in _html(other_response)


def test_reviews_are_isolated_by_place(client):
    old_town_review = "Old Town Square isolation review: watch the evening street performers."
    park_review = "Riverside Park isolation review: the walking paths were peaceful."

    assert _submit_review(client, 1, old_town_review).status_code == 200
    assert _submit_review(client, 2, park_review).status_code == 200

    old_town_page = _html(client.get("/place/1"))
    park_page = _html(client.get("/place/2"))

    assert old_town_review in old_town_page
    assert park_review not in old_town_page
    assert park_review in park_page
    assert old_town_review not in park_page


def test_empty_review_submission_is_rejected(client, application):
    whitespace_only_review = "   \n\t   "

    response = _submit_review(client, 1, whitespace_only_review)

    assert response.status_code in {200, 400}
    assert "required" in _html(response).lower()
    assert _stored_review_texts(application, 1) == []

    reload_response = client.get("/place/1")
    assert reload_response.status_code == 200
    assert "No reviews yet" in _html(reload_response)


def test_review_submission_rejects_inactive_or_nonexistent_places(client, application):
    place_count_before = _place_count(application)

    inactive_response = _submit_review(
        client,
        5,
        "This inactive gallery should not accept a visitor review.",
        follow_redirects=False,
    )
    nonexistent_response = _submit_review(
        client,
        999,
        "This nonexistent place should not accept a visitor review.",
        follow_redirects=False,
    )

    assert inactive_response.status_code in {404, 410}
    assert nonexistent_response.status_code == 404
    assert _stored_review_texts(application, 5) == []
    assert _stored_review_texts(application, 999) == []
    assert _place_count(application) == place_count_before
    assert client.get("/place/5").status_code == 404
    assert client.get("/place/999").status_code == 404


def test_review_text_is_escaped_and_unicode_is_preserved(client):
    review_text = "Café visit — Привіт! <script>alert(1)</script> & <b>bold</b>"

    response = _submit_review(client, 1, review_text)

    assert response.status_code == 200
    page = _html(response)
    assert "Café visit — Привіт!" in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "&lt;b&gt;bold&lt;/b&gt;" in page
    assert "&amp;" in page
    assert "<script>alert(1)</script>" not in page
    assert "<b>bold</b>" not in page


def test_multiple_reviews_for_same_place_are_displayed(client):
    first_review = "First Old Town Square review: arrive early to enjoy the architecture."
    second_review = "Second Old Town Square review: sunset photos from the square were lovely."

    assert _submit_review(client, 1, first_review).status_code == 200
    assert _submit_review(client, 1, second_review).status_code == 200

    page = _html(client.get("/place/1"))
    assert first_review in page
    assert second_review in page


def test_place_discovery_search_and_details_still_show_existing_fields(client):
    homepage = _html(client.get("/"))
    assert "Old Town Square" in homepage
    assert "Historic" in homepage
    assert "A lively historic square with cafés and beautiful architecture." in homepage
    assert "Kyiv" in homepage
    assert "★ 4.8" in homepage
    assert "Riverside Park" in homepage

    search_page = _html(client.get("/?q=Science"))
    assert "Science Museum" in search_page
    assert "Museum" in search_page
    assert "Interactive exhibitions covering science and technology." in search_page
    assert "★ 4.7" in search_page
    assert "Old Town Square" not in search_page

    detail_page = _html(client.get("/place/1"))
    assert "Old Town Square" in detail_page
    assert "Historic" in detail_page
    assert "A lively historic square with cafés and beautiful architecture." in detail_page
    assert "Kyiv" in detail_page
    assert "Open for discovery" in detail_page
    assert "★ 4.8" in detail_page
    assert "Back to places" in detail_page


def test_submitting_text_review_does_not_change_numeric_place_rating(client, application):
    rating_before = _place_rating(application, 1)
    before_page = _html(client.get("/place/1"))
    assert "★ 4.8" in before_page

    response = _submit_review(
        client,
        1,
        "Text-only review: the existing numeric place rating should not be recalculated.",
    )

    assert response.status_code == 200
    assert _place_rating(application, 1) == rating_before
    after_page = _html(client.get("/place/1"))
    assert "★ 4.8" in after_page
