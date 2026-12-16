import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import make_demo_history  # noqa: E402

STATE = {"detail": None, "created_payload": None, "dispatch": [], "nodes": []}


class FakePlatform(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self):
        return self.headers.get("Authorization") == "Bearer test-token"

    def do_GET(self):
        if not self._auth():
            return self._send({"detail": "unauthorized"}, 401)
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/test-versions":
            return self._send({"items": [
                {"id": "TV-1", "version": "V030601", "test_type": "formal",
                 "validity_status": "active"},
                {"id": "TV-2", "version": "V030600", "test_type": "development",
                 "validity_status": "expired"},
            ]})
        if path == "/api/work-orders/assignees":
            return self._send({"items": [
                {"username": "caijie", "display_name": "蔡杰", "subject": "subj-1",
                 "function": "研发", "department": "", "role": "normal",
                 "disabled": False},
                {"username": "admin", "display_name": "系统管理员", "subject": "subj-0",
                 "function": "", "department": "", "role": "admin", "disabled": False},
                {"username": "gone", "display_name": "停用", "subject": "subj-x",
                 "function": "研发", "department": "", "role": "normal",
                 "disabled": True},
            ]})
        if path == "/api/work-orders/EWO-FAKE-1" and STATE["detail"]:
            return self._send(STATE["detail"])
        return self._send({"detail": "Not Found"}, 404)

    def do_POST(self):
        if not self._auth():
            return self._send({"detail": "unauthorized"}, 401)
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/work-orders":
            STATE["created_payload"] = payload
            detail = {
                "id": "EWO-FAKE-1", "source": payload.get("source"),
                "title": payload.get("title"), "description": payload.get("description"),
                "reporter": payload.get("reporter"),
                "current_version": payload.get("current_version", ""),
                "robot_ids": payload.get("robot_ids", []), "status": "pending",
                "chain_status": "unassigned", "first_receiver": None,
                "active_recipients": [],
                "created_at": "2026-12-16T10:00:00+08:00",
                "updated_at": "2026-12-16T10:00:00+08:00",
                "sla_due_at": "2026-12-18T10:00:00+08:00",
                "created_by": "zhouli", "initiator": "zhouli",
                "events": [{"event_type": "created", "actor": "zhouli",
                            "content": "研发工单已创建",
                            "created_at": "2026-12-16T10:00:00+08:00"}],
            }
            STATE["detail"] = detail
            return self._send(detail)
        if path == "/api/work-orders/EWO-FAKE-1/nodes":
            subjects = payload.get("subjects") or []
            STATE["dispatch"].append(subjects)
            if set(subjects) != {"subj-1"}:
                return self._send({"detail": "请选择有效且不重复的统一账号"}, 400)
            node = {"id": 1, "recipient_name": "蔡杰", "status": "pending"}
            STATE["nodes"].append(node)
            STATE["detail"]["status"] = "in_progress"
            STATE["detail"]["chain_status"] = "in_progress"
            STATE["detail"]["first_receiver"] = "蔡杰"
            STATE["detail"]["active_recipients"] = ["蔡杰"]
            STATE["detail"]["events"].append({
                "event_type": "node_dispatched", "actor": "zhouli",
                "content": json.dumps({"node_id": 1, "recipient": "蔡杰"},
                                      ensure_ascii=False),
                "created_at": "2026-12-16T10:01:00+08:00"})
            return self._send({"items": [node]})
        return self._send({"detail": "Not Found"}, 404)


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class WorkOrderApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        STATE.update({"detail": None, "created_payload": None, "dispatch": [], "nodes": []})
        cls.fake_port = free_port()
        cls.fake = ThreadingHTTPServer(("127.0.0.1", cls.fake_port), FakePlatform)
        threading.Thread(target=cls.fake.serve_forever, daemon=True).start()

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
            "PLATFORM_BASE": f"http://127.0.0.1:{cls.fake_port}",
            "PLATFORM_TOKEN": "test-token",
        })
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
        cls.fake.shutdown()
        cls.fake.server_close()
        cls.tmp.cleanup()

    @classmethod
    def get(cls, path):
        headers = {"Cookie": cls.cookie} if cls.cookie else {}
        req = urllib.request.Request(cls.base + path, headers=headers)
        with urllib.request.urlopen(req, timeout=10) as res:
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
            with urllib.request.urlopen(req, timeout=15) as res:
                return res.status, json.loads(res.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_create_refresh_dispatch(self):
        status, _ = self.call("POST", "/api/vehicles", {"sn": "884"})
        self.assertEqual(status, 201)

        status, options = self.call("GET", "/api/work-orders/options?sn=884")
        self.assertEqual(status, 200)
        self.assertTrue(options["platform_ready"])
        self.assertEqual(len(options["test_versions"]), 2)
        self.assertEqual(options["default_test_version_id"], "TV-1")
        labels = {v["id"]: v["label"] for v in options["test_versions"]}
        self.assertEqual(labels["TV-1"], "正式版本测试")
        self.assertEqual(labels["TV-2"], "开发版本测试")
        # disabled account is filtered out
        self.assertEqual(len(options["assignees"]), 2)
        self.assertFalse(options["robot"]["found"])

        base_payload = {
            "sn": "884", "title": "画图偏移", "description": "现场现象",
            "reporter_name": "张三", "test_version_id": "TV-1",
        }
        # needs a robot id: no ip, no cache, no manual -> offline message
        status, body = self.call("POST", "/api/work-orders", base_payload)
        self.assertEqual(status, 400)
        self.assertIn("离线", body["error"])

        # missing required title
        status, body = self.call("POST", "/api/work-orders", {
            **base_payload, "title": "", "robot_id": "2602000999"})
        self.assertEqual(status, 400)

        # unknown test version
        status, body = self.call("POST", "/api/work-orders", {
            **base_payload, "test_version_id": "TV-404", "robot_id": "2602000999"})
        self.assertEqual(status, 400)
        self.assertIn("版本测试", body["error"])

        # manual robot id fallback works and is sent to the platform
        status, created = self.call("POST", "/api/work-orders", {
            **base_payload, "robot_id": "2602000999"})
        self.assertEqual(status, 201)
        self.assertEqual(created["id"], "EWO-FAKE-1")
        self.assertEqual(created["reporter"], "耐久测试-张三")
        self.assertEqual(created["current_version"], "V030601")
        self.assertEqual(created["test_version_label"], "V030601 · 正式版本测试")
        self.assertEqual(created["robot_id"], "2602000999")
        payload = STATE["created_payload"]
        self.assertEqual(payload["source"], "test_feedback")
        self.assertEqual(payload["robot_ids"], ["2602000999"])
        self.assertEqual(payload["test_version_id"], "TV-1")

        status, data = self.call("GET", "/api/work-orders?sn=884")
        self.assertEqual(status, 200)
        self.assertEqual([i["id"] for i in data["items"]], ["EWO-FAKE-1"])
        self.assertEqual(data["items"][0]["receiver"], "")

        status, detail = self.call("GET", "/api/work-orders/EWO-FAKE-1")
        self.assertEqual(status, 200)
        self.assertEqual(detail["status"], "pending")
        self.assertEqual(detail["sync_error"], "")
        self.assertEqual(len(detail["detail"]["events"]), 1)

        status, assignees = self.call("GET", "/api/work-orders/assignees")
        self.assertEqual(status, 200)
        self.assertEqual([p["subject"] for p in assignees["assignees"]],
                         ["subj-1", "subj-0"])

        status, body = self.call("POST", "/api/work-orders/EWO-FAKE-1/dispatch", {})
        self.assertEqual(status, 400)
        self.assertIn("接收人", body["error"])

        status, dispatched = self.call("POST", "/api/work-orders/EWO-FAKE-1/dispatch",
                                       {"subject": "subj-1"})
        self.assertEqual(status, 200)
        self.assertEqual(dispatched["receiver"], "蔡杰")
        self.assertEqual(dispatched["status"], "in_progress")
        self.assertEqual(STATE["dispatch"][-1], ["subj-1"])

        status, detail = self.call("GET", "/api/work-orders/EWO-FAKE-1")
        self.assertEqual(detail["receiver"], "蔡杰")
        self.assertEqual(len(detail["detail"]["events"]), 2)

        status, _ = self.call("POST", "/api/work-orders/EWO-NOPE/dispatch",
                              {"subject": "subj-1"})
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
