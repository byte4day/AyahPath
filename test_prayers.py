from datetime import date, timedelta
from unittest.mock import patch

import pytest
import prayer_db as db


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    db.init_db()
    from app import app
    return app.test_client()


def test_dates_and_payloads(client):
    for path in ("week?date=oops", "2025-02-29", "20260215"):
        assert client.get("/api/prayers/" + path).status_code == 400
    assert client.post("/api/prayers/invalid/fajr").status_code == 400
    for path in ("reflections", "activity", "save", "goals", "prayers/2026-01-01/fajr"):
        assert client.post("/api/" + path, json=[1]).status_code == 400


def test_streak_rollover_and_week_window(client):
    today = date.today()
    with db.get_db() as conn:
        conn.executemany(
            "INSERT INTO prayer_daily_summary(user_id, prayer_date, completed_count, is_complete) VALUES ('u', ?, 5, 1)",
            [((today - timedelta(days=i)).isoformat(),) for i in range(400)])
        db._recalculate_streak(conn, "u")
    assert db.get_prayer_stats("u")["current_streak"] == 400
    with patch.object(db, "date", wraps=date) as clock:
        clock.today.return_value = today + timedelta(days=2)
        stats = db.get_prayer_stats("u")
        assert stats["current_streak"] == 0
        assert stats["longest_streak"] == 400
        clock.today.return_value = today - timedelta(days=3)
        assert db.get_prayer_stats("u")["week_completion_pct"] == 100
