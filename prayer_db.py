import os
import sqlite3
import logging
from datetime import datetime, date, timedelta
from contextlib import contextmanager
logger = logging.getLogger(__name__)
DB_DIR = os.environ.get('PRAYER_DB_DIR', os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(DB_DIR, 'prayer.db')
SCHEMA_SQL = "\nCREATE TABLE IF NOT EXISTS prayer_logs (\n    id          INTEGER PRIMARY KEY AUTOINCREMENT,\n    user_id     TEXT    NOT NULL DEFAULT 'anonymous_user',\n    prayer_date TEXT    NOT NULL,\n    prayer_id   TEXT    NOT NULL,\n    completed   INTEGER NOT NULL DEFAULT 1,\n    checked_at  TEXT    NOT NULL,\n    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),\n    updated_at  TEXT    NOT NULL DEFAULT (datetime('now')),\n    UNIQUE(user_id, prayer_date, prayer_id)\n);\nCREATE INDEX IF NOT EXISTS idx_prayer_logs_user_date\n    ON prayer_logs(user_id, prayer_date);\nCREATE INDEX IF NOT EXISTS idx_prayer_logs_date\n    ON prayer_logs(prayer_date);\nCREATE TABLE IF NOT EXISTS prayer_daily_summary (\n    id              INTEGER PRIMARY KEY AUTOINCREMENT,\n    user_id         TEXT    NOT NULL DEFAULT 'anonymous_user',\n    prayer_date     TEXT    NOT NULL,\n    completed_count INTEGER NOT NULL DEFAULT 0,\n    total_prayers   INTEGER NOT NULL DEFAULT 5,\n    is_complete     INTEGER NOT NULL DEFAULT 0,\n    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),\n    UNIQUE(user_id, prayer_date)\n);\nCREATE INDEX IF NOT EXISTS idx_daily_summary_user_date\n    ON prayer_daily_summary(user_id, prayer_date);\nCREATE TABLE IF NOT EXISTS prayer_streaks (\n    user_id             TEXT PRIMARY KEY,\n    current_streak      INTEGER NOT NULL DEFAULT 0,\n    longest_streak      INTEGER NOT NULL DEFAULT 0,\n    total_prayers_logged INTEGER NOT NULL DEFAULT 0,\n    total_complete_days INTEGER NOT NULL DEFAULT 0,\n    updated_at          TEXT    NOT NULL DEFAULT (datetime('now'))\n);\n"
VALID_PRAYERS = ('fajr', 'dhuhr', 'asr', 'maghrib', 'isha')

@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('PRAGMA busy_timeout=5000')
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    os.makedirs(DB_DIR, exist_ok=True)
    with get_db() as conn:
        conn.executescript(SCHEMA_SQL)
    logger.info(f'Prayer database initialized at {DB_PATH}')

def parse_day(value):
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError('Expected YYYY-MM-DD')
    return day


def toggle_prayer(user_id, prayer_date_str, prayer_id):
    parse_day(prayer_date_str)
    if prayer_id not in VALID_PRAYERS:
        raise ValueError(f'Invalid prayer_id: {prayer_id}. Must be one of {VALID_PRAYERS}')
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT id, completed FROM prayer_logs WHERE user_id=? AND prayer_date=? AND prayer_id=?', (user_id, prayer_date_str, prayer_id)).fetchone()
        now = datetime.utcnow().isoformat()
        if row and row['completed'] == 1:
            conn.execute('DELETE FROM prayer_logs WHERE id=?', (row['id'],))
            new_state = False
        elif row and row['completed'] == 0:
            conn.execute('UPDATE prayer_logs SET completed=1, checked_at=?, updated_at=? WHERE id=?', (now, now, row['id']))
            new_state = True
        else:
            conn.execute('INSERT INTO prayer_logs (user_id, prayer_date, prayer_id, completed, checked_at, created_at, updated_at) VALUES (?,?,?,1,?,?,?)', (user_id, prayer_date_str, prayer_id, now, now, now))
            new_state = True
        _update_daily_summary(conn, user_id, prayer_date_str)
        _recalculate_streak(conn, user_id)
    return new_state

def get_prayers_for_date(user_id, prayer_date_str):
    parse_day(prayer_date_str)
    with get_db() as conn:
        rows = conn.execute('SELECT prayer_id, completed FROM prayer_logs WHERE user_id=? AND prayer_date=? AND completed=1', (user_id, prayer_date_str)).fetchall()
    result = {p: False for p in VALID_PRAYERS}
    for row in rows:
        if row['prayer_id'] in result:
            result[row['prayer_id']] = True
    return result

def get_week_summary(user_id, reference_date_str=None):
    if reference_date_str:
        ref = parse_day(reference_date_str)
    else:
        ref = date.today()
    dow = ref.weekday()
    monday = ref - timedelta(days=dow)
    day_labels = ['M', 'T', 'W', 'T', 'F', 'S', 'S']
    dates = [(monday + timedelta(days=i)).isoformat() for i in range(7)]
    with get_db() as conn:
        placeholders = ','.join('?' * len(dates))
        rows = conn.execute(f'SELECT prayer_date, completed_count, is_complete FROM prayer_daily_summary WHERE user_id=? AND prayer_date IN ({placeholders})', [user_id] + dates).fetchall()
    summary_map = {row['prayer_date']: dict(row) for row in rows}
    today_str = date.today().isoformat()
    result = []
    for i, d in enumerate(dates):
        s = summary_map.get(d, {})
        result.append({'date': d, 'day_label': day_labels[i], 'completed_count': s.get('completed_count', 0), 'is_complete': bool(s.get('is_complete', 0)), 'is_today': d == today_str})
    return result

def _current_streak(conn, user_id, today):
    # A missed day ends a run even if no new logs have been written.
    rows = conn.execute(
        "SELECT prayer_date FROM prayer_daily_summary "
        "WHERE user_id=? AND is_complete=1 AND prayer_date<=? ORDER BY prayer_date DESC",
        (user_id, today.isoformat()))
    streak = 0
    expected = today.toordinal()
    for row in rows:
        try:
            day = parse_day(row['prayer_date']).toordinal()
        except ValueError:
            continue  # Older versions accepted invalid date keys.
        if not streak and day == expected - 1:
            expected = day
        if day != expected:
            break
        streak += 1
        expected -= 1
    return streak


def get_prayer_stats(user_id):
    today = date.today()
    with get_db() as conn:
        streak_row = conn.execute('SELECT * FROM prayer_streaks WHERE user_id=?', (user_id,)).fetchone()
        streak = _current_streak(conn, user_id, today)
        week_start = (today - timedelta(days=6)).isoformat()
        week_row = conn.execute('SELECT COALESCE(SUM(completed_count), 0) as week_prayed FROM prayer_daily_summary WHERE user_id=? AND prayer_date BETWEEN ? AND ?', (user_id, week_start, today.isoformat())).fetchone()
        week_prayed = week_row['week_prayed'] if week_row else 0
        week_total = 7 * 5
    return {'current_streak': streak, 'longest_streak': streak_row['longest_streak'] if streak_row else 0, 'total_prayers': streak_row['total_prayers_logged'] if streak_row else 0, 'total_complete_days': streak_row['total_complete_days'] if streak_row else 0, 'week_completion_pct': round(week_prayed / week_total * 100) if week_total > 0 else 0}

def clear_prayer_data(user_id):
    with get_db() as conn:
        conn.execute('DELETE FROM prayer_logs WHERE user_id=?', (user_id,))
        conn.execute('DELETE FROM prayer_daily_summary WHERE user_id=?', (user_id,))
        conn.execute('DELETE FROM prayer_streaks WHERE user_id=?', (user_id,))
    return True

def _update_daily_summary(conn, user_id, prayer_date_str):
    row = conn.execute('SELECT COUNT(*) as cnt FROM prayer_logs WHERE user_id=? AND prayer_date=? AND completed=1', (user_id, prayer_date_str)).fetchone()
    count = row['cnt'] if row else 0
    is_complete = 1 if count >= 5 else 0
    now = datetime.utcnow().isoformat()
    conn.execute('\n        INSERT INTO prayer_daily_summary (user_id, prayer_date, completed_count, total_prayers, is_complete, updated_at)\n        VALUES (?, ?, ?, 5, ?, ?)\n        ON CONFLICT(user_id, prayer_date) DO UPDATE SET\n            completed_count = excluded.completed_count,\n            is_complete = excluded.is_complete,\n            updated_at = excluded.updated_at\n    ', (user_id, prayer_date_str, count, is_complete, now))

def _recalculate_streak(conn, user_id):
    rows = conn.execute('SELECT prayer_date FROM prayer_daily_summary WHERE user_id=? AND is_complete=1 ORDER BY prayer_date DESC', (user_id,)).fetchall()
    complete_dates = set()
    for row in rows:
        try:
            complete_dates.add(parse_day(row['prayer_date']))
        except ValueError:
            continue
    total_row = conn.execute('SELECT COUNT(*) as cnt FROM prayer_logs WHERE user_id=? AND completed=1', (user_id,)).fetchone()
    total_prayers = total_row['cnt'] if total_row else 0
    total_complete_days = len(complete_dates)
    streak = _current_streak(conn, user_id, date.today())
    longest = 0
    current = 0
    if complete_dates:
        all_dates = sorted(complete_dates)
        current = 1
        longest = 1
        for i in range(1, len(all_dates)):
            prev = all_dates[i - 1]
            curr = all_dates[i]
            if (curr - prev).days == 1:
                current += 1
                longest = max(longest, current)
            else:
                current = 1
    now = datetime.utcnow().isoformat()
    conn.execute('\n        INSERT INTO prayer_streaks (user_id, current_streak, longest_streak, total_prayers_logged, total_complete_days, updated_at)\n        VALUES (?, ?, ?, ?, ?, ?)\n        ON CONFLICT(user_id) DO UPDATE SET\n            current_streak = excluded.current_streak,\n            longest_streak = excluded.longest_streak,\n            total_prayers_logged = excluded.total_prayers_logged,\n            total_complete_days = excluded.total_complete_days,\n            updated_at = excluded.updated_at\n    ', (user_id, streak, longest, total_prayers, total_complete_days, now))
