#!/usr/bin/env python3
"""耐久测试监控 · HTTP service (stdlib only).

Serves the static web app and a small JSON API.  Reads robot telemetry from
the AGV dashboard's history.db (read-only) and stores registrations plus
weekly inspection records in its own SQLite database.

Environment:
  ENDURANCE_DATA_DIR     default ./data
  ENDURANCE_HISTORY_DB   default ../agv-live-dashboard/history.db
  ENDURANCE_HOST         default 127.0.0.1
  ENDURANCE_PORT         default 8770
"""
from __future__ import annotations

import base64
import html as html_lib
import json
import mimetypes
import os
import re
import secrets
import sys
import traceback
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
sys.path.insert(0, str(ROOT))

from app import catalog as catalog_module  # noqa: E402
from app import exporter, gantt, metrics, robotlogs, workorders  # noqa: E402
from app.auth import (COOKIE as AUTH_COOKIE, TTL as AUTH_TTL, Auth,  # noqa: E402
                      hash_password)
from app.collector import Collector, default_counters  # noqa: E402
from app.levelwatch import LevelWatcher  # noqa: E402
from app.store import RESULTS, RESULT_LABELS, Store  # noqa: E402

CST = timezone(timedelta(hours=8))
MAX_BODY = 12 * 1024 * 1024
PHOTO_MAX = 8 * 1024 * 1024

DATA_DIR = Path(os.environ.get("ENDURANCE_DATA_DIR", ROOT / "data"))
HISTORY_DB = Path(os.environ.get(
    "ENDURANCE_HISTORY_DB", ROOT.parent / "agv-live-dashboard" / "history.db"))
HOST = os.environ.get("ENDURANCE_HOST", "127.0.0.1")
PORT = int(os.environ.get("ENDURANCE_PORT", "8770"))

store = Store(DATA_DIR)
history = metrics.HistoryReader(HISTORY_DB)
COLLECTOR = Collector(store, HISTORY_DB)
LEVELWATCHER = LevelWatcher(store)
AUTH = Auth(DATA_DIR, store,
            username=os.environ.get("ENDURANCE_USER", "admin"),
            password_hash=os.environ.get("ENDURANCE_PASSWORD_HASH", ""),
            password=os.environ.get("ENDURANCE_PASSWORD", ""))
CATALOG = catalog_module.load()
PHOTO_ITEM_CODES = [item["code"] for group in CATALOG["groups"]
                    for item in group["items"]
                    if item.get("record") != "monitor"]
PHOTO_DIR = DATA_DIR / "photos"

STATUS_LABELS = {"reached": "已达标", "running": "进行中", "abnormal": "异常",
                 "pending": "待记录", "recorded": "已记录"}


def now_iso():
    return datetime.now(CST).isoformat(timespec="seconds")


def vehicle_detail(vehicle):
    sn = vehicle["sn"]
    telemetry = store.get_telemetry(sn)
    counters = default_counters()
    if telemetry:
        counters.update(telemetry.get("counters") or {})
    history_status = history.counters(sn, vehicle.get("start_date", ""))
    power_on = (counters.get("power_switch") is True
                and counters.get("shutdown_flag_bit") in (0, None))
    power_off = (counters.get("power_switch") is False
                 or counters.get("shutdown_flag_bit") not in (0, None))
    counters.update({
        # Online means "reachable at the last log collection", not real-time.
        "online": power_on or history_status.get("online", False),
        "power_state": "on" if power_on else ("off" if power_off else "unknown"),
        "last_seen_min": history_status.get("last_seen_min"),
        "alerts_active": history_status.get("alerts_active", 0),
        "alerts": history_status.get("alerts", []),
        "telemetry": bool(telemetry),
        "no_telemetry": telemetry is None,
        "collected_at": telemetry.get("updated_at") if telemetry else None,
        "collect_error": (telemetry.get("error") or "") if telemetry else "",
    })
    latest, counts = store.record_index(sn)
    today = datetime.now(CST).date().isoformat()
    level_totals = store.level_totals(sn)
    level_today = store.level_today(sn, today)
    for gauge in ("water", "sewage"):
        for bar in range(1, 5):
            level_totals.setdefault(f"{gauge}_bar{bar}", 0)
            level_today.setdefault(f"{gauge}_bar{bar}", 0)
    counters.update(level_totals)
    counters["charge_cycles"] = store.battery_count(sn)
    daily = store.get_daily(sn, today)
    daily.update(level_today)
    daily["charge_cycles"] = store.battery_today(sn, today)
    detail = metrics.build_vehicle(CATALOG, vehicle, counters, latest, counts, daily)
    detail["today"] = today
    detail["daily"] = daily
    detail["daily_recent"] = store.daily_days(sn, 7)
    detail["task_daily"] = store.task_daily(sn)
    detail["runtime_daily"] = history.daily_runtime(
        sn, vehicle.get("start_date", ""))
    detail["reminders"] = store.list_photo_reminders(sn)
    detail["photo_item_count"] = len(PHOTO_ITEM_CODES)
    detail["refreshed_at"] = now_iso()
    return detail


def summary():
    vehicles = store.list_vehicles()
    rows = [vehicle_detail(v) for v in vehicles]
    totals = {"vehicles": len(rows), "reached": 0, "running": 0,
              "abnormal": 0, "online": 0, "alerts": 0,
              "task_hours": 0.0, "runtime_hours": 0.0, "mileage_km": 0.0,
              "reminders": 0}
    for row in rows:
        totals["reached"] += row["totals"].get("reached", 0)
        totals["running"] += row["totals"].get("running", 0)
        totals["abnormal"] += row["totals"].get("abnormal", 0)
        totals["online"] += 1 if row["counters"].get("online") else 0
        totals["alerts"] += row["counters"].get("alerts_active", 0)
        totals["reminders"] += len([r for r in row.get("reminders", [])
                                    if not r.get("acked_at")])
        totals["task_hours"] += row["counters"].get("task_hours", 0) or 0
        totals["mileage_km"] += row["counters"].get("mileage_km", 0) or 0
    totals["task_hours"] = round(totals["task_hours"], 1)
    totals["runtime_hours"] = totals["task_hours"]
    totals["mileage_km"] = round(totals["mileage_km"], 1)
    return {"vehicles": rows, "totals": totals, "refreshed_at": now_iso(),
            "history_db": str(HISTORY_DB), "history_ok": history.available()}


DAILY_ITEM_CODE = "CL-08"
DAILY_CUTOFF_HOUR = 17


def daily_clean_board(day=None):
    now = datetime.now(CST)
    day = day or now.date().isoformat()
    records = store.daily_clean_for_day(day)
    settings = store.daily_clean_settings_map()
    items = []
    enabled_count = done_count = 0
    for vehicle in store.list_vehicles():
        sn = vehicle["sn"]
        enabled = settings.get(sn, True)
        record = records.get(sn)
        if enabled:
            enabled_count += 1
            if record:
                done_count += 1
        items.append({"sn": sn, "model": vehicle.get("model", ""),
                      "ip": vehicle.get("ip", ""), "enabled": enabled,
                      "record": record})
    return {"day": day, "today": now.date().isoformat(),
            "cutoff": "%02d:00" % DAILY_CUTOFF_HOUR,
            "after_cutoff": now.hour >= DAILY_CUTOFF_HOUR,
            "enabled_count": enabled_count, "done_count": done_count,
            "items": items}


def daily_clean_status():
    now = datetime.now(CST)
    day = now.date().isoformat()
    records = store.daily_clean_for_day(day)
    settings = store.daily_clean_settings_map()
    missing = []
    for vehicle in store.list_vehicles():
        sn = vehicle["sn"]
        if settings.get(sn, True) and sn not in records:
            missing.append(sn)
    return {"day": day, "cutoff": "%02d:00" % DAILY_CUTOFF_HOUR,
            "after_cutoff": now.hour >= DAILY_CUTOFF_HOUR, "missing": missing}


def work_order_payload(row):
    data = dict(row)
    try:
        data["detail"] = json.loads(data.get("detail") or "{}")
    except (ValueError, TypeError):
        data["detail"] = {}
    return data


def work_order_options(sn=""):
    result = {"platform_ready": workorders.available(), "sn": sn}
    if not workorders.available():
        result["error"] = "未配置研发平台令牌（PLATFORM_TOKEN）"
        return result
    try:
        versions = workorders.test_versions()
        result["test_versions"] = versions
        result["default_test_version_id"] = workorders.default_test_version_id(versions)
        result["assignees"] = workorders.assignees()
    except workorders.PlatformError as exc:
        result["error"] = str(exc)
    if sn:
        vehicle = store.get_vehicle(sn)
        if not vehicle:
            result["robot"] = {"sn": sn, "vehicle_id": "", "cached": False,
                               "found": False}
        else:
            cached = store.get_vehicle_id(sn)
            vehicle_id = cached or workorders.robot_vehicle_id(vehicle.get("ip", ""))
            if vehicle_id and not cached:
                store.set_vehicle_id(sn, vehicle_id)
            result["robot"] = {"sn": sn, "vehicle_id": vehicle_id,
                               "cached": bool(cached),
                               "found": bool(vehicle_id)}
    return result


def parse_items_param(query):
    return (query.get("sn", [""])[0], query.get("item", [""])[0],
            int(query.get("limit", ["200"])[0] or 200))


class Handler(BaseHTTPRequestHandler):
    server_version = "EnduranceTest/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    # -- helpers -----------------------------------------------------------
    def send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, status, message):
        self.send_json({"error": message}, status)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("请求体不是合法 JSON")

    def send_file(self, path, content_type=None, download_name=None):
        path = Path(path)
        if not path.is_file():
            self.send_error(404)
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type",
                         content_type or mimetypes.guess_type(str(path))[0]
                         or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        if download_name:
            self.send_header("Content-Disposition",
                             f'attachment; filename="{download_name}"')
        self.end_headers()
        self.wfile.write(data)

    def send_html(self, text, status=200):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, location, status=302):
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def prefix(self):
        raw = self.headers.get("X-Forwarded-Prefix") or ""
        return raw.rstrip("/") if raw.startswith("/") else ""

    def url(self, path):
        return self.prefix() + path

    def safe_next(self, value):
        value = str(value or "/")
        if not value.startswith("/") or value.startswith("//") or value.startswith("/login"):
            return "/"
        return value

    def current_user(self):
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return None
        morsel = cookie.get(AUTH_COOKIE)
        return AUTH.verify(morsel.value) if morsel else None

    def authed(self):
        return bool(self.current_user())

    def origin_ok(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("Host", "")
        return origin in (f"http://{host}", f"https://{host}")

    def login_page(self, query, status=200, error=""):
        if status == 200 and self.authed():
            return self.redirect(self.url(self.safe_next(query.get("next", ["/"])[0])))
        template = (WEB / "login.html").read_text(encoding="utf-8")
        error_html = (f'<div class="login-error">{html_lib.escape(error)}</div>'
                      if error else "")
        body = (template.replace("{{ERROR}}", error_html)
                .replace("{{NEXT}}", html_lib.escape(
                    self.safe_next(query.get("next", ["/"])[0]))))
        return self.send_html(body, status)

    def password_page(self, error="", status=200):
        user = self.current_user()
        if not user:
            return self.redirect(self.url("/login?next=%2Fpassword"))
        template = (WEB / "password.html").read_text(encoding="utf-8")
        error_html = (f'<div class="login-error">{html_lib.escape(error)}</div>'
                      if error else "")
        body = (template.replace("{{ERROR}}", error_html)
                .replace("{{USER}}", html_lib.escape(user)))
        return self.send_html(body, status)

    def handle_password_change(self):
        user = self.current_user()
        if not user:
            return self.send_error_json(401, "请先登录")
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 65536:
            return self.password_page("请求无效", 400)
        raw = self.rfile.read(length)
        ctype = self.headers.get("Content-Type", "")
        try:
            if "application/json" in ctype:
                data = json.loads(raw.decode("utf-8"))
            else:
                parsed = parse_qs(raw.decode("utf-8", "ignore"))
                data = {k: v[0] for k, v in parsed.items()}
        except (ValueError, UnicodeDecodeError):
            return self.password_page("请求无效", 400)
        current = str(data.get("current", ""))
        new = str(data.get("new", ""))
        confirm = str(data.get("confirm", ""))
        if not AUTH.check(user, current):
            return self.password_page("当前密码不正确", 400)
        if len(new) < 8:
            return self.password_page("新密码至少 8 位", 400)
        if new != confirm:
            return self.password_page("两次输入的新密码不一致", 400)
        if new == current:
            return self.password_page("新密码不能与当前密码相同", 400)
        store.set_password(user, hash_password(new))
        return self.redirect(self.url("/?password_changed=1"), 303)

    def handle_login(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 65536:
            return self.login_page({}, 400, "请求无效")
        raw = self.rfile.read(length)
        ctype = self.headers.get("Content-Type", "")
        try:
            if "application/json" in ctype:
                data = json.loads(raw.decode("utf-8"))
            else:
                parsed = parse_qs(raw.decode("utf-8", "ignore"))
                data = {k: v[0] for k, v in parsed.items()}
        except (ValueError, UnicodeDecodeError):
            return self.login_page({}, 400, "请求无效")
        ip = self.client_address[0]
        wait = AUTH.blocked(ip)
        if wait:
            return self.login_page({}, 429, f"尝试次数过多，请 {wait} 秒后再试")
        username = str(data.get("username", ""))
        if AUTH.check(username, data.get("password", "")):
            AUTH.succeed(ip)
            AUTH.touch_login(username)
            token = AUTH.issue(username)
            self.send_response(303)
            self.send_header(
                "Set-Cookie",
                f"{AUTH_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; "
                f"Max-Age={AUTH_TTL}")
            self.send_header("Location", self.url(
                self.safe_next(data.get("next", "/"))))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        AUTH.fail(ip)
        try:
            nxt = self.safe_next(data.get("next", "/"))
        except Exception:
            nxt = "/"
        return self.login_page({"next": [nxt]}, 401, "账号或密码不正确")

    def logout(self):
        self.send_response(303)
        self.send_header("Set-Cookie",
                         f"{AUTH_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0")
        self.send_header("Location", self.url("/login"))
        self.send_header("Content-Length", "0")
        self.end_headers()

    # -- routing -----------------------------------------------------------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)
        try:
            if path == "/login":
                return self.login_page(query)
            if path == "/logout":
                return self.logout()
            if path == "/health":
                return self.send_json({"ok": True, "time": now_iso(),
                                       "history_db": str(HISTORY_DB),
                                       "history_ok": history.available()})
            if path == "/style.css":
                return self.send_file(WEB / "style.css")
            if not self.authed():
                if path.startswith("/api/"):
                    return self.send_error_json(401, "请先登录")
                nxt = path + ("?" + parsed.query if parsed.query else "")
                return self.redirect(self.url(
                    "/login?next=" + quote(nxt, safe="")))
            if path in ("/", "/index.html"):
                return self.send_file(WEB / "index.html")
            if path == "/vehicle":
                return self.send_file(WEB / "vehicle.html")
            if path == "/records":
                return self.send_file(WEB / "records.html")
            if path == "/manage":
                return self.send_file(WEB / "manage.html")
            if path == "/catalog":
                return self.send_file(WEB / "catalog.html")
            if path == "/daily-clean":
                return self.send_file(WEB / "daily.html")
            if path == "/workorders":
                return self.send_file(WEB / "workorders.html")
            if path == "/style.css":
                return self.send_file(WEB / "style.css")
            if path == "/app.js":
                return self.send_file(WEB / "app.js")
            if path.startswith("/photos/"):
                return self.send_photo(path[len("/photos/"):])
            if path == "/health":
                return self.send_json({"ok": True, "time": now_iso(),
                                       "history_db": str(HISTORY_DB),
                                       "history_ok": history.available()})
            if path == "/password":
                return self.password_page()
            if path == "/api/me":
                user = self.current_user()
                row = AUTH.get_user(user) or {}
                return self.send_json({"username": user,
                                       "password_changed": bool(row.get("password_changed"))})
            if path == "/api/catalog":
                return self.send_json(CATALOG)
            if path == "/api/collector":
                return self.send_json(COLLECTOR.status())
            if path == "/api/levelwatch":
                return self.send_json({"last_run": LEVELWATCHER.last_run,
                                       "last_error": LEVELWATCHER.last_error,
                                       "interval": LEVELWATCHER.interval})
            if path == "/api/summary":
                return self.send_json(summary())
            if path == "/api/daily-clean":
                return self.send_json(daily_clean_board())
            if path == "/api/daily-clean/status":
                return self.send_json(daily_clean_status())
            if path == "/api/daily-clean/history":
                sn = query.get("sn", [""])[0]
                limit = int(query.get("limit", ["60"])[0] or 60)
                return self.send_json({
                    "records": store.daily_clean_history(sn or None, limit)})
            if path == "/api/work-orders/options":
                sn = query.get("sn", [""])[0]
                return self.send_json(work_order_options(sn))
            if path == "/api/work-orders/assignees":
                try:
                    return self.send_json({"assignees": workorders.assignees()})
                except workorders.PlatformError as exc:
                    return self.send_error_json(502, str(exc))
            if path == "/api/work-orders":
                sn = query.get("sn", [""])[0]
                return self.send_json({"items": store.work_order_list(sn or None)})
            match = re.fullmatch(r"/api/work-orders/([^/]+)", path)
            if match:
                work_order_id = match.group(1)
                row = store.work_order_get(work_order_id)
                if not row:
                    return self.send_error_json(404, "工单不存在")
                sync_error = ""
                try:
                    detail = workorders.get_work_order(work_order_id)
                    row = store.work_order_save(row["sn"], detail)
                except workorders.PlatformError as exc:
                    sync_error = str(exc)
                payload = work_order_payload(row)
                payload["sync_error"] = sync_error
                return self.send_json(payload)
            if path == "/api/vehicles":
                return self.send_json({"vehicles": store.list_vehicles()})
            if path == "/api/gantt":
                sn = query.get("sn", [""])[0]
                date_text = query.get("date", [""])[0] or                     datetime.now(CST).date().isoformat()
                vehicle = store.get_vehicle(sn)
                if not vehicle:
                    return self.send_error_json(404, "车辆未登记")
                try:
                    datetime.strptime(date_text, "%Y-%m-%d")
                except ValueError:
                    return self.send_error_json(400, "日期格式应为 YYYY-MM-DD")
                return self.send_json(gantt.build(
                    store, history, sn, vehicle.get("ip") or "", date_text))
            if path == "/api/records/deleted":
                sn = query.get("sn", [""])[0]
                return self.send_json({
                    "deletions": store.list_record_deletions(sn or None),
                    "result_labels": RESULT_LABELS})
            if path == "/api/reminders":
                sn = query.get("sn", [""])[0]
                open_only = query.get("open", [""])[0] in ("1", "true")
                return self.send_json({
                    "reminders": store.list_photo_reminders(sn or None, open_only),
                    "photo_item_count": len(PHOTO_ITEM_CODES)})
            if path == "/api/records":
                sn, item, limit = parse_items_param(query)
                records = store.list_records(sn, item, limit)
                return self.send_json({"records": records,
                                       "result_labels": RESULT_LABELS})
            if path == "/api/export.csv":
                sn = query.get("sn", [""])[0]
                if not sn:
                    return self.send_error_json(400, "缺少 sn")
                vehicle = store.get_vehicle(sn)
                if not vehicle:
                    return self.send_error_json(404, "车辆未登记")
                csv_text = exporter.vehicle_csv(CATALOG, vehicle_detail(vehicle))
                body = csv_text.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition",
                                 f'attachment; filename="endurance-{sn}.csv"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return self.wfile.write(body)
            match = re.fullmatch(r"/api/vehicles/([^/]+)", path)
            if match:
                sn = match.group(1)
                vehicle = store.get_vehicle(sn)
                if not vehicle:
                    return self.send_error_json(404, "车辆未登记")
                return self.send_json(vehicle_detail(vehicle))
            return self.send_error_json(404, "not found")
        except Exception:
            traceback.print_exc()
            return self.send_error_json(500, "服务器内部错误")

    def do_POST(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            if not self.origin_ok():
                return self.send_error_json(403, "非法来源")
            if path == "/login":
                return self.handle_login()
            if path == "/logout":
                return self.logout()
            if path == "/password":
                return self.handle_password_change()
            match = re.fullmatch(r"/api/reminders/(\d+)/ack", path)
            if match:
                body = self.read_json()
                ok = store.ack_photo_reminder(int(match.group(1)),
                                              body.get("operator", "") or
                                              (self.current_user() or ""))
                if not ok:
                    return self.send_error_json(404, "提醒不存在或已处理")
                return self.send_json({"ok": True})
            if not self.authed():
                return self.send_error_json(401, "请先登录")
            if path == "/api/vehicles":
                body = self.read_json()
                vehicle = store.save_vehicle(
                    body.get("sn", ""), body.get("model", ""),
                    body.get("ip", ""), body.get("start_date", ""),
                    body.get("note", ""))
                return self.send_json(vehicle, 201)
            if path == "/api/collect":
                import threading
                threading.Thread(target=COLLECTOR.collect_all, daemon=True).start()
                return self.send_json({"started": True}, 202)
            if path == "/api/daily-clean":
                return self.handle_daily_clean()
            if path == "/api/daily-clean/settings":
                body = self.read_json()
                sn = str(body.get("sn", "")).strip()
                if not store.get_vehicle(sn):
                    return self.send_error_json(404, "车辆未登记")
                enabled = store.daily_clean_set_enabled(
                    sn, bool(body.get("enabled", True)))
                return self.send_json({"sn": sn, "enabled": enabled})
            if path == "/api/work-orders":
                return self.handle_create_work_order()
            match = re.fullmatch(r"/api/work-orders/([^/]+)/dispatch", path)
            if match:
                return self.handle_dispatch_work_order(match.group(1))
            if path == "/api/gantt":
                sn = query.get("sn", [""])[0]
                date_text = query.get("date", [""])[0] or                     datetime.now(CST).date().isoformat()
                vehicle = store.get_vehicle(sn)
                if not vehicle:
                    return self.send_error_json(404, "车辆未登记")
                try:
                    datetime.strptime(date_text, "%Y-%m-%d")
                except ValueError:
                    return self.send_error_json(400, "日期格式应为 YYYY-MM-DD")
                return self.send_json(gantt.build(
                    store, history, sn, vehicle.get("ip") or "", date_text))
            if path == "/api/records/deleted":
                sn = query.get("sn", [""])[0]
                return self.send_json({
                    "deletions": store.list_record_deletions(sn or None),
                    "result_labels": RESULT_LABELS})
            if path == "/api/reminders":
                sn = query.get("sn", [""])[0]
                open_only = query.get("open", [""])[0] in ("1", "true")
                return self.send_json({
                    "reminders": store.list_photo_reminders(sn or None, open_only),
                    "photo_item_count": len(PHOTO_ITEM_CODES)})
            if path == "/api/records":
                body = self.read_json()
                photo = ""
                data_url = body.get("photo", "")
                if data_url:
                    photo = self.save_photo(body.get("sn", ""),
                                            body.get("item_code", ""), data_url)
                record = store.add_record(
                    body.get("sn", ""), body.get("item_code", ""),
                    body.get("checked_on", ""), body.get("result", ""),
                    body.get("note", ""), photo, body.get("operator", ""))
                return self.send_json(record, 201)
            return self.send_error_json(404, "not found")
        except ValueError as exc:
            return self.send_error_json(400, str(exc))
        except Exception:
            traceback.print_exc()
            return self.send_error_json(500, "服务器内部错误")

    def do_PATCH(self):
        path = unquote(urlparse(self.path).path)
        if not self.origin_ok():
            return self.send_error_json(403, "非法来源")
        if not self.authed():
            return self.send_error_json(401, "请先登录")
        match = re.fullmatch(r"/api/vehicles/([^/]+)", path)
        if not match:
            return self.send_error_json(404, "not found")
        try:
            existing = store.get_vehicle(match.group(1))
            if not existing:
                return self.send_error_json(404, "车辆未登记")
            body = self.read_json()
            merged = {**existing, **body}
            vehicle = store.save_vehicle(
                existing["sn"], merged.get("model", ""), merged.get("ip", ""),
                merged.get("start_date", ""), merged.get("note", ""))
            return self.send_json(vehicle)
        except ValueError as exc:
            return self.send_error_json(400, str(exc))
        except Exception:
            traceback.print_exc()
            return self.send_error_json(500, "服务器内部错误")

    def do_DELETE(self):
        path = unquote(urlparse(self.path).path)
        if not self.origin_ok():
            return self.send_error_json(403, "非法来源")
        if not self.authed():
            return self.send_error_json(401, "请先登录")
        try:
            match = re.fullmatch(r"/api/vehicles/([^/]+)", path)
            if match:
                if not store.delete_vehicle(match.group(1)):
                    return self.send_error_json(404, "车辆未登记")
                return self.send_json({"ok": True})
            match = re.fullmatch(r"/api/records/(\d+)", path)
            if match:
                try:
                    body = self.read_json()
                except ValueError:
                    body = {}
                reason = str(body.get("reason", "")).strip()
                if not reason:
                    return self.send_error_json(400, "请填写删除原因")
                try:
                    deleted = store.delete_record(
                        int(match.group(1)), reason,
                        self.current_user() or body.get("operator", ""))
                except ValueError as exc:
                    return self.send_error_json(400, str(exc))
                if not deleted:
                    return self.send_error_json(404, "记录不存在")
                return self.send_json({"ok": True})
            return self.send_error_json(404, "not found")
        except Exception:
            traceback.print_exc()
            return self.send_error_json(500, "服务器内部错误")

    # -- daily clean -------------------------------------------------------
    def handle_daily_clean(self):
        body = self.read_json()
        sn = str(body.get("sn", "")).strip()
        operator = str(body.get("operator", "")).strip()
        note = str(body.get("note", "")).strip()
        photo = body.get("photo") or ""
        if not sn:
            raise ValueError("缺少车号")
        if not store.get_vehicle(sn):
            return self.send_error_json(404, "车辆未登记")
        now = datetime.now(CST)
        today = now.date().isoformat()
        requested_day = str(body.get("day", "") or today)
        if requested_day != today:
            raise ValueError("只能登记当天记录，不能跨天补录")
        if not operator:
            raise ValueError("请填写执行人姓名")
        existing = store.daily_clean_get(sn, today)
        if not existing and not photo:
            raise ValueError("请上传照片")
        photo_name = existing["photo"] if existing else ""
        if photo:
            photo_name = self.save_photo(sn, "DAILY", photo)
        record = store.daily_clean_upsert(
            sn, today, photo_name, note, operator, DAILY_ITEM_CODE)
        if existing and photo and existing["photo"] and existing["photo"] != photo_name:
            try:
                (PHOTO_DIR / Path(existing["photo"]).name).unlink(missing_ok=True)
            except OSError:
                pass
        return self.send_json(record, 201 if not existing else 200)

    # -- R&D work orders ---------------------------------------------------
    def handle_create_work_order(self):
        body = self.read_json()
        sn = str(body.get("sn", "")).strip()
        title = str(body.get("title", "")).strip()
        description = str(body.get("description", "")).strip()
        reporter_name = str(body.get("reporter_name", "")).strip()
        test_version_id = str(body.get("test_version_id", "")).strip()
        current_version = str(body.get("current_version", "")).strip()
        manual_robot_id = str(body.get("robot_id", "")).strip()
        if not sn:
            raise ValueError("缺少车号")
        vehicle = store.get_vehicle(sn)
        if not vehicle:
            return self.send_error_json(404, "车辆未登记")
        if not title:
            raise ValueError("请填写标题")
        if not description:
            raise ValueError("请填写现场现象")
        if not reporter_name:
            raise ValueError("请填写填表人姓名")
        if not test_version_id:
            raise ValueError("请选择绑定版本测试")
        robot_id = manual_robot_id or store.get_vehicle_id(sn)
        if not robot_id:
            robot_id = workorders.robot_vehicle_id(vehicle.get("ip", ""))
            if robot_id:
                store.set_vehicle_id(sn, robot_id)
        if not robot_id:
            return self.send_error_json(
                400, "机器人离线，暂时取不到编号；请手动填写完整的 vehicle_id")
        if not re.fullmatch(r"[0-9A-Za-z_-]{6,40}", robot_id):
            raise ValueError("机器人编号格式不正确，请填写完整的 vehicle_id")
        try:
            versions = workorders.test_versions()
        except workorders.PlatformError as exc:
            return self.send_error_json(502, str(exc))
        version = next((v for v in versions if v["id"] == test_version_id), None)
        if not version:
            raise ValueError("绑定的版本测试不存在")
        if not current_version:
            current_version = version["version"]
        reporter = (reporter_name if reporter_name.startswith("耐久测试-")
                    else "耐久测试-" + reporter_name)
        payload = {
            "source": workorders.SOURCE_TEST_FEEDBACK,
            "title": title,
            "reporter": reporter,
            "description": description,
            "robot_ids": [robot_id],
            "current_version": current_version,
            "test_version_id": test_version_id,
        }
        try:
            detail = workorders.create_work_order(payload)
        except workorders.PlatformError as exc:
            return self.send_error_json(502, str(exc))
        label = version["version"]
        if version.get("label"):
            label = "%s · %s" % (version["version"], version["label"])
        row = store.work_order_save(
            sn, detail, test_version_id=test_version_id,
            test_version_label=label)
        if manual_robot_id and store.get_vehicle_id(sn) != manual_robot_id:
            store.set_vehicle_id(sn, manual_robot_id)
        return self.send_json(work_order_payload(row), 201)

    def handle_dispatch_work_order(self, work_order_id):
        row = store.work_order_get(work_order_id)
        if not row:
            return self.send_error_json(404, "工单不存在")
        body = self.read_json()
        subject = str(body.get("subject", "")).strip()
        if not subject:
            raise ValueError("请选择接收人")
        try:
            workorders.dispatch_node(work_order_id, [subject])
            detail = workorders.get_work_order(work_order_id)
        except workorders.PlatformError as exc:
            return self.send_error_json(502, str(exc))
        row = store.work_order_save(row["sn"], detail)
        payload = work_order_payload(row)
        payload["sync_error"] = ""
        return self.send_json(payload)

    # -- photos ------------------------------------------------------------
    def save_photo(self, sn, item_code, data_url):
        match = re.match(r"data:image/(jpeg|jpg|png|webp);base64,(.+)", data_url,
                         re.S)
        if not match:
            raise ValueError("照片格式不支持，请上传 JPEG/PNG/WebP")
        try:
            blob = base64.b64decode(match.group(2), validate=True)
        except Exception:
            raise ValueError("照片解码失败")
        if len(blob) > PHOTO_MAX:
            raise ValueError("照片超过 8MB，请压缩后重试")
        ext = "jpg" if match.group(1) in ("jpeg", "jpg") else match.group(1)
        safe_sn = re.sub(r"[^0-9A-Za-z_-]", "_", sn or "unknown")[:24]
        safe_item = re.sub(r"[^0-9A-Za-z_-]", "_", item_code or "item")[:16]
        stamp = datetime.now(CST).strftime("%Y%m%d%H%M%S")
        name = f"{safe_sn}-{safe_item}-{stamp}-{secrets.token_hex(3)}.{ext}"
        (PHOTO_DIR / name).write_bytes(blob)
        return name

    def send_photo(self, name):
        name = Path(name).name
        if not re.fullmatch(r"[0-9A-Za-z._-]+\.(jpg|jpeg|png|webp)", name):
            return self.send_error(404)
        return self.send_file(PHOTO_DIR / name)


def main():
    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    if os.environ.get("ENDURANCE_LEVELWATCH", "1") != "0":
        LEVELWATCHER.start()
        print("  levelwatch: started (every 300s)")
    if os.environ.get("ENDURANCE_COLLECT", "1") != "0" and robotlogs.available():
        COLLECTOR.start()
        print("  collector : started (every 3600s / 1h)")
    else:
        print("  collector : disabled (no ROBOT_ROOT_PASSWORD / ENDURANCE_COLLECT=0)")
    print(f"endurance-test dashboard on http://{HOST}:{PORT}")
    print(f"  data      : {DATA_DIR}")
    print(f"  history.db: {HISTORY_DB} ({'found' if history.available() else 'missing'})")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()


if __name__ == "__main__":
    main()
