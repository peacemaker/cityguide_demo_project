import re
import sqlite3

import pytest


@pytest.fixture
def app_module(tmp_path, monkeypatch):
    import app as application

    db_path = tmp_path / "cityguide-test.db"
    monkeypatch.setattr(application, "DB_PATH", db_path)
    application.init_db()
    application.app.config.update(TESTING=True)
    return application, db_path


@pytest.fixture
def client(app_module):
    application, _ = app_module
    with application.app.test_client() as test_client:
        yield test_client


def reviews_for(db_path, place_id):
    with sqlite3.connect(db_path) as conn:
        return conn.execute(
            "SELECT text FROM reviews WHERE place_id = ? ORDER BY id", (place_id,)
        ).fetchall()


def displayed_place_rating(response):
    match = re.search(rb'<div class="rating big">\xe2\x98\x85 ([0-9]+\.[0-9])</div>', response.data)
    assert match, "The details page must display its existing numeric place rating."
    return match.group(1)


def displayed_homepage_average(response):
    match = re.search(
        rb'<div class="stat"><strong>([0-9]+\.[0-9])</strong><span>average rating</span></div>',
        response.data,
    )
    assert match, "The homepage must display its existing average rating."
    return match.group(1)


def test_active_place_details_renders_review_form(client):
    """AC-01: an active place provides a place-specific written-review control."""
    response = client.get("/place/1")

    assert response.status_code == 200
    assert b'<form class="review-form" method="post" action="/place/1">' in response.data
    assert b'<label for="review">' in response.data
    assert b'<textarea id="review" name="review"' in response.data
    assert b'<button type="submit">Submit review</button>' in response.data


def test_nonempty_review_submission_persists_after_later_request(client, app_module):
    """AC-02/AC-03: text submitted for an active place is stored and later readable."""
    _, db_path = app_module
    review_text = "The shaded benches made this a relaxing stop."

    submission = client.post("/place/1", data={"review": review_text})

    assert submission.status_code == 302
    assert submission.headers["Location"].endswith("/place/1")
    assert reviews_for(db_path, 1) == [(review_text,)]

    later_visit = client.get("/place/1")
    assert later_visit.status_code == 200
    assert review_text.encode() in later_visit.data


def test_whitespace_only_review_is_rejected_without_persistence(client, app_module):
    """AC-02: whitespace alone is not a written review and creates no record."""
    _, db_path = app_module

    response = client.post("/place/1", data={"review": " \n\t "})

    assert 400 <= response.status_code < 500
    assert b"Please enter a review" in response.data
    assert reviews_for(db_path, 1) == []


def test_review_is_visible_only_on_its_submitted_place(client):
    """AC-04: a review is displayed for its own place, never another active place."""
    review_text = "Only Old Town Square has this particular visitor comment."
    submission = client.post("/place/1", data={"review": review_text})
    assert submission.status_code == 302

    submitted_place = client.get("/place/1")
    other_place = client.get("/place/2")

    assert review_text.encode() in submitted_place.data
    # The details page has no query echo, so checking the other page body proves isolation.
    assert review_text.encode() not in other_place.data


def test_inactive_place_post_does_not_create_review(client, app_module):
    """AC-02 boundary: reviews can be submitted only for active places."""
    _, db_path = app_module
    review_text = "This must not be accepted for an inactive place."

    response = client.post("/place/5", data={"review": review_text})

    assert response.status_code == 404
    assert reviews_for(db_path, 5) == []


def test_review_submission_does_not_change_numeric_ratings(client, app_module):
    """AC-05: written reviews remain independent of place and homepage ratings."""
    _, db_path = app_module
    before_place = client.get("/place/1")
    before_homepage = client.get("/")
    before_place_rating = displayed_place_rating(before_place)
    before_average = displayed_homepage_average(before_homepage)
    with sqlite3.connect(db_path) as conn:
        ratings_before = conn.execute("SELECT id, rating FROM places ORDER BY id").fetchall()

    submission = client.post(
        "/place/1", data={"review": "A written review with no visitor-supplied rating."}
    )
    assert submission.status_code == 302

    after_place = client.get("/place/1")
    after_homepage = client.get("/")
    with sqlite3.connect(db_path) as conn:
        ratings_after = conn.execute("SELECT id, rating FROM places ORDER BY id").fetchall()

    assert displayed_place_rating(after_place) == before_place_rating
    assert displayed_homepage_average(after_homepage) == before_average
    assert ratings_after == ratings_before
