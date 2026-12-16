from flask import Flask, render_template, request, abort, redirect, url_for
import sqlite3
from pathlib import Path

app = Flask(__name__)
DB_PATH = Path("/app/data/cityguide.db") if Path("/app/data").exists() else Path(__file__).with_name("cityguide.db")


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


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
            active INTEGER NOT NULL DEFAULT 1
        );

        INSERT OR IGNORE INTO places
            (id, name, category, description, city, rating, active)
        VALUES
            (1, 'Old Town Square', 'Historic', 'A lively historic square with cafés and beautiful architecture.', 'Kyiv', 4.8, 1),
            (2, 'Riverside Park', 'Nature', 'A quiet green area for walking, cycling, and relaxing.', 'Kyiv', 4.5, 1),
            (3, 'Science Museum', 'Museum', 'Interactive exhibitions covering science and technology.', 'Kyiv', 4.7, 1),
            (4, 'Central Market', 'Food', 'A traditional market with local food and small vendors.', 'Kyiv', 4.2, 1),
            (5, 'Hidden Gallery', 'Art', 'A small contemporary art gallery with rotating exhibitions.', 'Kyiv', 4.6, 0);
        '''
    )

    columns = {row["name"] for row in conn.execute("PRAGMA table_info(places)")}
    if "rating_total" not in columns:
        conn.execute("ALTER TABLE places ADD COLUMN rating_total REAL")
    if "rating_count" not in columns:
        conn.execute("ALTER TABLE places ADD COLUMN rating_count INTEGER")

    # A legacy rating represents one original rating, including its decimal value.
    conn.execute(
        "UPDATE places SET rating_total = rating, rating_count = 1 "
        "WHERE rating_total IS NULL OR rating_count IS NULL"
    )
    conn.commit()
    conn.close()


PLACE_SELECT = """
    SELECT places.*, rating_total * 1.0 / rating_count AS current_rating
    FROM places
"""


@app.route("/")
def index():
    query = request.args.get("q", "").strip()
    conn = get_db()

    if query:
        places = conn.execute(
            PLACE_SELECT
            + " WHERE active = 1 AND name LIKE ? "
            + "ORDER BY current_rating DESC",
            (f"%{query}%",),
        ).fetchall()
    else:
        places = conn.execute(
            PLACE_SELECT + " WHERE active = 1 ORDER BY current_rating DESC"
        ).fetchall()

    total_places = conn.execute(
        "SELECT COUNT(*) FROM places WHERE active = 1"
    ).fetchone()[0]
    average_rating = conn.execute(
        "SELECT AVG(rating_total * 1.0 / rating_count) FROM places WHERE active = 1"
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
        PLACE_SELECT + " WHERE id = ? AND active = 1", (place_id,)
    ).fetchone()
    conn.close()
    if place is None:
        abort(404)
    return render_template("place.html", place=place)


@app.post("/place/<int:place_id>/rate")
def rate_place(place_id):
    value = request.form.get("rating", "")
    try:
        rating = int(value)
    except (TypeError, ValueError):
        abort(400)
    if str(rating) != value or rating not in range(1, 6):
        abort(400)

    conn = get_db()
    cursor = conn.execute(
        """
        UPDATE places
        SET rating_total = rating_total + ?, rating_count = rating_count + 1
        WHERE id = ? AND active = 1
        """,
        (rating, place_id),
    )
    if cursor.rowcount != 1:
        conn.rollback()
        conn.close()
        abort(404)
    conn.commit()
    conn.close()
    return redirect(url_for("place_details", place_id=place_id))


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
