"""Local SQLite store for the endurance-test dashboard.

Only registration data and weekly inspection records live here.  Robot
telemetry is never copied: it is read from the AGV dashboard's history.db.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path

CST = timezone(timedelta(hours=8))

SCHEMA = """
CREATE TABLE IF NOT EXISTS vehicles (
  sn TEXT PRIMARY KEY,
  model TEXT NOT NULL DEFAULT '',
  ip TEXT NOT NULL DEFAULT '',
  start_date TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS records (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sn TEXT NOT NULL,
  item_code TEXT NOT NULL,
  checked_on TEXT NOT NULL,
  result TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  photo TEXT NOT NULL DEFAULT '',
  operator TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_records_sn ON records(sn, checked_on DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_records_item ON records(sn, item_code, checked_on DESC);
CREATE TABLE IF NOT EXISTS users (
  username TEXT PRIMARY KEY,
  password_hash TEXT NOT NULL,
  password_changed INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT '',
  last_login TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS telemetry (
  sn TEXT PRIMARY KEY,
  counters TEXT NOT NULL DEFAULT '{}',
  cursors TEXT NOT NULL DEFAULT '{}',
  updated_at TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS daily (
  sn TEXT NOT NULL,
  day TEXT NOT NULL,
  counters TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY(sn, day)
);
CREATE TABLE IF NOT EXISTS battery_state (
  sn TEXT PRIMARY KEY,
  low INTEGER NOT NULL DEFAULT 0,
  last_trigger TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS battery_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sn TEXT NOT NULL,
  day TEXT NOT NULL,
  ts TEXT NOT NULL,
  battery REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_battery_events_sn ON battery_events(sn, ts);
CREATE TABLE IF NOT EXISTS level_state (
  sn TEXT NOT NULL,
  gauge TEXT NOT NULL,
  bar INTEGER NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(sn, gauge)
);
CREATE TABLE IF NOT EXISTS level_counts (
  sn TEXT NOT NULL,
  day TEXT NOT NULL,
  gauge TEXT NOT NULL,
  bar INTEGER NOT NULL,
  count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(sn, day, gauge, bar)
);
CREATE TABLE IF NOT EXISTS record_deletions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  record_id INTEGER NOT NULL,
  sn TEXT NOT NULL,
  item_code TEXT NOT NULL,
  checked_on TEXT NOT NULL,
  result TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  photo TEXT NOT NULL DEFAULT '',
  operator TEXT NOT NULL DEFAULT '',
  reason TEXT NOT NULL,
  deleted_by TEXT NOT NULL DEFAULT '',
  deleted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS photo_reminders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sn TEXT NOT NULL,
  threshold_hours INTEGER NOT NULL,
  task_hours REAL NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  acked_at TEXT NOT NULL DEFAULT '',
  acked_by TEXT NOT NULL DEFAULT '',
  UNIQUE(sn, threshold_hours)
);
CREATE TABLE IF NOT EXISTS task_runs (
  task_id TEXT PRIMARY KEY,
  sn TEXT NOT NULL,
  start_ts INTEGER NOT NULL,
  end_ts INTEGER NOT NULL,
  seconds REAL NOT NULL DEFAULT 0,
  area REAL NOT NULL DEFAULT 0,
  water_times INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_runs_sn ON task_runs(sn, start_ts);
CREATE TABLE IF NOT EXISTS daily_clean (
  sn TEXT NOT NULL,
  day TEXT NOT NULL,
  item_code TEXT NOT NULL DEFAULT 'CL-08',
  photo TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  operator TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(sn, day)
);
CREATE TABLE IF NOT EXISTS daily_clean_settings (
  sn TEXT PRIMARY KEY,
  enabled INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS vehicle_ids (
  sn TEXT PRIMARY KEY,
  vehicle_id TEXT NOT NULL,
  updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS work_orders (
  id TEXT PRIMARY KEY,
  sn TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  reporter TEXT NOT NULL DEFAULT '',
  test_version_id TEXT NOT NULL DEFAULT '',
  test_version_label TEXT NOT NULL DEFAULT '',
  current_version TEXT NOT NULL DEFAULT '',
  robot_id TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT '',
  chain_status TEXT NOT NULL DEFAULT '',
  receiver TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT '',
  synced_at TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_work_orders_sn ON work_orders(sn, created_at DESC);
"""

RESULTS = ("normal", "wear", "abnormal")
RESULT_LABELS = {"normal": "正常", "wear": "轻微磨损", "abnormal": "异常"}


class Store:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "photos").mkdir(exist_ok=True)
        self.path = self.data_dir / "endurance.db"
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        with self.lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    # -- vehicles ---------------------------------------------------------
    def list_vehicles(self):
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM vehicles ORDER BY start_date DESC, sn").fetchall()
        return [dict(r) for r in rows]

    def get_vehicle(self, sn):
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM vehicles WHERE sn=?", (sn,)).fetchone()
        return dict(row) if row else None

    def save_vehicle(self, sn, model="", ip="", start_date="", note=""):
        sn = (sn or "").strip()
        if not sn:
            raise ValueError("车号不能为空")
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            self.conn.execute(
                """INSERT INTO vehicles(sn, model, ip, start_date, note,
                                       created_at, updated_at)
                   VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(sn) DO UPDATE SET
                     model=excluded.model, ip=excluded.ip,
                     start_date=excluded.start_date, note=excluded.note,
                     updated_at=excluded.updated_at""",
                (sn, model.strip(), ip.strip(), start_date.strip(),
                 note.strip(), now, now))
            self.conn.commit()
        return self.get_vehicle(sn)

    def delete_vehicle(self, sn):
        """Remove the registration only; manual records stay in the audit."""
        with self.lock:
            cur = self.conn.execute("DELETE FROM vehicles WHERE sn=?", (sn,))
            self.conn.commit()
        return cur.rowcount > 0

    # -- weekly records ---------------------------------------------------
    def add_record(self, sn, item_code, checked_on, result, note="",
                   photo="", operator=""):
        if result not in RESULTS:
            raise ValueError("判定必须是 normal / wear / abnormal")
        if not sn or not item_code:
            raise ValueError("车号和测试项不能为空")
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            cur = self.conn.execute(
                """INSERT INTO records(sn, item_code, checked_on, result, note,
                                       photo, operator, created_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (sn, item_code, checked_on, result, note.strip(), photo,
                 operator.strip(), now))
            self.conn.commit()
            row = self.conn.execute(
                "SELECT * FROM records WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def delete_record(self, record_id, reason="", deleted_by=""):
        """Deleting a manual record requires a reason and writes an audit row."""
        reason = (reason or "").strip()
        if not reason:
            raise ValueError("请填写删除原因")
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM records WHERE id=?", (record_id,)).fetchone()
            if not row:
                return False
            record = dict(row)
            self.conn.execute(
                """INSERT INTO record_deletions(record_id, sn, item_code,
                       checked_on, result, note, photo, operator, reason,
                       deleted_by, deleted_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (record["id"], record["sn"], record["item_code"],
                 record["checked_on"], record["result"], record["note"],
                 record["photo"], record["operator"], reason,
                 deleted_by, now))
            self.conn.execute("DELETE FROM records WHERE id=?", (record_id,))
            self.conn.commit()
        return True

    def list_record_deletions(self, sn=None, limit=200):
        sql = "SELECT * FROM record_deletions WHERE 1=1"
        args = []
        if sn:
            sql += " AND sn=?"
            args.append(sn)
        sql += " ORDER BY deleted_at DESC, id DESC LIMIT ?"
        args.append(int(limit))
        with self.lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def list_records(self, sn=None, item_code=None, limit=200):
        sql = "SELECT * FROM records WHERE 1=1"
        args = []
        if sn:
            sql += " AND sn=?"
            args.append(sn)
        if item_code:
            sql += " AND item_code=?"
            args.append(item_code)
        sql += " ORDER BY checked_on DESC, id DESC LIMIT ?"
        args.append(int(limit))
        with self.lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def record_index(self, sn):
        """Latest record per item plus per-item record counts, for one vehicle."""
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM records WHERE sn=? ORDER BY checked_on DESC, id DESC",
                (sn,)).fetchall()
        latest, counts = {}, {}
        for row in rows:
            code = row["item_code"]
            counts[code] = counts.get(code, 0) + 1
            latest.setdefault(code, dict(row))
        return latest, counts

    # -- users -------------------------------------------------------------
    def get_user(self, username):
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM users WHERE username=?", (username,)).fetchone()
        return dict(row) if row else None

    def ensure_user(self, username, password_hash, changed=0):
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            self.conn.execute(
                """INSERT OR IGNORE INTO users(username, password_hash,
                       password_changed, created_at)
                   VALUES(?,?,?,?)""",
                (username, password_hash, int(changed), now))
            self.conn.commit()
        return self.get_user(username)

    def upsert_user(self, username, password_hash, changed=0):
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            self.conn.execute(
                """INSERT INTO users(username, password_hash, password_changed, created_at)
                   VALUES(?,?,?,?)
                   ON CONFLICT(username) DO UPDATE SET
                     password_hash=excluded.password_hash,
                     password_changed=excluded.password_changed""",
                (username, password_hash, int(changed), now))
            self.conn.commit()
        return self.get_user(username)

    def set_password(self, username, password_hash):
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            cur = self.conn.execute(
                """UPDATE users SET password_hash=?, password_changed=1
                   WHERE username=?""", (password_hash, username))
            self.conn.commit()
        return cur.rowcount > 0

    def touch_login(self, username):
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            self.conn.execute(
                "UPDATE users SET last_login=? WHERE username=?", (now, username))
            self.conn.commit()

    def user_count(self):
        with self.lock:
            return self.conn.execute("SELECT count(*) FROM users").fetchone()[0]

    # -- low battery triggers ----------------------------------------------
    def get_battery_state(self, sn):
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM battery_state WHERE sn=?", (sn,)).fetchone()
        return dict(row) if row else None

    def set_battery_state(self, sn, low, last_trigger=""):
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            self.conn.execute(
                """INSERT INTO battery_state(sn, low, last_trigger, updated_at)
                   VALUES(?,?,?,?)
                   ON CONFLICT(sn) DO UPDATE SET
                     low=excluded.low, last_trigger=excluded.last_trigger,
                     updated_at=excluded.updated_at""",
                (sn, int(low), last_trigger or "", now))
            self.conn.commit()

    def add_battery_event(self, sn, day, ts, battery):
        with self.lock:
            self.conn.execute(
                "INSERT INTO battery_events(sn, day, ts, battery) VALUES(?,?,?,?)",
                (sn, day, ts, float(battery)))
            self.conn.commit()

    def battery_count(self, sn):
        with self.lock:
            return self.conn.execute(
                "SELECT count(*) FROM battery_events WHERE sn=?", (sn,)).fetchone()[0]

    def battery_today(self, sn, day):
        with self.lock:
            return self.conn.execute(
                "SELECT count(*) FROM battery_events WHERE sn=? AND day=?",
                (sn, day)).fetchone()[0]

    # -- liquid level bars -------------------------------------------------
    def get_level_bar(self, sn, gauge):
        with self.lock:
            row = self.conn.execute(
                "SELECT bar FROM level_state WHERE sn=? AND gauge=?",
                (sn, gauge)).fetchone()
        return int(row[0]) if row else None

    def set_level_bar(self, sn, gauge, bar):
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            self.conn.execute(
                """INSERT INTO level_state(sn, gauge, bar, updated_at) VALUES(?,?,?,?)
                   ON CONFLICT(sn, gauge) DO UPDATE SET
                     bar=excluded.bar, updated_at=excluded.updated_at""",
                (sn, gauge, int(bar), now))
            self.conn.commit()

    def add_level_count(self, sn, day, gauge, bar, count=1):
        with self.lock:
            self.conn.execute(
                """INSERT INTO level_counts(sn, day, gauge, bar, count)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(sn, day, gauge, bar) DO UPDATE SET
                     count=count+excluded.count""",
                (sn, day, gauge, int(bar), int(count)))
            self.conn.commit()

    def level_totals(self, sn):
        with self.lock:
            rows = self.conn.execute(
                "SELECT gauge, bar, sum(count) FROM level_counts WHERE sn=? "
                "GROUP BY gauge, bar", (sn,)).fetchall()
        return {f"{gauge}_bar{bar}": int(total or 0)
                for gauge, bar, total in rows}

    def level_today(self, sn, day):
        with self.lock:
            rows = self.conn.execute(
                "SELECT gauge, bar, count FROM level_counts "
                "WHERE sn=? AND day=?", (sn, day)).fetchall()
        return {f"{gauge}_bar{bar}": int(count or 0)
                for gauge, bar, count in rows}

    # -- photo reminders ---------------------------------------------------
    def add_photo_reminder(self, sn, threshold_hours, task_hours):
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            cur = self.conn.execute(
                """INSERT OR IGNORE INTO photo_reminders(
                       sn, threshold_hours, task_hours, created_at)
                   VALUES(?,?,?,?)""",
                (sn, int(threshold_hours), float(task_hours), now))
            self.conn.commit()
        return cur.rowcount > 0

    def list_photo_reminders(self, sn=None, open_only=False):
        sql = "SELECT * FROM photo_reminders WHERE 1=1"
        args = []
        if sn:
            sql += " AND sn=?"
            args.append(sn)
        if open_only:
            sql += " AND acked_at=''"
        sql += " ORDER BY created_at DESC, id DESC"
        with self.lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def open_reminder_count(self, sn=None):
        sql = "SELECT count(*) FROM photo_reminders WHERE acked_at=''"
        args = []
        if sn:
            sql += " AND sn=?"
            args.append(sn)
        with self.lock:
            return self.conn.execute(sql, args).fetchone()[0]

    def ack_photo_reminder(self, reminder_id, operator=""):
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            cur = self.conn.execute(
                "UPDATE photo_reminders SET acked_at=?, acked_by=? "
                "WHERE id=? AND acked_at=''",
                (now, operator, int(reminder_id)))
            self.conn.commit()
        return cur.rowcount > 0

    # -- telemetry counters (written by the log collector) ----------------
    def get_telemetry(self, sn):
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM telemetry WHERE sn=?", (sn,)).fetchone()
        if not row:
            return None
        data = dict(row)
        try:
            data["counters"] = json.loads(data.get("counters") or "{}")
            data["cursors"] = json.loads(data.get("cursors") or "{}")
        except json.JSONDecodeError:
            data["counters"], data["cursors"] = {}, {}
        return data

    def save_telemetry(self, sn, counters, cursors, error=""):
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            self.conn.execute(
                """INSERT INTO telemetry(sn, counters, cursors, updated_at, error)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(sn) DO UPDATE SET
                     counters=excluded.counters, cursors=excluded.cursors,
                     updated_at=excluded.updated_at, error=excluded.error""",
                (sn, json.dumps(counters, ensure_ascii=False),
                 json.dumps(cursors, ensure_ascii=False), now, error or ""))
            self.conn.commit()
        return now

    def add_task_run(self, task_id, sn, start_ts, end_ts, seconds, area, water_times):
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            cur = self.conn.execute(
                """INSERT OR IGNORE INTO task_runs(task_id, sn, start_ts, end_ts,
                       seconds, area, water_times, created_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (str(task_id), sn, int(start_ts), int(end_ts), float(seconds),
                 float(area), int(water_times), now))
            self.conn.commit()
        return cur.rowcount > 0

    def add_daily(self, sn, day, deltas):
        with self.lock:
            row = self.conn.execute(
                "SELECT counters FROM daily WHERE sn=? AND day=?", (sn, day)).fetchone()
            data = {}
            if row:
                try:
                    data = json.loads(row[0] or "{}")
                except json.JSONDecodeError:
                    data = {}
            for key, value in (deltas or {}).items():
                if value:
                    data[key] = round((data.get(key) or 0) + float(value), 4)
            self.conn.execute(
                """INSERT INTO daily(sn, day, counters) VALUES(?,?,?)
                   ON CONFLICT(sn, day) DO UPDATE SET counters=excluded.counters""",
                (sn, day, json.dumps(data, ensure_ascii=False)))
            self.conn.commit()

    def merge_daily(self, sn, day, add=None, minimums=None, maximums=None):
        """Additive counters plus running min/max for sensor readings."""
        with self.lock:
            row = self.conn.execute(
                "SELECT counters FROM daily WHERE sn=? AND day=?", (sn, day)).fetchone()
            data = {}
            if row:
                try:
                    data = json.loads(row[0] or "{}")
                except json.JSONDecodeError:
                    data = {}
            for key, value in (add or {}).items():
                if value:
                    data[key] = round((data.get(key) or 0) + float(value), 4)
            for key, value in (minimums or {}).items():
                if value is None:
                    continue
                data[key] = round(value if data.get(key) is None
                                  else min(data[key], value), 4)
            for key, value in (maximums or {}).items():
                if value is None:
                    continue
                data[key] = round(value if data.get(key) is None
                                  else max(data[key], value), 4)
            self.conn.execute(
                """INSERT INTO daily(sn, day, counters) VALUES(?,?,?)
                   ON CONFLICT(sn, day) DO UPDATE SET counters=excluded.counters""",
                (sn, day, json.dumps(data, ensure_ascii=False)))
            self.conn.commit()

    def get_daily(self, sn, day):
        with self.lock:
            row = self.conn.execute(
                "SELECT counters FROM daily WHERE sn=? AND day=?", (sn, day)).fetchone()
        if not row:
            return {}
        try:
            return json.loads(row[0] or "{}")
        except json.JSONDecodeError:
            return {}

    def daily_days(self, sn, limit=14):
        with self.lock:
            rows = self.conn.execute(
                "SELECT day, counters FROM daily WHERE sn=? ORDER BY day DESC LIMIT ?",
                (sn, limit)).fetchall()
        out = []
        for day, payload in rows:
            try:
                out.append({"day": day, "counters": json.loads(payload or "{}")})
            except json.JSONDecodeError:
                out.append({"day": day, "counters": {}})
        return out

    def reset_telemetry(self, sn):
        """Start a clean backfill after the vehicle start date changes."""
        with self.lock:
            self.conn.execute("DELETE FROM telemetry WHERE sn=?", (sn,))
            self.conn.execute("DELETE FROM task_runs WHERE sn=?", (sn,))
            self.conn.execute("DELETE FROM daily WHERE sn=?", (sn,))
            self.conn.commit()

    def get_task_run(self, task_id):
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM task_runs WHERE task_id=?", (str(task_id),)).fetchone()
        return dict(row) if row else None

    def update_task_run(self, task_id, seconds, area, water_times):
        with self.lock:
            self.conn.execute(
                """UPDATE task_runs SET seconds=?, area=?, water_times=?
                   WHERE task_id=?""",
                (float(seconds), float(area), int(water_times), str(task_id)))
            self.conn.commit()

    def task_daily(self, sn):
        """Daily task counts: cleaned seconds and wall-clock seconds."""
        with self.lock:
            rows = self.conn.execute(
                "SELECT start_ts, end_ts, seconds FROM task_runs WHERE sn=?",
                (sn,)).fetchall()
        days = {}
        for start_ms, end_ms, seconds in rows:
            day = datetime.fromtimestamp(start_ms / 1000.0, CST).date().isoformat()
            item = days.setdefault(day, {"day": day, "tasks": 0,
                                         "cleaned_seconds": 0.0,
                                         "wall_seconds": 0.0})
            item["tasks"] += 1
            item["cleaned_seconds"] += float(seconds or 0)
            item["wall_seconds"] += max(0.0, (end_ms - start_ms) / 1000.0)
        return sorted(days.values(), key=lambda x: x["day"], reverse=True)

    def tasks_for_day(self, sn, day):
        with self.lock:
            rows = self.conn.execute(
                "SELECT start_ts, end_ts, seconds FROM task_runs WHERE sn=?",
                (sn,)).fetchall()
        out = []
        for start_ms, end_ms, seconds in rows:
            if datetime.fromtimestamp(start_ms / 1000.0, CST).date().isoformat() == day:
                out.append({"start_ms": start_ms, "end_ms": end_ms,
                            "seconds": seconds})
        return sorted(out, key=lambda x: x["start_ms"])

    def task_run_ids(self, sn):
        with self.lock:
            rows = self.conn.execute(
                "SELECT task_id FROM task_runs WHERE sn=?", (sn,)).fetchall()
        return {r[0] for r in rows}

    # -- daily clean (daily routine cleaning of the squeegee) -------------
    def daily_clean_get(self, sn, day):
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM daily_clean WHERE sn=? AND day=?", (sn, day)).fetchone()
        return dict(row) if row else None

    def daily_clean_for_day(self, day):
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM daily_clean WHERE day=?", (day,)).fetchall()
        return {row["sn"]: dict(row) for row in rows}

    def daily_clean_upsert(self, sn, day, photo, note, operator,
                           item_code="CL-08"):
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            existing = self.conn.execute(
                "SELECT * FROM daily_clean WHERE sn=? AND day=?", (sn, day)).fetchone()
            if existing:
                self.conn.execute(
                    """UPDATE daily_clean SET photo=?, note=?, operator=?, item_code=?,
                           updated_at=? WHERE sn=? AND day=?""",
                    (photo or existing["photo"], note, operator, item_code, now,
                     sn, day))
            else:
                self.conn.execute(
                    """INSERT INTO daily_clean(sn, day, item_code, photo, note,
                           operator, created_at, updated_at)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (sn, day, item_code, photo, note, operator, now, now))
            self.conn.commit()
            row = self.conn.execute(
                "SELECT * FROM daily_clean WHERE sn=? AND day=?", (sn, day)).fetchone()
        return dict(row)

    def daily_clean_history(self, sn=None, limit=60):
        sql = "SELECT * FROM daily_clean WHERE 1=1"
        args = []
        if sn:
            sql += " AND sn=?"
            args.append(sn)
        sql += " ORDER BY day DESC, sn, updated_at DESC LIMIT ?"
        args.append(int(limit))
        with self.lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def daily_clean_settings_map(self):
        with self.lock:
            rows = self.conn.execute(
                "SELECT sn, enabled FROM daily_clean_settings").fetchall()
        return {r["sn"]: bool(r["enabled"]) for r in rows}

    def daily_clean_set_enabled(self, sn, enabled):
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            self.conn.execute(
                """INSERT INTO daily_clean_settings(sn, enabled, updated_at)
                   VALUES(?,?,?)
                   ON CONFLICT(sn) DO UPDATE SET enabled=excluded.enabled,
                     updated_at=excluded.updated_at""",
                (sn, 1 if enabled else 0, now))
            self.conn.commit()
        return bool(enabled)

    # -- cached platform robot vehicle id ---------------------------------
    def get_vehicle_id(self, sn):
        with self.lock:
            row = self.conn.execute(
                "SELECT vehicle_id FROM vehicle_ids WHERE sn=?", (sn,)).fetchone()
        return row["vehicle_id"] if row else ""

    def set_vehicle_id(self, sn, vehicle_id):
        now = datetime.now(CST).isoformat(timespec="seconds")
        with self.lock:
            self.conn.execute(
                """INSERT INTO vehicle_ids(sn, vehicle_id, updated_at) VALUES(?,?,?)
                   ON CONFLICT(sn) DO UPDATE SET vehicle_id=excluded.vehicle_id,
                     updated_at=excluded.updated_at""",
                (sn, str(vehicle_id), now))
            self.conn.commit()

    # -- R&D work orders created from this dashboard ----------------------
    def work_order_save(self, sn, detail, test_version_id="",
                        test_version_label=""):
        detail = dict(detail or {})
        wid = str(detail.get("id") or "")
        if not wid:
            raise ValueError("工单缺少 id")
        now = datetime.now(CST).isoformat(timespec="seconds")
        receiver = detail.get("first_receiver") or ""
        if not receiver:
            active = detail.get("active_recipients") or []
            receiver = active[0] if active else ""
        if not receiver:
            nodes = detail.get("investigation_nodes") or []
            if nodes:
                receiver = nodes[-1].get("recipient_name") or ""
        robot_ids = detail.get("robot_ids") or []
        with self.lock:
            existing = self.conn.execute(
                "SELECT * FROM work_orders WHERE id=?", (wid,)).fetchone()
            if existing and not test_version_id:
                test_version_id = existing["test_version_id"]
                test_version_label = existing["test_version_label"]
            self.conn.execute(
                """INSERT INTO work_orders(id, sn, title, reporter,
                       test_version_id, test_version_label, current_version,
                       robot_id, status, chain_status, receiver, created_at,
                       updated_at, synced_at, detail)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                     sn=excluded.sn, title=excluded.title,
                     reporter=excluded.reporter,
                     test_version_id=excluded.test_version_id,
                     test_version_label=excluded.test_version_label,
                     current_version=excluded.current_version,
                     robot_id=excluded.robot_id, status=excluded.status,
                     chain_status=excluded.chain_status,
                     receiver=excluded.receiver, created_at=excluded.created_at,
                     updated_at=excluded.updated_at,
                     synced_at=excluded.synced_at, detail=excluded.detail""",
                (wid, sn, detail.get("title", ""), detail.get("reporter", ""),
                 test_version_id, test_version_label,
                 detail.get("current_version", ""),
                 ",".join(str(x) for x in robot_ids), detail.get("status", ""),
                 detail.get("chain_status", ""), receiver,
                 detail.get("created_at", ""), detail.get("updated_at", ""),
                 now, json.dumps(detail, ensure_ascii=False)))
            self.conn.commit()
        return self.work_order_get(wid)

    def work_order_get(self, work_order_id):
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM work_orders WHERE id=?", (work_order_id,)).fetchone()
        return dict(row) if row else None

    def work_order_list(self, sn=None):
        sql = ("SELECT id, sn, title, reporter, test_version_id, "
               "test_version_label, current_version, robot_id, status, "
               "chain_status, receiver, created_at, updated_at, synced_at "
               "FROM work_orders")
        args = []
        if sn:
            sql += " WHERE sn=?"
            args.append(sn)
        sql += " ORDER BY created_at DESC, id DESC"
        with self.lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def close(self):
        with self.lock:
            self.conn.close()
