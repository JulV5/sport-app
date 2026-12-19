import sqlite3
from datetime import date, timedelta
from pathlib import Path

from flask import Flask, redirect, render_template, send_from_directory, url_for

# Path database aman untuk deploy (tetap di folder proyek, relatif ke file ini).
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "database.db"

app = Flask(__name__)


def get_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS completions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                completed_date TEXT NOT NULL UNIQUE
            )
            """
        )
        conn.commit()


def get_workout_for_date(d):
    # Rotasi otomatis berdasarkan hari dalam seminggu (Senin=0 ... Minggu=6)
    plans = {
        0: ["20 Squat", "10 Push-up"],  # Senin
        1: ["45 detik Plank"],          # Selasa
        2: ["30 Jumping Jack"],         # Rabu
        3: ["20 Lunges"],               # Kamis
        4: ["20 Sit-up"],               # Jumat
        5: ["15 Burpee"],               # Sabtu
        6: ["5 menit Stretching"],      # Minggu
    }
    return plans.get(d.weekday(), ["20 Squat", "10 Push-up"])


def get_completed_dates(conn):
    rows = conn.execute(
        "SELECT completed_date FROM completions ORDER BY completed_date DESC"
    ).fetchall()
    return [row["completed_date"] for row in rows]


def calculate_streak(completed_dates, today_str):
    # Streak counts consecutive completed days ending today or yesterday.
    completed = set(completed_dates)
    today = date.fromisoformat(today_str)

    if today_str in completed:
        current = today
    elif (today - timedelta(days=1)).isoformat() in completed:
        current = today - timedelta(days=1)
    else:
        return 0

    streak = 0
    while current.isoformat() in completed:
        streak += 1
        current -= timedelta(days=1)
    return streak


def get_last_7_days(today_str, completed_set):
    today = date.fromisoformat(today_str)
    day_names = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"]
    days = []
    for offset in range(6, -1, -1):
        d = today - timedelta(days=offset)
        ds = d.isoformat()
        days.append(
            {
                "date": ds,
                "label": day_names[d.weekday()],
                "day_num": d.day,
                "is_today": ds == today_str,
                "done": ds in completed_set,
            }
        )
    return days


@app.route("/")
def index():
    today = date.today()
    today_str = today.isoformat()
    with get_db() as conn:
        completed_dates = get_completed_dates(conn)
        total_completions = len(completed_dates)
        completed_set = set(completed_dates)
        done_today = today_str in completed_set

    streak = calculate_streak(completed_dates, today_str)
    total_xp = total_completions * 10
    workout = get_workout_for_date(today)
    history_days = get_last_7_days(today_str, completed_set)

    return render_template(
        "index.html",
        today=today_str,
        workout=workout,
        done_today=done_today,
        streak=streak,
        total_xp=total_xp,
        history_days=history_days,
    )


@app.post("/complete")
def complete():
    today_str = date.today().isoformat()
    with get_db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO completions (completed_date) VALUES (?)",
            (today_str,),
        )
        conn.commit()
    return redirect(url_for("index"))


@app.route("/sw.js")
def service_worker():
    # Served from root scope so the service worker can control the whole app.
    response = send_from_directory(app.static_folder, "sw.js")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


init_db()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
