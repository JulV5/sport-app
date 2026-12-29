import json
import os
import sqlite3
import urllib.request
from datetime import date, timedelta
from pathlib import Path

from flask import Flask, redirect, render_template, send_from_directory, url_for

# Path database aman untuk deploy (tetap di folder proyek, relatif ke file ini).
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "database.db"

TURSO_DATABASE_URL = os.environ.get("TURSO_DATABASE_URL", "").strip()
TURSO_AUTH_TOKEN = os.environ.get("TURSO_AUTH_TOKEN", "").strip()

app = Flask(__name__)


class _TursoRow:
    """Baris hasil query yang kompatibel dengan sqlite3.Row (akses nama & indeks kolom)."""

    def __init__(self, cols, values):
        self._cols = list(cols)
        self._values = list(values)
        self._mapping = dict(zip(self._cols, self._values))

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return self._mapping[key]

    def keys(self):
        return self._cols

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __repr__(self):
        return "<_TursoRow " + repr(tuple(zip(self._cols, self._values))) + ">"


class _TursoCursor:
    def __init__(self, rows=None):
        self._rows = list(rows or [])
        self.rowcount = -1

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


class TursoConnection:
    """Adapter SQLite-like untuk Turso via HTTP /v2/pipeline (stdlib, tanpa driver native).

    Mendukung API yang dipakai app.py: execute(sql, params), commit(), dan context manager.
    """

    def __init__(self, url, token, timeout=15):
        base = url
        if base.startswith("libsql://"):
            base = "https://" + base[len("libsql://"):]
        base = base.rstrip("/")
        self.endpoint = base if base.endswith("/v2/pipeline") else base + "/v2/pipeline"
        self.token = token
        self.timeout = timeout
        self.row_factory = None
        self._pending = []

    @staticmethod
    def _encode_arg(value):
        if value is None:
            return {"type": "null"}
        if isinstance(value, bool):
            return {"type": "integer", "value": "1" if value else "0"}
        if isinstance(value, int):
            return {"type": "integer", "value": str(value)}
        if isinstance(value, float):
            return {"type": "float", "value": str(value)}
        return {"type": "text", "value": str(value)}

    @staticmethod
    def _decode_value(cell):
        if not isinstance(cell, dict):
            return cell
        kind = cell.get("type")
        val = cell.get("value")
        if kind == "null":
            return None
        if kind == "integer":
            return int(val)
        if kind == "float":
            return float(val)
        if kind == "blob":
            return val
        return val

    def _pipeline(self, statements):
        # Kirim satu atau beberapa statement sekaligus dalam satu request HTTP.
        requests = [{"type": "execute", "stmt": stmt} for stmt in statements]
        requests.append({"type": "close"})
        payload = json.dumps({"requests": requests}).encode("utf-8")
        req = urllib.request.Request(
            self.endpoint,
            data=payload,
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        results = []
        for item in data.get("results", []):
            if item.get("type") != "ok":
                raise RuntimeError("Turso query error: " + json.dumps(item.get("error")))
            result = item.get("response", {}).get("result", {})
            results.append(result)
        return results

    def execute(self, sql, params=()):
        stmt = {"sql": sql}
        if params:
            stmt["args"] = [self._encode_arg(p) for p in params]
        result = self._pipeline([stmt])[0]
        cols = [c["name"] if isinstance(c, dict) else str(c) for c in result.get("cols", [])]
        rows = []
        for raw in result.get("rows", []):
            values = [self._decode_value(v) for v in raw]
            rows.append(_TursoRow(cols, values) if self.row_factory else values)
        cur = _TursoCursor(rows)
        cur.rowcount = result.get("affected_row_count", -1)
        return cur

    def commit(self):
        # Turso HTTP pipeline berjalan autocommit per request.
        return None

    def rollback(self):
        return None

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commit()
        return False


def get_db():
    """Koneksi Turso bila TURSO_DATABASE_URL & TURSO_AUTH_TOKEN tersedia, selain itu SQLite lokal."""
    if TURSO_DATABASE_URL and TURSO_AUTH_TOKEN:
        conn = TursoConnection(TURSO_DATABASE_URL, TURSO_AUTH_TOKEN)
        conn.row_factory = _TursoRow
        return conn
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
        # Stop PMO: catatan hari bersih / relapse, terpisah dari completions olahraga.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS clean_days (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tanggal DATE NOT NULL UNIQUE,
                status TEXT NOT NULL CHECK(status IN ('clean', 'relapse')),
                catatan TEXT NOT NULL DEFAULT '',
                pemicu TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.commit()


# Setiap level: mapping weekday -> list of (amount, name, duration).
# Setiap hari punya 2-3 olahraga, masing-masing dengan estimasi durasi.
WORKOUT_LEVELS = {
    "Pemula": {
        0: [("10", "Squat", "15 menit"), ("10", "Push-up", "12 menit"), ("5", "Jumping Jack", "8 menit")],
        1: [("25 detik", "Plank", "30 detik"), ("10", "Sit-up", "12 menit")],
        2: [("10", "Jumping Jack", "10 menit"), ("10", "Lunges", "15 menit")],
        3: [("10", "Sit-up", "12 menit"), ("5", "Burpee", "10 menit")],
        4: [("5 menit", "Stretching", "5 menit"), ("25 detik", "Plank", "30 detik")],
        5: [("10", "Lunges", "15 menit"), ("10", "Sit-up", "12 menit")],
        6: [("5 menit", "Stretching", "5 menit"), ("10", "Jumping Jack", "10 menit")],
    },
    "Menengah": {
        0: [("40", "Squat", "30 menit"), ("20", "Push-up", "24 menit"), ("10", "Jumping Jack", "16 menit")],
        1: [("90 detik", "Plank", "60 detik"), ("30", "Sit-up", "24 menit")],
        2: [("60", "Jumping Jack", "20 menit"), ("40", "Lunges", "30 menit")],
        3: [("40", "Sit-up", "24 menit"), ("30", "Burpee", "20 menit")],
        4: [("10 menit", "Stretching", "10 menit"), ("90 detik", "Plank", "60 detik")],
        5: [("40", "Lunges", "30 menit"), ("30", "Sit-up", "24 menit")],
        6: [("10 menit", "Stretching", "10 menit"), ("60", "Jumping Jack", "20 menit")],
    },
    "Lanjut": {
        0: [("60", "Squat", "45 menit"), ("30", "Push-up", "36 menit"), ("15", "Jumping Jack", "24 menit")],
        1: [("135 detik", "Plank", "90 detik"), ("45", "Sit-up", "36 menit")],
        2: [("90", "Jumping Jack", "30 menit"), ("60", "Lunges", "45 menit")],
        3: [("60", "Sit-up", "36 menit"), ("45", "Burpee", "30 menit")],
        4: [("15 menit", "Stretching", "15 menit"), ("135 detik", "Plank", "90 detik")],
        5: [("60", "Lunges", "45 menit"), ("45", "Sit-up", "36 menit")],
        6: [("15 menit", "Stretching", "15 menit"), ("90", "Jumping Jack", "30 menit")],
    },
}


def get_workout_for_date(d, level="Pemula"):
    # Rotasi otomatis berdasarkan hari dalam seminggu (Senin=0 ... Minggu=6)
    plans = WORKOUT_LEVELS.get(level)
    if plans is None:
        plans = WORKOUT_LEVELS["Pemula"]
    raw = plans.get(d.weekday(), [])
    return [{"amount": a, "name": n, "duration": dur} for (a, n, dur) in raw]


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


def calculate_best_streak(completed_dates):
    # Longest consecutive run across the entire completion history.
    dates = sorted({date.fromisoformat(d) for d in completed_dates})
    best = 0
    run = 0
    prev = None
    for d in dates:
        run = run + 1 if prev is not None and (d - prev).days == 1 else 1
        best = max(best, run)
        prev = d
    return best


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


def get_last_30_days(today_str, completed_set):
    today = date.fromisoformat(today_str)
    days = []
    for offset in range(29, -1, -1):
        d = today - timedelta(days=offset)
        ds = d.isoformat()
        days.append(
            {
                "date": ds,
                "day_num": d.day,
                "is_today": ds == today_str,
                "done": ds in completed_set,
            }
        )
    return days


# --- Stop PMO (pelacak hari bersih, terpisah dari streak olahraga) ---

CLEAN_BADGES = [3, 7, 14, 30]


def get_clean_days(conn):
    return conn.execute(
        "SELECT tanggal, status, catatan, pemicu FROM clean_days ORDER BY tanggal DESC"
    ).fetchall()


def calculate_clean_streak(clean_rows, today_str):
    # Streak bersih: hitung mundur dari hari ini atau kemarin selama status 'clean'.
    clean_dates = {r["tanggal"] for r in clean_rows if r["status"] == "clean"}
    relapse_dates = {r["tanggal"] for r in clean_rows if r["status"] == "relapse"}
    today = date.fromisoformat(today_str)

    if today_str in relapse_dates:
        return 0
    if today_str in clean_dates:
        current = today
    elif (today - timedelta(days=1)).isoformat() in clean_dates:
        current = today - timedelta(days=1)
    else:
        return 0

    streak = 0
    while current.isoformat() in clean_dates and current.isoformat() not in relapse_dates:
        streak += 1
        current -= timedelta(days=1)
    return streak


def get_clean_last_7_days(clean_rows, today_str):
    day_names = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"]
    by_date = {r["tanggal"]: r["status"] for r in clean_rows}
    today = date.fromisoformat(today_str)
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
                "status": by_date.get(ds),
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
        developer_completions = conn.execute(
            "SELECT completed_date FROM completions ORDER BY completed_date"
        ).fetchall()
        clean_rows = get_clean_days(conn)

    clean_streak = calculate_clean_streak(clean_rows, today_str)
    clean_today = next((r["status"] for r in clean_rows if r["tanggal"] == today_str), None)
    clean_history = get_clean_last_7_days(clean_rows, today_str)
    clean_notes = [r for r in clean_rows if (r["catatan"] or "").strip()]
    last_clean_note = clean_notes[0] if clean_notes else None

    streak = calculate_streak(completed_dates, today_str)
    best_streak = calculate_best_streak(completed_dates)
    total_xp = total_completions * 10
    workout = get_workout_for_date(today, "Pemula")
    history_days = get_last_7_days(today_str, completed_set)
    chart_days = get_last_30_days(today_str, completed_set)

    return render_template(
        "index.html",
        today=today_str,
        workout=workout,
        done_today=done_today,
        streak=streak,
        best_streak=best_streak,
        total_xp=total_xp,
        total_days=total_completions,
        history_days=history_days,
        chart_days=chart_days,
        developer_completions=developer_completions,
        version="1.0",
        db_path=str(DB_PATH),
        clean_streak=clean_streak,
        clean_today=clean_today,
        clean_history=clean_history,
        last_clean_note=last_clean_note,
        clean_badges=CLEAN_BADGES,
    )


@app.post("/reset-today")
def reset_today():
    # Debug/test helper: remove only today's completion. Existing logic is untouched.
    today_str = date.today().isoformat()
    with get_db() as conn:
        conn.execute(
            "DELETE FROM completions WHERE completed_date = ?",
            (today_str,),
        )
        conn.commit()
    return redirect(url_for("index"))


@app.post("/reset-all")
def reset_all():
    # Debug/test helper: remove all completions.
    with get_db() as conn:
        conn.execute("DELETE FROM completions")
        conn.commit()
    return redirect(url_for("index"))


@app.post("/seed")
def seed():
    # Debug/test helper: insert 7 dummy completion days (last 7 days, including today).
    today = date.today()
    with get_db() as conn:
        for i in range(7):
            d = (today - timedelta(days=i)).isoformat()
            conn.execute(
                "INSERT OR IGNORE INTO completions (completed_date) VALUES (?)",
                (d,),
            )
        conn.commit()
    return redirect(url_for("index"))


@app.route("/developer")
def developer():
    # Hidden debug page: access via direct URL only (not linked in navigation).
    with get_db() as conn:
        rows = conn.execute(
            "SELECT completed_date FROM completions ORDER BY completed_date"
        ).fetchall()
    return render_template(
        "developer.html",
        version="1.0",
        db_path=str(DB_PATH),
        completions=rows,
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


@app.post("/reset-pmo-today")
def reset_pmo_today():
    # Reset Stop PMO untuk hari ini saja; tidak menyentuh completions olahraga.
    today_str = date.today().isoformat()
    with get_db() as conn:
        conn.execute(
            "DELETE FROM clean_days WHERE tanggal = ?",
            (today_str,),
        )
        conn.commit()
    return redirect(url_for("index") + "#stop-pmo")


@app.post("/clean-mark")
def clean_mark():
    # Tandai hari ini bersih (idempoten: tidak bisa dobel di hari yang sama).
    today_str = date.today().isoformat()
    with get_db() as conn:
        existing = conn.execute(
            "SELECT status FROM clean_days WHERE tanggal = ?", (today_str,)
        ).fetchone()
        if existing is None:
            conn.execute(
                "INSERT INTO clean_days (tanggal, status, catatan, pemicu) VALUES (?, 'clean', '', '')",
                (today_str,),
            )
            conn.commit()
    return redirect(url_for("index") + "#stop-pmo")


@app.post("/clean-relapse")
def clean_relapse():
    # Catat relapse hari ini tanpa menghakimi; streak bersih dihitung ulang dari data.
    from flask import request
    today_str = date.today().isoformat()
    pemicu = (request.form.get("pemicu") or "").strip()[:500]
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO clean_days (tanggal, status, catatan, pemicu)
            VALUES (?, 'relapse', '', ?)
            ON CONFLICT(tanggal) DO UPDATE SET status = 'relapse', pemicu = excluded.pemicu
            """,
            (today_str, pemicu),
        )
        conn.commit()
    return redirect(url_for("index") + "#stop-pmo")


@app.post("/clean-note")
def clean_note():
    # Jurnal harian: mood / pemicu / refleksi untuk hari ini.
    from flask import request
    today_str = date.today().isoformat()
    catatan = (request.form.get("catatan") or "").strip()[:2000]
    pemicu = (request.form.get("pemicu") or "").strip()[:500]
    with get_db() as conn:
        existing = conn.execute(
            "SELECT status FROM clean_days WHERE tanggal = ?", (today_str,)
        ).fetchone()
        if existing is None:
            conn.execute(
                "INSERT INTO clean_days (tanggal, status, catatan, pemicu) VALUES (?, 'clean', ?, ?)",
                (today_str, catatan, pemicu),
            )
        else:
            conn.execute(
                "UPDATE clean_days SET catatan = ?, pemicu = CASE WHEN ? <> '' THEN ? ELSE pemicu END WHERE tanggal = ?",
                (catatan, pemicu, pemicu, today_str),
            )
        conn.commit()
    return redirect(url_for("index") + "#stop-pmo")


# Personalisasi latihan: fokus otot & target harian (murni transformasi data).
FOCUS_GROUPS = {
    "Kaki": ("squat", "lunge", "jumping"),
    "Core": ("plank", "sit-up", "burpee"),
    "Upper Body": ("push-up", "plank", "burpee"),
    "Full Body": (),
}
TARGET_FACTORS = {"Ringan": 0.75, "Sedang": 1.0, "Berat": 1.35}


def personalize_workout(items, target="Sedang", focus="Full Body"):
    # Filter berdasarkan fokus otot (Full Body = semua latihan hari itu).
    keywords = FOCUS_GROUPS.get(focus)
    if keywords:
        filtered = [it for it in items if any(k in it["name"].lower() for k in keywords)]
        if filtered:
            items = filtered
    factor = TARGET_FACTORS.get(target, 1.0)
    out = []
    for it in items:
        amount = it["amount"]
        scaled = amount
        if factor != 1.0 and ("detik" in amount or "menit" in amount):
            # Skala durasi waktu (detik / menit)
            import re
            m = re.match(r"^(\d+)\s*(detik|menit)$", amount.strip())
            if m:
                val, unit = int(m.group(1)), m.group(2)
                new_val = max(5, round(val * factor))
                if unit == "menit" and new_val > 60:
                    new_val = 60
                scaled = "{} {}".format(new_val, unit)
        elif factor != 1.0:
            # Skala jumlah repetisi (angka saja)
            m = re.match(r"^(\d+)$", amount.strip())
            if m:
                scaled = str(max(1, round(int(m.group(1)) * factor)))
        out.append({"amount": scaled, "name": it["name"], "duration": it["duration"]})
    return out


@app.route("/api/workout")
def api_workout():
    # JSON endpoint for the workout of a given date, level, target and focus.
    from flask import jsonify, request
    date_str = request.args.get("date", date.today().isoformat())
    level = request.args.get("level", "Pemula")
    target = request.args.get("target", "Sedang")
    focus = request.args.get("focus", "Full Body")
    try:
        d = date.fromisoformat(date_str)
    except ValueError:
        return jsonify([]), 400
    items = get_workout_for_date(d, level)
    items = personalize_workout(items, target, focus)
    return jsonify([{"amount": it["amount"], "name": it["name"], "duration": it["duration"]} for it in items])


@app.route("/download-db")
def download_db():
    # Backup helper: download database.db from the Developer page.
    return send_from_directory(
        str(DB_PATH.parent),
        DB_PATH.name,
        as_attachment=True,
        download_name="database.db",
    )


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
