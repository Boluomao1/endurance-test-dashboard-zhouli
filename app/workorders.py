"""R&D work-order platform client (stdlib only).

Credentials come from the environment so the token never lives in the repo:

    PLATFORM_BASE   default https://platform.winnerobot.com:9441
    PLATFORM_TOKEN  personal access token (Bearer)

Only the endpoints needed by the dashboard are wrapped here.  The platform's
work-order list endpoint returns thousands of rows (several MB) and ignores
filter parameters, so the dashboard keeps its own local index of the tickets
it created and refreshes them one by one.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE = "https://platform.winnerobot.com:9441"
SOURCE_TEST_FEEDBACK = "test_feedback"
REQUEST_TIMEOUT = 20
WRITE_TIMEOUT = 40
ROBOT_TIMEOUT = 6


class PlatformError(RuntimeError):
    """Raised when the R&D platform cannot be reached or rejects a call."""


def config():
    base = (os.environ.get("PLATFORM_BASE") or DEFAULT_BASE).strip().rstrip("/")
    token = (os.environ.get("PLATFORM_TOKEN") or "").strip()
    return base, token


def available():
    return bool(config()[1])


def _detail_message(raw):
    text = (raw or b"").decode("utf-8", "ignore")
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return text.strip()[:200] or "平台返回错误"
    if isinstance(data, dict):
        detail = data.get("detail")
        if isinstance(detail, str):
            return detail
        if isinstance(detail, list):
            parts = []
            for item in detail:
                if isinstance(item, dict):
                    loc = ".".join(str(x) for x in (item.get("loc") or []))
                    msg = item.get("msg") or ""
                    parts.append((loc + ": " + msg).strip(": ") if loc else msg)
                else:
                    parts.append(str(item))
            return "；".join(p for p in parts if p) or "请求参数不正确"
        for key in ("error", "message", "msg"):
            if data.get(key):
                return str(data[key])
    return text.strip()[:200] or "平台返回错误"


def _request(path, method="GET", payload=None, timeout=REQUEST_TIMEOUT):
    base, token = config()
    if not token:
        raise PlatformError("未配置研发平台令牌，请设置环境变量 PLATFORM_TOKEN")
    headers = {"Accept": "application/json", "Authorization": "Bearer " + token}
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise PlatformError("研发平台返回 %s：%s" % (exc.code, _detail_message(exc.read())))
    except urllib.error.URLError as exc:
        raise PlatformError("连不上研发平台：%s" % (exc.reason,))
    except Exception as exc:  # noqa: BLE001 - surface a readable message
        raise PlatformError("调用研发平台失败：%s" % (exc,))
    try:
        return json.loads(raw.decode("utf-8", "ignore"))
    except (ValueError, UnicodeDecodeError):
        raise PlatformError("研发平台返回了无法解析的内容")


def test_type_label(test_type):
    return {"formal": "正式版本测试", "development": "开发版本测试"}.get(
        str(test_type or ""), str(test_type or ""))


def test_versions():
    data = _request("/api/test-versions")
    out = []
    for item in data.get("items") or []:
        test_type = item.get("test_type") or ""
        out.append({
            "id": item.get("id") or "",
            "version": item.get("version") or "",
            "test_type": test_type,
            "label": test_type_label(test_type),
            "validity_status": item.get("validity_status") or "",
        })
    return out


def default_test_version_id(versions):
    for item in versions:
        if item["test_type"] == "formal" and item["validity_status"] == "active":
            return item["id"]
    for item in versions:
        if item["validity_status"] == "active":
            return item["id"]
    return versions[0]["id"] if versions else ""


def assignees():
    data = _request("/api/work-orders/assignees")
    out = []
    for item in data.get("items") or []:
        if item.get("disabled"):
            continue
        display = item.get("display_name") or item.get("username") or ""
        out.append({
            "subject": item.get("subject") or "",
            "username": item.get("username") or "",
            "display_name": display,
            "function": item.get("function") or "",
            "department": item.get("department") or "",
            "role": item.get("role") or "",
        })
    return out


def create_work_order(payload):
    return _request("/api/work-orders", method="POST", payload=payload,
                    timeout=WRITE_TIMEOUT)


def get_work_order(work_order_id):
    path = "/api/work-orders/" + urllib.parse.quote(str(work_order_id), safe="")
    return _request(path)


def dispatch_node(work_order_id, subjects):
    path = ("/api/work-orders/" + urllib.parse.quote(str(work_order_id), safe="")
            + "/nodes")
    return _request(path, method="POST", payload={"subjects": list(subjects)},
                    timeout=WRITE_TIMEOUT)


def robot_vehicle_id(ip):
    """Read the platform vehicle id straight from the robot's 62004 service."""
    ip = (ip or "").strip()
    if not ip:
        return ""
    url = "http://%s:62004/api/vehicle/info" % ip
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=ROBOT_TIMEOUT) as resp:
            payload = json.loads(resp.read().decode("utf-8", "ignore"))
    except Exception:  # noqa: BLE001 - offline robot is an expected case
        return ""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return ""
    return str(data.get("vehicle_id") or "").strip()
