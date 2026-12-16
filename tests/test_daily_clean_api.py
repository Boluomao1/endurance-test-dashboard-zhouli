import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import make_demo_history  # noqa: E402

PNG_1PX = ("data:image/png;base64,"
           "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4"
           "nGP4z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==")


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class DailyCleanApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.data = Path(cls.tmp.name) / "data"
        cls.history = Path(cls.tmp.name) / "history.db"
        make_demo_history.build(cls.history)
        cls.port = free_port()
        env = dict(os.environ)
        env.update({
            "ENDURANCE_DATA_DIR": str(cls.data),
            "ENDURANCE_HISTORY_DB": str(cls.history),
            "ENDURANCE_PORT": str(cls.port),
            "ENDURANCE_HOST": "127.0.0.1",
            "ENDURANCE_PASSWORD": "testpass",
            "ENDURANCE_COLLECT": "0",
            "ENDURANCE_LEVELWATCH": "0",
        })
        env.pop("PLATFORM_TOKEN", None)
        cls.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "app" / "server.py")],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.cookie = ""
        for _ in range(100):
            try:
                cls.get("/health")
                break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("server did not start")
        cls._login()

    @classmethod
    def _login(cls):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        opener = urllib.request.build_opener(NoRedirect)
        payload = json.dumps({"username": "admin", "password": "testpass"}).encode()
        req = urllib.request.Request(
            cls.base + "/login", data=payload, method="POST",
            headers={"Content-Type": "application/json"})
        try:
            opener.open(req, timeout=5)
        except urllib.error.HTTPError as exc:
            cookie = exc.headers.get("Set-Cookie") or ""
            cls.cookie = cookie.split(";")[0]
        assert cls.cookie.startswith("endurance_session="), cls.cookie

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=10)
        cls.tmp.cleanup()

    @classmethod
    def get(cls, path):
        headers = {"Cookie": cls.cookie} if cls.cookie else {}
        req = urllib.request.Request(cls.base + path, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, res.read(), res.headers

    @classmethod
    def call(cls, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {"Content-Type": "application/json"}
        if cls.cookie:
            headers["Cookie"] = cls.cookie
        req = urllib.request.Request(cls.base + path, data=data, method=method,
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, json.loads(res.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_daily_clean_flow(self):
        status, _ = self.call("POST", "/api/vehicles", {"sn": "884", "start_date": "2026-12-14"})
        self.assertEqual(status, 201)

        status, board = self.call("GET", "/api/daily-clean")
        self.assertEqual(status, 200)
        item = [i for i in board["items"] if i["sn"] == "884"][0]
        self.assertTrue(item["enabled"])
        self.assertIsNone(item["record"])
        self.assertEqual(board["cutoff"], "17:00")

        # photo is required for the first save
        status, body = self.call("POST", "/api/daily-clean",
                                 {"sn": "884", "operator": "张三", "photo": ""})
        self.assertEqual(status, 400)
        self.assertIn("照片", body["error"])

        # operator is required even with a photo
        status, _ = self.call("POST", "/api/daily-clean",
                              {"sn": "884", "operator": "", "photo": PNG_1PX})
        self.assertEqual(status, 400)

        status, record = self.call("POST", "/api/daily-clean", {
            "sn": "884", "operator": "张三", "note": "首次", "photo": PNG_1PX})
        self.assertEqual(status, 201)
        self.assertTrue(record["photo"].endswith(".png"))
        self.assertEqual(record["day"], board["day"])
        first_photo = record["photo"]
        status, body, headers = self.get(f"/photos/{first_photo}")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/png")

        # same-day update may keep the existing photo
        status, record = self.call("POST", "/api/daily-clean", {
            "sn": "884", "operator": "李四", "note": "修改后", "photo": ""})
        self.assertEqual(status, 200)
        self.assertEqual(record["photo"], first_photo)
        self.assertEqual(record["operator"], "李四")
        self.assertEqual(record["note"], "修改后")

        # cross-day backfill is rejected
        status, body = self.call("POST", "/api/daily-clean", {
            "sn": "884", "day": "2026-12-01", "operator": "张三", "photo": PNG_1PX})
        self.assertEqual(status, 400)
        self.assertIn("跨天", body["error"])

        status, data = self.call("GET", "/api/daily-clean/history?sn=884")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["records"]), 1)
        self.assertEqual(data["records"][0]["note"], "修改后")

        # completing the record removes the vehicle from the missing list
        status, st = self.call("GET", "/api/daily-clean/status")
        self.assertEqual(status, 200)
        self.assertNotIn("884", st["missing"])

        # disabling the switch excludes the vehicle from the requirement
        status, body = self.call("POST", "/api/daily-clean/settings",
                                 {"sn": "884", "enabled": False})
        self.assertEqual(status, 200)
        self.assertFalse(body["enabled"])
        status, board = self.call("GET", "/api/daily-clean")
        item = [i for i in board["items"] if i["sn"] == "884"][0]
        self.assertFalse(item["enabled"])
        self.assertEqual(board["enabled_count"], 0)
        status, body = self.call("POST", "/api/daily-clean/settings",
                                 {"sn": "884", "enabled": True})
        self.assertTrue(body["enabled"])

    def test_new_pages_exist(self):
        for path, needle in (("/daily-clean", "日清"), ("/workorders", "软件问题")):
            status, body, _ = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertIn(needle.encode("utf-8"), body, path)

    def test_work_order_endpoints_without_platform(self):
        self.call("POST", "/api/vehicles", {"sn": "885"})
        status, options = self.call("GET", "/api/work-orders/options?sn=885")
        self.assertEqual(status, 200)
        self.assertFalse(options["platform_ready"])
        self.assertIn("PLATFORM_TOKEN", options.get("error", ""))

        # no ip + no cache + no manual id -> clear offline message, no crash
        status, body = self.call("POST", "/api/work-orders", {
            "sn": "885", "title": "t", "description": "d",
            "reporter_name": "张三", "test_version_id": "TV-1"})
        self.assertEqual(status, 400)
        self.assertIn("离线", body["error"])

        status, data = self.call("GET", "/api/work-orders")
        self.assertEqual(status, 200)
        self.assertEqual(data["items"], [])

        status, _ = self.call("GET", "/api/work-orders/EWO-nope")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
