from pathlib import Path
import sqlite3

from flask import Flask, abort, redirect, render_template, request, url_for

app = Flask(__name__)
DB_PATH = Path("/app/data/cityguide.db") if Path("/app/data").exists() else Path(__file__).with_name("cityguide.db")


RATING_VALIDATION_MESSAGE = "Rating must be a whole number from 1 to 5."


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _places_columns(conn):
    return {row["name"] for row in conn.execute("PRAGMA table_info(places)")}


def _ensure_rating_columns(conn):
    """Add durable rating state to older databases without resetting data."""
    columns = _places_columns(conn)

    if "rating_count" not in columns:
        conn.execute("ALTER TABLE places ADD COLUMN rating_count INTEGER")

    if "rating_total" not in columns:
        conn.execute("ALTER TABLE places ADD COLUMN rating_total REAL")

    conn.execute(
        """
        UPDATE places
        SET
            rating_count = COALESCE(rating_count, 1),
            rating_total = COALESCE(rating_total, rating)
        WHERE rating_count IS NULL OR rating_total IS NULL
        """
    )


def init_db():
    conn = get_db()
    conn.executescript(
        '''
        CREATE TABLE IF NOT EXISTS places (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            description TEXT NOT NULL,
            city TEXT NOT NULL,
            rating REAL NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            rating_count INTEGER NOT NULL DEFAULT 1,
            rating_total REAL
        );
        '''
    )

    _ensure_rating_columns(conn)

    conn.executescript(
        '''
        INSERT OR IGNORE INTO places
            (id, name, category, description, city, rating, active, rating_count, rating_total)
        VALUES
            (1, 'Old Town Square', 'Historic', 'A lively historic square with cafés and beautiful architecture.', 'Kyiv', 4.8, 1, 1, 4.8),
            (2, 'Riverside Park', 'Nature', 'A quiet green area for walking, cycling, and relaxing.', 'Kyiv', 4.5, 1, 1, 4.5),
            (3, 'Science Museum', 'Museum', 'Interactive exhibitions covering science and technology.', 'Kyiv', 4.7, 1, 1, 4.7),
            (4, 'Central Market', 'Food', 'A traditional market with local food and small vendors.', 'Kyiv', 4.2, 1, 1, 4.2),
            (5, 'Hidden Gallery', 'Art', 'A small contemporary art gallery with rotating exhibitions.', 'Kyiv', 4.6, 0, 1, 4.6);
        '''
    )
    conn.commit()
    conn.close()


def _rating_value_from_request():
    raw_rating = request.form.get("rating")

    if raw_rating is None and request.is_json:
        json_body = request.get_json(silent=True) or {}
        raw_rating = json_body.get("rating") if isinstance(json_body, dict) else None

    if raw_rating is None or isinstance(raw_rating, bool):
        abort(400, description=RATING_VALIDATION_MESSAGE)

    if isinstance(raw_rating, int):
        rating = raw_rating
    else:
        raw_rating = str(raw_rating).strip()
        if not raw_rating.isdecimal():
            abort(400, description=RATING_VALIDATION_MESSAGE)
        rating = int(raw_rating)

    if rating < 1 or rating > 5:
        abort(400, description=RATING_VALIDATION_MESSAGE)

    return rating


@app.route("/")
def index():
    query = request.args.get("q", "").strip()

    conn = get_db()

    if query:
        places = conn.execute(
            "SELECT * FROM places WHERE active = 1 AND name LIKE ? ORDER BY rating DESC",
            (f"%{query}%",),
        ).fetchall()
    else:
        places = conn.execute(
            "SELECT * FROM places WHERE active = 1 ORDER BY rating DESC"
        ).fetchall()

    total_places = conn.execute("SELECT COUNT(*) FROM places").fetchone()[0]
    average_rating = conn.execute(
        "SELECT AVG(rating) FROM places WHERE active = 1"
    ).fetchone()[0]

    conn.close()

    return render_template(
        "index.html",
        places=places,
        query=query,
        total_places=total_places,
        average_rating=round(average_rating or 0, 1),
    )


@app.route("/place/<int:place_id>")
def place_details(place_id):
    conn = get_db()
    place = conn.execute(
        "SELECT * FROM places WHERE id = ? AND active = 1",
        (place_id,),
    ).fetchone()
    conn.close()

    if place is None:
        abort(404)

    return render_template("place.html", place=place, rating_recorded=request.args.get("rated") == "1")


@app.route("/place/<int:place_id>/rate", methods=["POST"])
def rate_place(place_id):
    rating = _rating_value_from_request()

    conn = get_db()
    try:
        cursor = conn.execute(
            """
            UPDATE places
            SET
                rating_total = COALESCE(rating_total, rating) + ?,
                rating_count = COALESCE(rating_count, 1) + 1,
                rating = (COALESCE(rating_total, rating) + ?) / (COALESCE(rating_count, 1) + 1)
            WHERE id = ? AND active = 1
            """,
            (rating, rating, place_id),
        )

        if cursor.rowcount == 0:
            conn.rollback()
            abort(404)

        conn.commit()
    finally:
        conn.close()

    return redirect(url_for("place_details", place_id=place_id, rated="1"))


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
