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
    try:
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
                rating_total REAL,
                rating_count INTEGER
            );
            '''
        )

        # Existing installations have the original places table, so add the
        # aggregate columns before initializing their retained rating values.
        columns = {column["name"] for column in conn.execute("PRAGMA table_info(places)")}
        if "rating_total" not in columns:
            conn.execute("ALTER TABLE places ADD COLUMN rating_total REAL")
        if "rating_count" not in columns:
            conn.execute("ALTER TABLE places ADD COLUMN rating_count INTEGER")

        conn.executemany(
            '''
            INSERT OR IGNORE INTO places
                (id, name, category, description, city, rating, active)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ''',
            [
                (1, "Old Town Square", "Historic", "A lively historic square with cafés and beautiful architecture.", "Kyiv", 4.8, 1),
                (2, "Riverside Park", "Nature", "A quiet green area for walking, cycling, and relaxing.", "Kyiv", 4.5, 1),
                (3, "Science Museum", "Museum", "Interactive exhibitions covering science and technology.", "Kyiv", 4.7, 1),
                (4, "Central Market", "Food", "A traditional market with local food and small vendors.", "Kyiv", 4.2, 1),
                (5, "Hidden Gallery", "Art", "A small contemporary art gallery with rotating exhibitions.", "Kyiv", 4.6, 0),
            ],
        )

        # A legacy rating is one initial contribution. The NULL checks make
        # this migration safe to run repeatedly without overwriting ratings
        # accepted after the migration.
        conn.execute(
            "UPDATE places SET rating_total = rating WHERE rating_total IS NULL"
        )
        conn.execute(
            "UPDATE places SET rating_count = 1 WHERE rating_count IS NULL"
        )
        conn.commit()
    finally:
        conn.close()


@app.route("/")
def index():
    query = request.args.get("q", "").strip()

    conn = get_db()
    try:
        if query:
            places = conn.execute(
                "SELECT * FROM places WHERE active = 1 AND name LIKE ? ORDER BY rating DESC",
                (f"%{query}%",),
            ).fetchall()
        else:
            places = conn.execute(
                "SELECT * FROM places WHERE active = 1 ORDER BY rating DESC"
            ).fetchall()

        statistics = conn.execute(
            "SELECT COUNT(*) AS total_places, AVG(rating) AS average_rating "
            "FROM places WHERE active = 1"
        ).fetchone()
    finally:
        conn.close()

    return render_template(
        "index.html",
        places=places,
        query=query,
        total_places=statistics["total_places"],
        average_rating=round(statistics["average_rating"] or 0, 1),
    )


@app.route("/place/<int:place_id>")
def place_details(place_id):
    conn = get_db()
    try:
        place = conn.execute(
            "SELECT * FROM places WHERE id = ? AND active = 1",
            (place_id,),
        ).fetchone()
    finally:
        conn.close()

    if place is None:
        abort(404, description="Place unavailable")
    return render_template("place.html", place=place)


@app.post("/place/<int:place_id>/rate")
def rate_place(place_id):
    submitted_ratings = request.form.getlist("rating")
    if len(submitted_ratings) != 1 or submitted_ratings[0] not in {"1", "2", "3", "4", "5"}:
        abort(400, description="Rating must be a whole number from 1 to 5")

    rating_value = int(submitted_ratings[0])
    conn = get_db()
    try:
        result = conn.execute(
            '''
            UPDATE places
            SET rating_total = rating_total + ?,
                rating_count = rating_count + 1,
                rating = (rating_total + ?) / (rating_count + 1)
            WHERE id = ? AND active = 1
            ''',
            (rating_value, rating_value, place_id),
        )
        if result.rowcount != 1:
            conn.rollback()
            abort(404, description="Place unavailable")
        conn.commit()
    finally:
        conn.close()

    return redirect(url_for("place_details", place_id=place_id))


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
