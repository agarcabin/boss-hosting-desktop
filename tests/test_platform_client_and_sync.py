"""Offline end-to-end tests for PlatformClient, cloud AI gateway, telemetry sync, and Sidecar RPC.

Uses a local stdlib ``ThreadingHTTPServer`` implementing the Unified Recruiting Platform
API contract (zero external network calls, zero real credentials, zero BOSS UI touches).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from typing import Any
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

from adapters import boss_electron as be  # noqa: E402
import anomaly_monitor as anomaly_mod  # noqa: E402
import config_provider  # noqa: E402
import electron_greeting_loop as egl  # noqa: E402
from hosting_sidecar import protocol, server as sidecar_server  # noqa: E402
import llm_client  # noqa: E402
import platform_client as pc  # noqa: E402
import secrets_dpapi  # noqa: E402


# ------------------------------------------------------------------ Local Mock Platform Server


class MockPlatformState:
    """In-memory mock matching Unified Recruiting Platform router contracts."""

    def __init__(self, *, subpath_prefix: str = "") -> None:
        self.prefix = subpath_prefix.rstrip("/")
        self.lock = threading.RLock()
        self.whitelist: dict[str, dict[str, Any]] = {
            "示例专员甲": {
                "preset_role": "recruiter",
                "team_id": "一组",
                "is_enabled": True,
                "registered": False,
                "key_masked": "ds****8899",
            },
            "示例主管乙": {
                "preset_role": "recruiting_lead",
                "team_id": "一组",
                "is_enabled": True,
                "registered": False,
                "key_masked": "ds****7766",
            },
        }
        self.users: dict[str, dict[str, Any]] = {
            "demo_lead": {
                "id": 1,
                "username": "demo_lead",
                "password": "demo-password-123",
                "display_name": "示例主管",
                "role": "recruiting_lead",
                "team_id": "一组",
                "team_name": "一组",
                "is_active": True,
                "ai_configured": True,
                "key_masked": "ds****1122",
            },
            "demo_guest": {
                "id": 2,
                "username": "demo_guest",
                "password": "guest-password-123",
                "display_name": "示例游客",
                "role": "guest",
                "team_id": None,
                "team_name": "待分配",
                "is_active": True,
                "ai_configured": False,
                "key_masked": "",
            },
        }
        self.tokens: dict[str, str] = {}
        self.expired_tokens: set[str] = set()
        self.revoked_tokens: set[str] = set()
        self.ai_calls: list[dict[str, Any]] = []
        self.knowledge_calls: list[dict[str, Any]] = []
        self.ai_fail_status: int | None = None
        self.telemetry_fail_status: int | None = None
        self.telemetry_lose_heartbeat_ack = False
        self.review_disk_paused = False
        self.review_upload_attempts = 0
        self.effective_wordbooks_forbidden: bool = False
        self.wordbook_has_personal_override: bool = True
        self.wordbook_published_markdown: str = (
            "# 数控车床操作工\n\n"
            "## 一、列表卡片\n\n### 1. 初筛词库\n数控车床、CNC、加工中心\n\n"
            "### 2. 否决词库\n实习、兼职\n\n"
            "## 二、电子简历\n\n### 1. 初筛词库\nA：数控车床、CNC\nB：量具、图纸\n\n"
            "### 2. 减分词库\n保安、厨师\n\n### 3. 误判复诊\n关\n\n"
            "## 三、其他配置\n"
            "- 单简历查看时间不低于：0 秒\n"
            "- 连续招呼五次后额外休息：0 秒\n"
            "- 同事几天以上可打招呼（填 0 为不判断同事）：0 天\n"
            "- 三句招呼（关闭为单句）：关\n"
            "- 减分至合格线后AI整体复盘：关\n"
            "- 过及格线就进行AI整体复盘：关\n"
            "- 偏好地点筛选：关\n"
        )
        self.wordbook_personal_markdown: str = (
            "# 数控车床操作工（个人草稿）\n\n"
            "## 一、列表卡片\n\n### 1. 初筛词库\n数控车床、五轴加工、CNC\n\n"
            "### 2. 否决词库\n实习、兼职、外卖\n\n"
            "## 二、电子简历\n\n### 1. 初筛词库\nA：数控车床、五轴加工、换模调试\nB：量具、图纸、产线\n\n"
            "### 2. 减分词库\n保安、厨师\n\n### 3. 误判复诊\n关\n\n"
            "## 三、其他配置\n"
            "- 单简历查看时间不低于：0 秒\n"
            "- 连续招呼五次后额外休息：0 秒\n"
            "- 同事几天以上可打招呼（填 0 为不判断同事）：0 天\n"
            "- 三句招呼（关闭为单句）：关\n"
            "- 减分至合格线后AI整体复盘：关\n"
            "- 过及格线就进行AI整体复盘：关\n"
            "- 偏好地点筛选：关\n"
        )
        self.rag_config_override: dict[str, Any] | None = None
        self.mappings: list[dict[str, Any]] = []
        self.sessions: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.candidates: list[dict[str, Any]] = []
        self.assets: list[dict[str, Any]] = []
        self.chats: list[dict[str, Any]] = []
        self.unanswered: list[dict[str, Any]] = []
        self._next_id = 100

    def next_id(self) -> int:
        self._next_id += 1
        return self._next_id

    def ai_profile_for(self, user: dict[str, Any]) -> dict[str, Any]:
        return {
            "configured": bool(user.get("ai_configured", True)),
            "provider": "deepseek",
            "model": "deepseek-chat",
            "base_url": "https://api.deepseek.com/v1",
            "key_masked": user.get("key_masked", ""),
            "masked_key": user.get("key_masked", ""),
            "source": "vault" if user.get("ai_configured", True) else "none",
        }

    def serialize_user(self, user: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": user["id"],
            "username": user["username"],
            "display_name": user["display_name"],
            "role": user["role"],
            "team_id": user["team_id"],
            "team_name": user["team_name"],
            "is_active": user["is_active"],
            "ai_engine": self.ai_profile_for(user),
        }


def _parse_multipart_simple(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, tuple[str, str, bytes]]]:
    m = re.search(r'boundary=([^;\s]+)', content_type)
    if not m:
        return {}, {}
    boundary = m.group(1).strip('"').encode("ascii")
    delimiter = b"--" + boundary
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, str, bytes]] = {}
    for part in body.split(delimiter)[1:]:
        if part.startswith(b"--"):
            break
        part = part.lstrip(b"\r\n")
        if b"\r\n\r\n" not in part:
            continue
        head_raw, content = part.split(b"\r\n\r\n", 1)
        if content.endswith(b"\r\n"):
            content = content[:-2]
        head_text = head_raw.decode("utf-8", errors="replace")
        name_m = re.search(r'name="([^"]+)"', head_text)
        if not name_m:
            continue
        field_name = name_m.group(1)
        file_m = re.search(r'filename="([^"]+)"', head_text)
        ct_m = re.search(r"Content-Type:\s*([^\r\n]+)", head_text, re.I)
        if file_m:
            files[field_name] = (file_m.group(1), ct_m.group(1).strip() if ct_m else "application/octet-stream", content)
        else:
            fields[field_name] = content.decode("utf-8", errors="replace")
    return fields, files


def start_mock_platform_server(state: MockPlatformState) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *_args: Any) -> None:
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _strip_prefix(self) -> tuple[str, dict[str, list[str]]]:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if state.prefix and path.startswith(state.prefix):
                path = path[len(state.prefix) :]
            return path, urllib.parse.parse_qs(parsed.query)

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or "0")
            return self.rfile.read(length) if length > 0 else b""

        def _read_json(self) -> dict[str, Any]:
            raw = self._read_body()
            return json.loads(raw.decode("utf-8")) if raw else {}

        def _require_user(self) -> dict[str, Any] | None:
            auth = self.headers.get("Authorization", "")
            if not auth.lower().startswith("bearer "):
                self._send_json(401, {"detail": "authentication_required"})
                return None
            tok = auth[7:].strip()
            with state.lock:
                uname = state.tokens.get(tok)
                if not uname or tok in state.revoked_tokens:
                    self._send_json(401, {"detail": "invalid_session"})
                    return None
                if tok in state.expired_tokens:
                    self._send_json(401, {"detail": "session_expired"})
                    return None
                return state.users[uname]

        def do_GET(self) -> None:
            path, _qs = self._strip_prefix()
            if path == "/api/v1/health":
                self._send_json(200, {"status": "ok", "database_dialect": "sqlite", "scheduler_running": False})
                return

            user = self._require_user()
            if user is None:
                return

            if path == "/api/v1/auth/me":
                self._send_json(200, {"user": state.serialize_user(user), "ai_profile": state.ai_profile_for(user)})
                return

            if path == "/api/v1/auth/runtime-ai-config":
                self._send_json(200, state.ai_profile_for(user))
                return

            if path == "/api/v1/selector/catalog":
                self._send_json(
                    200,
                    {
                        "items": [
                            {
                                "company_id": 10,
                                "company_code": "COMP-TEST01",
                                "company_name": "示例智造科技有限公司",
                                "city": "苏州",
                                "status": "active",
                                "jobs": [
                                    {
                                        "job_id": 101,
                                        "job_code": "JOB-TEST01",
                                        "title": "数控车床操作工",
                                        "salary_structure": "综合 7500-9500 元/月",
                                        "work_location": "示例工业园",
                                        "status": "active",
                                        "content_sha256": "sha_job_101",
                                        "wordbook": {
                                            "id": 501,
                                            "code": "WB-TEST01",
                                            "title": "数控车床词库",
                                            "version": 4,
                                        },
                                        "rag_sync": {
                                            "active_slices": 6,
                                            "last_synced_at": "2026-12-11T08:00:00Z",
                                            "rag_ready": True,
                                        },
                                    }
                                ],
                            }
                        ]
                    },
                )
                return

            if path == "/api/v1/wordbooks/effective":
                if state.effective_wordbooks_forbidden:
                    self._send_json(403, {"detail": "forbidden_role"})
                    return
                has_ov = state.wordbook_has_personal_override
                item: dict[str, Any] = {
                    "wordbook_id": 501,
                    "code": "WB-TEST01",
                    "title": "数控车床词库",
                    "company_id": 10,
                    "job_id": 101,
                    "company_name": "示例智造科技有限公司",
                    "job_title": "数控车床操作工",
                    "effective_source": "local_override" if has_ov else "team_published",
                    "published_version": 4,
                    "version_label": "v1.3@示例",
                    "override_base_version": 3 if has_ov else None,
                    "has_newer_team_version": bool(has_ov),
                    "effective_config_json": {"meta": {"job_title": "数控车床操作工"}},
                    "effective_markdown": (
                        state.wordbook_personal_markdown if has_ov else state.wordbook_published_markdown
                    ),
                    "published_config_json": {"meta": {"job_title": "数控车床操作工"}},
                    "published_markdown": state.wordbook_published_markdown,
                    "override_note": "本地补充工种同义词" if has_ov else "",
                }
                if has_ov:
                    item["personal_override"] = {
                        "base_version": 3,
                        "rendered_markdown": state.wordbook_personal_markdown,
                        "note": "本地补充工种同义词",
                    }
                self._send_json(200, {"items": [item]})
                return

            wb_detail_match = re.fullmatch(r"/api/v1/wordbooks/(\d+)", path)
            if wb_detail_match:
                wb_id = int(wb_detail_match.group(1))
                if wb_id != 501:
                    self._send_json(404, {"detail": "wordbook_not_found"})
                    return
                has_ov = state.wordbook_has_personal_override
                detail_payload: dict[str, Any] = {
                    "id": 501,
                    "code": "WB-TEST01",
                    "company_id": 10,
                    "job_id": 101,
                    "title": "数控车床词库",
                    "company_name": "示例智造科技有限公司",
                    "job_title": "数控车床操作工",
                    "version": 4,
                    "published_version": 4,
                    "version_label": "v1.3@示例",
                    "config_json": {"meta": {"job_title": "数控车床操作工"}},
                    "rendered_markdown": state.wordbook_published_markdown,
                    "published_markdown": state.wordbook_published_markdown,
                    "has_my_override": has_ov,
                    "my_override_markdown": state.wordbook_personal_markdown if has_ov else None,
                    "my_override": (
                        {
                            "base_version": 3,
                            "rendered_markdown": state.wordbook_personal_markdown,
                            "note": "本地补充工种同义词",
                            "has_newer_team_version": True,
                        }
                        if has_ov
                        else None
                    ),
                    "personal_override": (
                        {
                            "base_version": 3,
                            "rendered_markdown": state.wordbook_personal_markdown,
                            "note": "本地补充工种同义词",
                            "has_newer_team_version": True,
                        }
                        if has_ov
                        else None
                    ),
                }
                self._send_json(200, detail_payload)
                return

            if path == "/api/v1/wordbooks":
                self._send_json(
                    200,
                    {
                        "items": [
                            {
                                "id": 501,
                                "code": "WB-TEST01",
                                "company_id": 10,
                                "job_id": 101,
                                "title": "数控车床词库",
                                "company_name": "示例智造科技有限公司",
                                "job_title": "数控车床操作工",
                                "version": 4,
                                "config_json": {},
                                "rendered_markdown": state.wordbook_published_markdown,
                                "has_my_override": state.wordbook_has_personal_override,
                            }
                        ]
                    },
                )
                return

            self._send_json(404, {"detail": "not_found"})

        def do_POST(self) -> None:
            path, _qs = self._strip_prefix()

            if path == "/api/v1/auth/login":
                body = self._read_json()
                uname = str(body.get("username") or "").strip()
                pwd = str(body.get("password") or "")
                with state.lock:
                    user = state.users.get(uname)
                    if not user or user["password"] != pwd:
                        self._send_json(401, {"detail": "invalid_credentials"})
                        return
                    tok = f"tok-mock-{uname}-{state.next_id()}"
                    state.tokens[tok] = uname
                    ai_profile = state.ai_profile_for(user)
                    payload: dict[str, Any] = {
                        "token": tok,
                        "access_token": tok,
                        "user": state.serialize_user(user),
                        "ai_profile": ai_profile,
                    }
                    if state.rag_config_override is not None:
                        payload["rag_config"] = dict(state.rag_config_override)
                    self._send_json(200, payload)
                return

            if path == "/api/v1/auth/register":
                body = self._read_json()
                emp_name = str(body.get("employee_name") or body.get("full_name") or "").strip()
                uname = str(body.get("username") or "").strip()
                pwd = str(body.get("password") or "")
                with state.lock:
                    wl = state.whitelist.get(emp_name)
                    if wl is None or not wl["is_enabled"]:
                        self._send_json(
                            403,
                            {
                                "detail": "not_in_whitelist",
                                "code": "not_in_whitelist",
                                "message": "该人员不在启用中的白名单中，禁止注册",
                            },
                        )
                        return
                    if wl["registered"]:
                        self._send_json(
                            409,
                            {
                                "detail": "already_registered",
                                "code": "already_registered",
                                "message": "该白名单人员已完成注册，请直接登录",
                            },
                        )
                        return
                    if uname in state.users:
                        self._send_json(
                            409,
                            {
                                "detail": "username_taken",
                                "code": "username_taken",
                                "message": "用户名已被占用",
                            },
                        )
                        return
                    uid = state.next_id()
                    new_user = {
                        "id": uid,
                        "username": uname,
                        "password": pwd,
                        "display_name": emp_name,
                        "role": wl["preset_role"],
                        "team_id": wl["team_id"],
                        "team_name": wl["team_id"],
                        "is_active": True,
                        "ai_configured": True,
                        "key_masked": wl["key_masked"],
                    }
                    state.users[uname] = new_user
                    wl["registered"] = True
                    tok = f"tok-reg-{uname}-{uid}"
                    state.tokens[tok] = uname
                    ai_profile = state.ai_profile_for(new_user)
                    self._send_json(
                        201,
                        {
                            "token": tok,
                            "access_token": tok,
                            "user": state.serialize_user(new_user),
                            "ai_profile": ai_profile,
                            "matched_ai_engine": ai_profile,
                            "message": f"注册成功，已自动匹配专属 DeepSeek AI 凭据（{ai_profile['key_masked']}）",
                        },
                    )
                return

            user = self._require_user()
            if user is None:
                return

            if path == "/api/v1/auth/logout":
                auth = self.headers.get("Authorization", "")
                tok = auth[7:].strip()
                with state.lock:
                    state.revoked_tokens.add(tok)
                self._send_json(200, {"ok": True})
                return

            if path == "/api/v1/ai/think":
                body = self._read_json()
                with state.lock:
                    state.ai_calls.append(body)
                    fail_status = state.ai_fail_status
                if fail_status is not None:
                    self._send_json(fail_status, {"detail": {"code": "ai_upstream_error", "message": "upstream_down"}})
                    return
                task_type = body.get("task_type")
                messages = body.get("messages") or []
                user_text = "\n".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))
                if "ping" in user_text.lower():
                    reply_obj: dict[str, Any] = {"ok": True}
                elif task_type == "resume_score":
                    reply_obj = {
                        "decision": "greet",
                        "overall_score": 88,
                        "hard_requirements": True,
                        "pros": "具备数控车床与CNC编程实战经验",
                        "cons": "需确认班次接受度",
                        "confidence": 0.91,
                        "rationale": "命中核心工种技能",
                    }
                elif task_type == "auto_reply":
                    reply_obj = {
                        "messages": ["您好，目前车间有长白班与两班倒岗位可选，方便发一份简历吗？"],
                        "confidence": 0.9,
                    }
                else:
                    reply_obj = {
                        "request_id": "req-cloud-01",
                        "suitable": True,
                        "reason": "候选人具备目标设备操作经验，综合匹配度高",
                        "pros": "多年数控设备操作经验",
                        "cons": "暂无明显短板",
                        "quotes": ["负责数控车床日常加工与换模调试"],
                        "confidence": 0.92,
                    }
                self._send_json(
                    200,
                    {
                        "task_type": task_type,
                        "provider": "deepseek",
                        "model": body.get("model") or "deepseek-chat",
                        "content": json.dumps(reply_obj, ensure_ascii=False),
                        "usage": {"prompt_tokens": 120, "completion_tokens": 45},
                        "latency_ms": 18,
                        "log_id": state.next_id(),
                        "key_masked": user.get("key_masked", ""),
                    },
                )
                return

            if path == "/api/v1/mappings/daily":
                body = self._read_json()
                row = {
                    "id": state.next_id(),
                    "mapping_date": body.get("mapping_date") or "2026-12-11",
                    "recruiter_id": user["id"],
                    "boss_account_label": body["boss_account_label"],
                    "boss_published_title": body["boss_published_title"],
                    "company_id": body.get("company_id") or 10,
                    "job_id": body["job_id"],
                    "wordbook_id": body.get("wordbook_id") or 501,
                    "reply_enabled": bool(body.get("reply_enabled", True)),
                    "created_at": "2026-12-11T08:05:00Z",
                    "updated_at": "2026-12-11T08:05:00Z",
                }
                with state.lock:
                    state.mappings.append(row)
                self._send_json(201, row)
                return

            if state.telemetry_fail_status is not None and (
                path.startswith("/api/v1/telemetry/")
                or path.startswith("/api/v1/candidates/")
                or path.startswith("/api/v1/chats/")
                or path.startswith("/api/v1/unanswered-questions")
            ):
                self._send_json(state.telemetry_fail_status, {"detail": "temporary_outage"})
                return

            if path == "/api/v1/telemetry/sessions":
                body = self._read_json()
                existing = next((row for row in state.sessions if (
                    row["session_uid"] == body.get("session_uid") and row["recruiter_id"] == user["id"]
                )), None)
                if existing is not None:
                    self._send_json(200, existing)
                    return
                row = {
                    "id": state.next_id(),
                    "session_uid": body.get("session_uid") or f"sess-{state.next_id()}",
                    "recruiter_id": user["id"],
                    "device_id": body.get("device_id", ""),
                    "status": body.get("status", "running"),
                }
                with state.lock:
                    state.sessions.append(row)
                self._send_json(201, row)
                return

            if path == "/api/v1/telemetry/events/batch":
                body = self._read_json()
                evs = body.get("events") or []
                with state.lock:
                    seen = {event.get("client_event_id") for event in state.events}
                    inserted = [event for event in evs if event.get("client_event_id") not in seen]
                    state.events.extend(inserted)
                    lost_ack = state.telemetry_lose_heartbeat_ack and any(
                        event["event_type"] == "heartbeat" for event in evs
                    )
                    if lost_ack:
                        state.telemetry_fail_status = 503
                if lost_ack:
                    self._send_json(503, {"detail": "temporary_outage"})
                    return
                self._send_json(200, {"inserted": len(inserted), "duplicated": len(evs) - len(inserted), "session_ids": [1]})
                return

            if path == "/api/v1/telemetry/candidates/batch":
                body = self._read_json()
                recs = body.get("records") or []
                rec_ids = []
                with state.lock:
                    for r in recs:
                        rid = state.next_id()
                        rec_ids.append(rid)
                        state.candidates.append({"id": rid, **r})
                self._send_json(201, {"inserted": len(recs), "duplicated": 0, "record_ids": rec_ids})
                return

            asset_match = re.fullmatch(r"/api/v1/candidates/([^/]+)/assets", path)
            is_review = path == "/api/v1/telemetry/assets/upload"
            if asset_match or is_review:
                raw_body = self._read_body()
                fields, files = _parse_multipart_simple(self.headers.get("Content-Type", ""), raw_body)
                if is_review:
                    state.review_upload_attempts += 1
                    if state.review_disk_paused:
                        self._send_json(507, {"detail": "disk_low_watermark_image_paused"})
                        return
                cand_uid = fields.get("candidate_uid", "") if is_review else urllib.parse.unquote(asset_match.group(1))
                file_tuple = files.get("file")
                if not file_tuple:
                    self._send_json(400, {"detail": "empty_asset_file"})
                    return
                fname, mime, fbytes = file_tuple
                entry = {
                    "id": state.next_id(),
                    "candidate_uid": cand_uid,
                    "candidate_record_id": int(fields["candidate_record_id"]) if fields.get("candidate_record_id") else None,
                    "asset_kind": fields.get("asset_kind", ""),
                    "asset_purpose": fields.get("asset_purpose", ""),
                    "retention_days": fields.get("retention_days", ""),
                    "candidate_name": fields.get("candidate_name", ""),
                    "filename": fname,
                    "mime_type": mime,
                    "size": len(fbytes),
                    "sha256": hashlib.sha256(fbytes).hexdigest(),
                    "is_png": fbytes.startswith(b"\x89PNG\r\n\x1a\n"),
                    "is_webp": fbytes.startswith(b"RIFF") and fbytes[8:12] == b"WEBP",
                }
                with state.lock:
                    state.assets.append(entry)
                self._send_json(201, entry)
                return

            if path == "/api/v1/chats/ingest":
                body = self._read_json()
                with state.lock:
                    state.chats.append(body)
                self._send_json(
                    201,
                    {
                        "conversation_id": state.next_id(),
                        "inserted": len(body.get("messages") or []),
                        "duplicated": 0,
                        "message_count": len(body.get("messages") or []),
                    },
                )
                return

            if path == "/api/v1/knowledge/query":
                body = self._read_json()
                with state.lock:
                    state.knowledge_calls.append(body)
                qtext = str(body.get("question") or "")
                if any(tok in qtext for tok in ("停车", "夫妻房", "未覆盖", "未知细节")):
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "scope": body.get("scope", "job"),
                            "identity_id": body.get("identity_id", "hr-sim"),
                            "job_id": body.get("job_id"),
                            "company_id": body.get("company_id"),
                            "needs_verification": True,
                            "topic_category": "accommodation",
                            "reply": "",
                            "styles": [],
                            "sources": [],
                        },
                    )
                else:
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "scope": body.get("scope", "job"),
                            "identity_id": body.get("identity_id", "hr-sim"),
                            "job_id": body.get("job_id"),
                            "company_id": body.get("company_id"),
                            "needs_verification": False,
                            "reply": "综合薪资7500到9500元，包吃住，车间空调环境",
                            "styles": [
                                {
                                    "style": "自然亲切",
                                    "replies": ["综合薪资7500到9500元，包吃住，车间空调环境"],
                                    "evidence_ids": [1],
                                },
                                {
                                    "style": "简洁直接",
                                    "replies": ["月薪7500-9500元，包吃住"],
                                    "evidence_ids": [1],
                                },
                            ],
                            "sources": [
                                {
                                    "slice_key": "job:101:salary",
                                    "job_id": body.get("job_id") or 101,
                                    "company_id": body.get("company_id") or 10,
                                    "title": "薪资与食宿待遇",
                                    "visibility": "public",
                                }
                            ],
                        },
                    )
                return

            if path == "/api/v1/unanswered-questions":
                body = self._read_json()
                row = {"id": state.next_id(), "status": "open", **body}
                with state.lock:
                    state.unanswered.append(row)
                self._send_json(201, row)
                return

            self._send_json(404, {"detail": "not_found"})

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}{state.prefix}"
    return httpd, base_url


# ------------------------------------------------------------------ Mock BOSS Adapter for Loop Sync Test


@dataclass
class _MockElement:
    name: str
    automation_id: str = ""
    control_type: int = 50000
    is_offscreen: bool = False

    @property
    def CurrentName(self) -> str:
        return self.name

    @property
    def CurrentAutomationId(self) -> str:
        return self.automation_id

    @property
    def CurrentControlType(self) -> int:
        return self.control_type

    @property
    def CurrentIsOffscreen(self) -> int:
        return 1 if self.is_offscreen else 0


class _MockBossForTelemetry:
    def __init__(self) -> None:
        self.bound_window = type("Win", (), {"hwnd": 0x1001, "title": "BOSS直聘"})()
        self._overlay_open = False
        self._greeted = False
        self._card_body = _MockElement("候选人示例卡片", automation_id="card-body-1", control_type=50020)
        self._card_greet_btn = _MockElement("打招呼", automation_id="card-greet-1", control_type=50000)
        self._overlay_greet_btn = _MockElement("打招呼", automation_id="overlay-greet-1", control_type=50000)
        self._overlay_close_btn = _MockElement("关闭", automation_id="overlay-close-1", control_type=50000)
        self._resume_canvas = _MockElement("resume", automation_id="resume", control_type=50030)

    def detect_state(self, ax_timeout_s: float = 0.2) -> dict[str, Any]:
        return {
            "state": "workbench_ready",
            "main_process_count": 1,
            "document_count": 1,
            "window": {"hwnd": 0x1001, "title": "BOSS直聘"},
            "top_texts": ["推荐牛人", "沟通"],
        }

    def is_on_secondary_display(self) -> bool:
        return False

    def scroll_into_view(self, _element: Any) -> dict[str, Any]:
        return {"ok": True}

    def resolve_card_open_target(self, card: be.RecommendCard) -> Any:
        return self._card_body

    def extract_recommend_cards(self) -> list[be.RecommendCard]:
        card = be.RecommendCard(
            element=_MockElement("card-root", control_type=50007),
            row_index=0,
            card_index=0,
            bounds=(10, 10, 400, 160),
            texts=["示例甲 · 5年数控车床经验 · 苏州", "合成样本工厂"],
            action_button=self._card_greet_btn,
            action_name="打招呼",
            greeted=self._greeted,
            is_offscreen=False,
            scroll_item_supported=True,
        )
        return [card]

    def extract_resume_overlay(self) -> be.ResumeOverlay | None:
        if not self._overlay_open:
            return None
        return be.ResumeOverlay(
            dialog_element=_MockElement("boss-dynamic-dialog-1", automation_id="boss-dynamic-dialog-1"),
            dialog_automation_id="boss-dynamic-dialog-1",
            dialog_bounds={"left": 80, "top": 40, "width": 820, "height": 720},
            resume_doc_element=self._resume_canvas,
            resume_doc_bounds={"left": 120, "top": 80, "width": 580, "height": 640},
            resume_canvas_element=self._resume_canvas,
            resume_canvas_bounds={"left": 120, "top": 80, "width": 580, "height": 640},
            greeting_button=self._overlay_greet_btn,
            greeting_button_name="继续沟通" if self._greeted else "打招呼",
            greeted=self._greeted,
            close_button=self._overlay_close_btn,
            candidate_name="示例甲",
            resume_anchor_id="fixture-resume",
            body_anchors=["合成样本工厂"],
            header_texts=["男 · 28岁 · 5年 · 大专"],
            coworker_tab=None,
            coworker_texts=[],
            sidebar_texts=["打招呼成功"] if self._greeted else [],
        )

    def dispatch_action(self, element: Any) -> dict[str, Any]:
        if element is self._card_body:
            self._overlay_open = True
        elif element is self._overlay_greet_btn:
            self._greeted = True
            self._overlay_greet_btn.name = "继续沟通"
        elif element is self._overlay_close_btn:
            self._overlay_open = False
        return {"ok": True}

    def capture_region_frame(self, bounds: tuple[int, int, int, int], flags: int = 2) -> dict[str, Any]:
        # 16x12 deterministic non-black, non-white BGRA frame in memory
        w, h = 16, 12
        bgra = bytearray()
        for y in range(h):
            for x in range(w):
                bgra.extend(((x * 13 + 30) % 250, (y * 17 + 40) % 250, ((x + y) * 11 + 50) % 250, 255))
        return {"ok": True, "bgra": bytes(bgra), "width": w, "height": h}

    def self_check(self, include_screenshot: bool = False) -> dict[str, Any]:
        return {
            "healthy": True,
            "state": "workbench_ready",
            "main_process_count": 1,
            "document_count": 1,
            "blocking_issues": [],
            "window": {"hwnd": 0x1001, "title": "BOSS直聘"},
        }


def _write_sample_hr_job(path: Path) -> None:
    content = """# 数控车床操作工

## 一、列表卡片

### 1. 初筛词库
数控车床、CNC、加工中心

### 2. 否决词库
实习、兼职、外卖

## 二、电子简历

### 1. 初筛词库
A：数控车床、CNC、换模调试
B：量具、图纸、产线、检验

### 2. 减分词库
保安、厨师

### 3. 误判复诊
关

## 三、其他配置
- 单简历查看时间不低于：0 秒
- 连续招呼五次后额外休息：0 秒
- 同事几天以上可打招呼（填 0 为不判断同事）：0 天
- 三句招呼（关闭为单句）：关
- 减分至合格线后AI整体复盘：关
- 过及格线就进行AI整体复盘：关
- 偏好地点筛选：关
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# ------------------------------------------------------------------ Tests


class PlatformClientAndSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state = MockPlatformState(subpath_prefix="/platform")
        self.httpd, self.base_url = start_mock_platform_server(self.state)

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def _signed_in(self):
        client = pc.PlatformClient(self.base_url, in_memory=True)
        client.login("demo_lead", self.state.users["demo_lead"]["password"])
        return client

    def test_proactive_renewal_keeps_session_in_memory(self):
        client = self._signed_in()
        old = client.access_token
        client.maintain_session()
        self.assertEqual(old, client.access_token)
        client._login_time -= 11 * 3600
        client.maintain_session()
        self.assertNotEqual(old, client.access_token)
        restored = pc.PlatformClient(secrets_store=client._store)
        restored.maintain_session()
        self.assertFalse(restored.is_authenticated)
        self.assertEqual(len(self.state.tokens), 2)

    def test_expiry_single_login_for_concurrent_requests(self):
        client = self._signed_in()
        self.state.expired_tokens.add(client.access_token)
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda _: client.me(), range(5)))
        self.assertTrue(all(item["authenticated"] for item in results))
        self.assertEqual(len(self.state.tokens), 2)

    def test_no_renewal_when_disabled_offline_revoked_or_logged_out(self):
        client = self._signed_in()
        client._login_time -= 11 * 3600
        client.set_offline_mode(True)
        with patch.object(client, "_request_json") as request:
            client.maintain_session()
            request.assert_not_called()
        client.set_offline_mode(False)
        client.update_login_prefs(remember_password=False)
        self.state.expired_tokens.add(client.access_token)
        with self.assertRaises(pc.PlatformClientError):
            client.maintain_session()
        client = self._signed_in()
        self.state.revoked_tokens.add(client.access_token)
        with self.assertRaises(pc.PlatformClientError):
            client.maintain_session()
        client.logout()
        client.maintain_session()
        self.assertFalse(client.is_authenticated)
        self.assertEqual(len(self.state.tokens), 2)

    def test_logout_during_renewal_discards_response(self):
        client = self._signed_in()
        client._login_time -= 11 * 3600
        send = client._request_json

        def interrupt(method, path, **kwargs):
            result = send(method, path, **kwargs)
            if path == "/auth/login":
                client.logout(revoke_remote=False)
            return result

        with patch.object(client, "_request_json", side_effect=interrupt):
            client.maintain_session()
        self.assertFalse(client.is_authenticated)
        self.assertFalse(pc.PlatformClient(secrets_store=client._store).is_authenticated)

    def test_expired_upload_retries_once(self):
        client = self._signed_in()
        self.state.expired_tokens.add(client.access_token)
        client._request_multipart("/candidates/demo/assets", fields={}, file_field="file",
                                  filename="a.txt", content_type="text/plain", file_bytes=b"sample")
        self.assertEqual(len(self.state.assets), 1)
        self.assertEqual(self.state.assets[0]["size"], 6)
        self.assertEqual(len(self.state.tokens), 2)

    def test_monitor_recovers_after_network_outage(self):
        client = self._signed_in()
        self.state.expired_tokens.add(client.access_token)
        stop = threading.Event()
        send = pc.urllib.request.urlopen
        calls = 0

        def flaky(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls <= 2:
                raise TimeoutError()
            return send(*args, **kwargs)

        with patch.object(stop, "wait", side_effect=[False, False, False, True]) as wait, \
             patch.object(pc.urllib.request, "urlopen", side_effect=flaky):
            client.session_monitor(stop)
        self.assertEqual([call.args[0] for call in wait.call_args_list], [5, 5, 10, 300])
        self.assertNotIn(client.access_token, self.state.expired_tokens)
        self.assertTrue(client.me()["authenticated"])

    def test_url_normalization_supports_subpaths_and_rejects_bad_schemes(self) -> None:
        self.assertEqual(pc.normalize_base_url("http://127.0.0.1:8095/"), "http://127.0.0.1:8095")
        self.assertEqual(
            pc.normalize_base_url("https://example.invalid/platform/"),
            "https://example.invalid/platform",
        )
        self.assertEqual(
            pc.normalize_base_url("https://example.invalid/platform/api/v1/"),
            "https://example.invalid/platform",
        )
        with self.assertRaises(ValueError):
            pc.normalize_base_url("file:///etc/passwd")
        with self.assertRaises(ValueError):
            pc.normalize_base_url("https://user:pass@example.test/platform")

    def test_whitelist_register_login_dpapi_persistence_and_logout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session_file = Path(tmp) / "platform_session.dpapi"
            cipher = secrets_dpapi.WindowsDpapiCipher() if os.name == "nt" else secrets_dpapi.InMemoryMockCipher()
            client = pc.PlatformClient(self.base_url, session_path=session_file, cipher=cipher)

            health = client.health()
            self.assertTrue(health["ok"])

            # Non-whitelisted employee rejected with 403
            with self.assertRaises(pc.PlatformClientError) as ctx:
                client.register("outsider", "pass123456", "未入白名单人员")
            self.assertEqual(ctx.exception.status_code, 403)
            self.assertEqual(ctx.exception.code, "not_in_whitelist")

            # Whitelisted employee registers and auto-matches DeepSeek engine
            reg = client.register("recruiter_a", "pass123456", "示例专员甲")
            self.assertTrue(reg["ok"])
            self.assertTrue(reg["authenticated"])
            self.assertTrue(reg["cloud_ai_ready"])
            self.assertEqual(reg["user"]["role"], "recruiter")
            self.assertEqual(reg["ai_profile"]["key_masked"], "ds****8899")
            self.assertNotIn("tok-reg-", reg["token_masked"])

            # DPAPI file must exist and contain ZERO plaintext token/username/url
            self.assertTrue(session_file.is_file())
            raw_on_disk = session_file.read_text(encoding="utf-8")
            self.assertNotIn("tok-reg-", raw_on_disk)
            self.assertNotIn("recruiter_a", raw_on_disk)
            self.assertNotIn("127.0.0.1", raw_on_disk)

            # Duplicate whitelist registration returns 409
            with self.assertRaises(pc.PlatformClientError) as dup_ctx:
                client.register("recruiter_a2", "pass123456", "示例专员甲")
            self.assertEqual(dup_ctx.exception.status_code, 409)
            self.assertEqual(dup_ctx.exception.code, "already_registered")

            # A new client loads preferences and requires manual sign-in.
            reloaded = pc.PlatformClient(session_path=session_file, cipher=cipher)
            self.assertFalse(reloaded.is_authenticated)
            self.assertFalse(reloaded.can_use_cloud_ai())
            self.assertTrue(reloaded.login_prefs()["has_saved_password"])

            me_status = client.me()
            self.assertEqual(me_status["user"]["display_name"], "示例专员甲")
            ai_cfg = client.get_runtime_ai_config()
            self.assertTrue(ai_cfg["configured"])
            self.assertEqual(ai_cfg["key_masked"], "ds****8899")

            # Logout clears the active session and revokes its server token.
            out = client.logout()
            self.assertTrue(out["ok"])
            self.assertFalse(out["authenticated"])
            self.assertFalse(out["cloud_ai_ready"])

            after_logout = pc.PlatformClient(session_path=session_file, cipher=cipher)
            self.assertFalse(after_logout.is_authenticated)
            self.assertFalse(after_logout.can_use_cloud_ai())

    def test_llm_client_prefers_cloud_ai_and_falls_back_to_local_or_fail_closed(self) -> None:
        client = pc.PlatformClient(self.base_url, in_memory=True)
        client.login("demo_lead", "demo-password-123")

        local_calls: list[dict[str, Any]] = []

        def fake_local_http(_url: str, _headers: dict[str, str], body: dict[str, Any], _timeout: float) -> dict[str, Any]:
            local_calls.append(body)
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "decision": "greet",
                                    "overall_score": 82,
                                    "hard_requirements": True,
                                    "pros": "本机回退模型命中关键词",
                                    "cons": "无",
                                    "confidence": 0.88,
                                    "rationale": "local_fallback",
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }

        # 1. Cloud AI primary path (even with empty local api_key!)
        llm_cloud_only = llm_client.LLMClient(
            llm_client.LLMConfig(api_key=""),
            http_transport=fake_local_http,
            platform_client=client,
        )
        conn = llm_cloud_only.test_connection()
        self.assertTrue(conn["ok"])
        self.assertEqual(conn["engine_source"], "cloud_platform")

        res_assess = llm_cloud_only.resolve_handoff(
            "assessment",
            {"resume": "五年数控车床经验", "job": "数控车床操作工"},
        )
        self.assertTrue(res_assess.ok)
        self.assertEqual(res_assess.data["decision"], "greet")
        self.assertEqual(llm_cloud_only.last_engine_source, "cloud_platform")
        self.assertEqual(self.state.ai_calls[-1]["task_type"], "resume_score")
        self.assertEqual(len(local_calls), 0)

        res_follow = llm_cloud_only.resolve_handoff("followups", {"candidate": "示例候选人"})
        self.assertTrue(res_follow.ok)
        self.assertEqual(self.state.ai_calls[-1]["task_type"], "auto_reply")

        # 2. Cloud 502 with NO local key -> fail-closed to review
        self.state.ai_fail_status = 502
        degraded = llm_cloud_only.resolve_handoff(
            "assessment",
            {"resume": "五年数控车床经验", "job": "数控车床操作工"},
        )
        self.assertFalse(degraded.ok)
        self.assertTrue(degraded.degraded)
        self.assertEqual(degraded.data["decision"], "review")

        # 3. Cloud 502 WITH local DPAPI key -> gracefully falls back to local key
        llm_with_fallback = llm_client.LLMClient(
            llm_client.LLMConfig(api_key="mock-local-dpapi-key"),
            http_transport=fake_local_http,
            platform_client=client,
        )
        fallback_out = llm_with_fallback.resolve_handoff(
            "assessment",
            {"resume": "五年数控车床经验", "job": "数控车床操作工"},
        )
        self.assertTrue(fallback_out.ok)
        self.assertEqual(llm_with_fallback.last_engine_source, "local_dpapi")
        self.assertEqual(len(local_calls), 1)

        # 4. Offline mode bypasses cloud immediately
        self.state.ai_fail_status = None
        client.set_offline_mode(True)
        before_cloud_calls = len(self.state.ai_calls)
        offline_out = llm_with_fallback.resolve_handoff(
            "assessment",
            {"resume": "五年数控车床经验", "job": "数控车床操作工"},
        )
        self.assertTrue(offline_out.ok)
        self.assertEqual(len(self.state.ai_calls), before_cloud_calls)
        self.assertEqual(len(local_calls), 2)

    def test_catalog_maps_authoritative_versions_and_drafts_by_wordbook_id(self):
        from unittest.mock import patch
        client = pc.PlatformClient(self.base_url, in_memory=True)
        jobs = [
            {"wordbook": {"id": 12, "version": 2, "version_label": "v1.2"}, "rag_sync": {"rag_ready": True}},
            {"wordbook": {"id": 45, "version": 2}},
            {"wordbook": {"id": 56, "version": 2}},
        ]
        effective = {"items": [
            {"wordbook_id": 45, "effective_source": "local_override", "published_version_label": "v1.3"},
            {"wordbook_id": 12, "effective_source": "team_published", "published_version_label": "v1.2"},
        ]}
        with patch.object(client, "_request_json", side_effect=[{"items": [{"jobs": jobs}]}, effective]):
            result = client.get_selector_catalog()
        mapped = result["items"][0]["jobs"]
        self.assertEqual(mapped[0]["wordbook"]["version_label"], "v1.2")
        self.assertTrue(mapped[0]["rag_sync"]["rag_ready"])
        self.assertEqual(mapped[1]["wordbook"]["effective_source"], "personal_override")
        self.assertNotIn("version_label", mapped[2]["wordbook"])

    def test_selector_mapping_wordbooks_and_retry_queue(self) -> None:
        client = pc.PlatformClient(self.base_url, in_memory=True)
        client.login("demo_lead", "demo-password-123")

        catalog = client.get_selector_catalog()
        self.assertEqual(catalog["company_count"], 1)
        self.assertEqual(catalog["job_count"], 1)
        job_item = catalog["items"][0]["jobs"][0]
        self.assertEqual(job_item["wordbook"]["version"], 4)
        self.assertTrue(job_item["rag_sync"]["rag_ready"])

        mapping = client.confirm_daily_mapping(
            boss_account_label="专员主号",
            boss_published_title="高薪数控车床技工",
            company_id=10,
            job_id=101,
            wordbook_id=501,
            reply_enabled=True,
        )
        self.assertEqual(mapping["job_id"], 101)
        self.assertEqual(client.active_mapping["boss_published_title"], "高薪数控车床技工")

        # Wordbook sync via /wordbooks/effective
        wbs = client.sync_wordbooks()
        self.assertTrue(wbs["ok"])
        self.assertEqual(wbs["source"], "effective")
        self.assertEqual(wbs["items"][0]["effective_source"], "local_override")
        self.assertTrue(wbs["items"][0]["has_newer_team_version"])

        # Fallback to /wordbooks when /effective returns 403
        self.state.effective_wordbooks_forbidden = True
        wbs_fb = client.sync_wordbooks()
        self.assertEqual(wbs_fb["source"], "wordbooks")
        self.assertEqual(wbs_fb["count"], 1)

        # Simulate transient 503 outage -> non-blocking enqueue -> idempotent flush
        self.state.telemetry_fail_status = 503
        cand_res = client.upload_candidates_batch(
            [
                {
                    "candidate_uid": "cand-retry-01",
                    "candidate_name": "示例重试候选人",
                    "greet_status": "sent",
                    "rule_score": 85.0,
                    "stage_timings": [{"stage_name": "list_screen", "duration_ms": 12}],
                }
            ]
        )
        self.assertFalse(cand_res["ok"])
        self.assertTrue(cand_res["queued"])

        png_bytes = egl.encode_bgra_to_png(b"\x20\x40\x60\xff" * 4, 2, 2)
        asset_res = client.upload_candidate_asset(
            "cand-retry-01",
            "exchanged_file",
            png_bytes,
            candidate_name="示例重试候选人",
        )
        self.assertTrue(asset_res["queued"])

        chat_res = client.ingest_chat(
            "示例重试候选人",
            [{"direction": "candidate", "source": "manual", "content": "请问包吃住吗？"}],
            candidate_uid="cand-retry-01",
            company_id=10,
            job_id=101,
        )
        self.assertTrue(chat_res["queued"])

        unans_res = client.report_unanswered_question(
            "请问宿舍有没有空调和独立卫浴？",
            company_id=10,
            job_id=101,
            candidate_uid="cand-retry-01",
            topic_category="accommodation",
        )
        self.assertTrue(unans_res["queued"])
        self.assertEqual(client.pending_queue_size, 4)

        # Restore server and flush retry queue
        self.state.telemetry_fail_status = None
        flushed = client.flush_retry_queue()
        self.assertEqual(flushed["succeeded"], 4)
        self.assertEqual(flushed["remaining"], 0)
        self.assertEqual(len(self.state.candidates), 1)
        self.assertEqual(len(self.state.assets), 1)
        self.assertTrue(self.state.assets[0]["is_png"])
        self.assertEqual(len(self.state.chats), 1)
        self.assertEqual(len(self.state.unanswered), 1)

    def test_usage_duration_retries_locked_sqlite_in_capture_order(self) -> None:
        import sqlite3
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            retry_path = Path(tmp) / "retry.json"
            client = pc.PlatformClient(self.base_url, in_memory=True, retry_queue_path=retry_path)
            client.login("demo_lead", "demo-password-123")
            self.state.telemetry_fail_status = 503
            reporter = pc.PlatformTelemetryReporter(client, device_id="fixture")
            self.addCleanup(reporter.close)
            reporter.start_session(run_id="locked-fixture-run", now=100)
            connect = sqlite3.connect

            def connect_without_wait(path, *args, **kwargs):
                return connect(path, timeout=0)

            locker = connect(retry_path.with_name("run_telemetry.sqlite3"))
            try:
                locker.execute("BEGIN IMMEDIATE")
                with patch.object(pc.sqlite3, "connect", connect_without_wait):
                    reporter.update_duration(110, "pause", reason="manual_pause")
                    self.assertEqual(reporter.active_seconds(310), 10)
                    reporter.update_duration(310, "resume")
                    reporter.finish_session(now=320)
                    self.assertEqual(reporter.active_seconds(600), 20)
            finally:
                locker.close()
            # Restart before any retry can transfer the spilled events to SQLite.
            restarted = pc.PlatformClient(self.base_url, in_memory=True, retry_queue_path=retry_path)
            restarted.login("demo_lead", "demo-password-123")
            spill_path = retry_path.with_name("run_telemetry.pending.json")
            spilled_ids = [
                item["event"]["client_event_id"]
                for item in json.loads(spill_path.read_text(encoding="utf-8"))
            ]
            self.assertEqual(len(spilled_ids), 3)
            unlink = Path.unlink

            def postpone_spill_removal(path, *args, **kwargs):
                if path == spill_path:
                    raise PermissionError("fixture spill cleanup failure")
                return unlink(path, *args, **kwargs)

            # Simulate a restart after SQLite commits the spill but before cleanup.
            with patch.object(Path, "unlink", postpone_spill_removal):
                with self.assertRaises(PermissionError):
                    restarted.flush_run_telemetry()
            replay = pc.PlatformClient(self.base_url, in_memory=True, retry_queue_path=retry_path)
            replay.login("demo_lead", "demo-password-123")
            with self.assertRaises(pc.PlatformClientError):
                replay.flush_run_telemetry()
            db = connect(retry_path.with_name("run_telemetry.sqlite3"))
            try:
                local_ids = [
                    json.loads(row[0])["event"]["client_event_id"]
                    for row in db.execute("SELECT body FROM events ORDER BY seq")
                ]
            finally:
                db.close()
            self.assertEqual(local_ids[1:], spilled_ids)
            self.state.telemetry_fail_status = None
            replay.flush_run_telemetry()
            replay.flush_run_telemetry()
            self.assertFalse(spill_path.exists())
            self.assertEqual([event["client_event_id"] for event in self.state.events[1:]], spilled_ids)
            events = self.state.events
            self.assertEqual([(event["event_type"], event["duration_delta_seconds"]) for event in events], [
                ("start", 0), ("pause", 10), ("resume", 0), ("stop", 10),
            ])
            self.assertEqual(len({event["client_event_id"] for event in events}), 4)

    def test_run_telemetry_isolates_bad_events_and_keeps_retryable_events(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            retry_path = Path(tmp) / "retry.json"
            client = pc.PlatformClient(self.base_url, in_memory=True, retry_queue_path=retry_path)
            client.login("demo_lead", "demo-password-123")
            owner = client._performance_owner()
            for seq in range(1, 23):
                client._queue_run_telemetry({
                    "owner": owner,
                    "session": {"session_uid": "fixture-run"},
                    "event": {"client_event_id": f"fixture-event-{seq}", "event_type": "heartbeat"},
                })
            attempts = []
            uploaded = []
            rejection = {"fixture-event-4": 422, "fixture-event-8": 400}
            failure_status = None
            secret_text = "synthetic sensitive response content"

            def request(method, path, *, body, telemetry_owner):
                self.assertEqual(telemetry_owner, owner)
                if path == "/telemetry/sessions":
                    return {"id": 71}
                ids = [event["client_event_id"] for event in body["events"]]
                self.assertTrue(all(event["session_id"] == 71 for event in body["events"]))
                attempts.append(ids)
                invalid = next((rejection[event_id] for event_id in ids if event_id in rejection), None)
                if failure_status or invalid:
                    raise pc.PlatformClientError(secret_text, status_code=failure_status or invalid, code=secret_text)
                uploaded.extend(ids)
                return {}

            with patch.object(client, "_request_json", side_effect=request):
                for failure_status in (401, 500):
                    with self.subTest(status=failure_status), self.assertRaises(pc.PlatformClientError):
                        client.flush_run_telemetry()
                    with pc.closing(client._connect_telemetry()) as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 22)
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM dead_letter_events").fetchone()[0], 0)
                failure_status = None
                attempts.clear()
                with self.assertLogs(pc.__name__, level="WARNING") as logs:
                    client.flush_run_telemetry()
                self.assertEqual(len(attempts[0]), 20)
                self.assertIn("status_code=422", logs.output[0])
                self.assertIn("status_code=400", logs.output[1])
                self.assertNotIn(secret_text, "\n".join(logs.output))
                with pc.closing(client._connect_telemetry()) as db:
                    self.assertEqual(db.execute("SELECT seq FROM events ORDER BY seq").fetchall(), [(21,), (22,)])
                    dead_letters = db.execute(
                        "SELECT seq, status_code, error_code, rejected_at FROM dead_letter_events ORDER BY seq"
                    ).fetchall()
                self.assertEqual([row[:3] for row in dead_letters], [(4, 422, "http_422"), (8, 400, "http_400")])
                self.assertTrue(all(row[3] for row in dead_letters))
                client.flush_run_telemetry()
            self.assertEqual(uploaded, [f"fixture-event-{i}" for i in range(1, 23) if i not in (4, 8)])
            self.assertEqual(client._telemetry_session, (owner, "fixture-run", 71))
            with pc.closing(client._connect_telemetry()) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
            reporter = pc.PlatformTelemetryReporter(client, device_id="fixture")
            try:
                reporter._owner = owner
                reporter._session_uid = "fixture-run"
                with patch.object(client, "upload_candidates_batch", return_value={"ok": True}) as upload:
                    reporter._handle_task("candidate", {
                        "owner": client.candidate_name_scope(), "record": {"candidate_uid": "fixture-candidate"},
                    })
                self.assertEqual(upload.call_args.args[0][0]["session_id"], 71)
            finally:
                reporter.close()

    def test_usage_duration_replays_once_after_lost_ack_and_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            retry_path = Path(tmp) / "retry.json"
            client = pc.PlatformClient(self.base_url, in_memory=True, retry_queue_path=retry_path)
            client.login("demo_lead", "demo-password-123")
            self.state.telemetry_lose_heartbeat_ack = True
            reporter = pc.PlatformTelemetryReporter(client, device_id="fixture")
            reporter.start_session(run_id="fixture-run", now=100)
            reporter.update_duration(130, "heartbeat")
            # Force the first heartbeat request before capturing the remainder of the run.
            try:
                client.flush_run_telemetry()
            except pc.PlatformClientError as exc:
                self.assertEqual(exc.status_code, 503)
            reporter.update_duration(145, "pause", reason="window_lost")
            self.assertEqual(reporter.active_seconds(345), 45)
            reporter.update_duration(345, "resume")
            reporter.update_duration(375, "heartbeat")
            reporter.update_duration(390, "captcha_alert", reason="human_verification_required")
            self.assertEqual(reporter.active_seconds(490), 90)
            reporter.update_duration(490, "resume")
            reporter.finish_session(now=525)
            self.assertEqual(reporter.active_seconds(600), 125)
            self.assertEqual([event["event_type"] for event in self.state.events], ["start", "heartbeat"])
            committed_id = self.state.events[-1]["client_event_id"]

            self.state.telemetry_lose_heartbeat_ack = False
            self.state.telemetry_fail_status = None
            restarted = pc.PlatformClient(self.base_url, in_memory=True, retry_queue_path=retry_path)
            restarted.login("demo_lead", "demo-password-123")
            restarted.flush_run_telemetry()
            restarted.flush_run_telemetry()
            self.assertEqual(len(self.state.sessions), 1)
            events = self.state.events
            self.assertEqual(sum(event["client_event_id"] == committed_id for event in events), 1)
            self.assertEqual([(event["event_type"], event["duration_delta_seconds"]) for event in events], [
                ("start", 0), ("heartbeat", 30), ("pause", 15), ("resume", 0),
                ("heartbeat", 30), ("captcha_alert", 15), ("resume", 0), ("stop", 35),
            ])
            self.assertEqual(sum(event["duration_delta_seconds"] for event in events), 125)

    def test_long_heartbeat_uses_valid_duration_deltas_and_reports_safe_flush_failure(self) -> None:
        import threading
        from unittest.mock import patch

        client = pc.PlatformClient(self.base_url, in_memory=True)
        client.login("demo_lead", "demo-password-123")
        failed = threading.Event()
        warnings = []

        def on_error(summary):
            warnings.append(summary)
            failed.set()

        error = pc.PlatformClientError("synthetic sensitive response content", status_code=500)
        with patch.object(client, "flush_run_telemetry", side_effect=error):
            reporter = pc.PlatformTelemetryReporter(client, device_id="fixture", on_error=on_error)
            try:
                reporter.start_session(run_id="long-heartbeat", now=100)
                reporter.update_duration(86505)
                self.assertTrue(failed.wait(5))
            finally:
                reporter.close()
        events = [row["event"] for row in client._telemetry_events if row["event"]["event_type"] == "heartbeat"]
        self.assertEqual([event["duration_delta_seconds"] for event in events], [86400, 5])
        self.assertEqual(len({event["client_event_id"] for event in events}), 2)
        for event in events:
            self.assertEqual(event["payload"], {})
            self.assertTrue(event["event_time"])
        self.assertTrue(all(warning == "run_telemetry:flush_failed status_code=500 error_code=http_500"
                            for warning in warnings))

    def test_greeting_loop_reports_structured_resume_and_stage_timings_without_images(self) -> None:
        client = pc.PlatformClient(self.base_url, in_memory=True)
        client.login("demo_lead", "demo-password-123")
        client.confirm_daily_mapping(
            boss_account_label="专员A",
            boss_published_title="数控车床操作工",
            company_id=10,
            job_id=101,
            wordbook_id=501,
        )
        reporter = pc.PlatformTelemetryReporter(client)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / "02 招呼配置" / "示例智造科技有限公司" / "数控车床操作工.md"
            _write_sample_hr_job(profile)
            db_path = root / "ledger.sqlite3"
            boss = _MockBossForTelemetry()
            monitor = anomaly_mod.AnomalyMonitor(boss_adapter=boss, db_path=db_path)

            loop = egl.ElectronGreetingLoop(
                egl.LoopConfig(
                    profile_path=profile,
                    target=1,
                    max_views=5,
                    min_score=70,
                    db_path=db_path,
                    min_view_seconds_override=0.0,
                    rest_seconds_override=0.0,
                    poll_interval_s=0.01,
                ),
                boss_adapter=boss,
                anomaly_monitor=monitor,
                ocr_fn=lambda _bgra, _w, _h: {
                    "ok": True,
                    "text": (
                        "示例甲\n求职期望: 数控车床操作工\n个人优势\n"
                        "熟悉数控车床操作与换模调试，能看懂图纸并使用量具在产线完成检验，5年经验\n"
                        "工作经历\n公司: 合成样本工厂\n职位: 数控车床操作工\n牛人分析器"
                    ),
                    "raw_text": "熟 悉 数 控 车 床 操 作与换模调试，能看懂图纸并使用量具在产线完成检验，5年经验",
                },
                platform_reporter=reporter,
                composition_visible_fn=lambda: False,
                foreground_window_fn=lambda: 0,
                sleep_fn=lambda _s: None,
            )
            summary = loop.run()
            self.assertEqual(summary.state, "completed")
            self.assertEqual(summary.sent, 1)

        # A routine greeting uses one candidate batch record with inline OCR.
        self.assertEqual(len(self.state.sessions), 1)
        event_types = [e["event_type"] for e in self.state.events]
        self.assertIn("start", event_types)
        self.assertIn("stop", event_types)
        self.assertEqual(len(self.state.candidates), 1)
        uploaded_rec = self.state.candidates[0]
        self.assertEqual(uploaded_rec["company_id"], 10)
        self.assertEqual(uploaded_rec["job_id"], 101)
        self.assertEqual(uploaded_rec["greet_status"], "sent")
        stage_names = {t["stage_name"] for t in uploaded_rec["stage_timings"]}
        self.assertTrue(
            {"list_screen", "open_resume", "capture_ocr", "rule_score", "greet_click_verify"} <= stage_names,
            f"missing stages: {stage_names}",
        )
        profile = uploaded_rec["resume_profile_json"]
        self.assertEqual(profile["candidate_name"], "示例甲")
        self.assertEqual(profile["decision"], "sent")
        self.assertEqual(profile["age"], 28)
        self.assertEqual(profile["ocr_text"], uploaded_rec["ocr_text"])
        self.assertIn("熟悉数控车床操作与换模调试", profile["ocr_text"])
        self.assertGreaterEqual(profile["parse_confidence"], 0.55)
        self.assertEqual(len(self.state.assets), 1)
        self.assertEqual(self.state.review_upload_attempts, 1)
        self.assertEqual(self.state.assets[0]["filename"], "resume.webp")
        self.assertEqual(self.state.assets[0]["mime_type"], "image/webp")
        self.assertTrue(self.state.assets[0]["is_webp"])
        self.assertEqual(self.state.assets[0]["asset_purpose"], "talent_archive")
        self.assertEqual(self.state.assets[0]["retention_days"], "0")

    def test_candidate_images_archive_permanently_as_webp_and_disk_pause_keeps_json(self) -> None:
        client = pc.PlatformClient(self.base_url, in_memory=True)
        client.login("demo_lead", "demo-password-123")
        warnings = []
        reporter = pc.PlatformTelemetryReporter(client, on_warning=warnings.append)
        frame = (b"\x20\x40\x60\xff" * 32, 8, 4)
        try:
            for idx, (status, confidence) in enumerate((("sent", 0.55), ("skipped", 0.95), ("review", 0.93), ("skipped", 0.54))):
                reporter.report_candidate({
                    "candidate_uid": f"synthetic-{idx}", "greet_status": status,
                    "ocr_text": "离线合成 OCR", "resume_profile_json": {"parse_confidence": confidence},
                }, capture_frame=frame)
            reporter._queue.join()
            self.assertEqual(len(self.state.candidates), 4)
            self.assertEqual(self.state.review_upload_attempts, 4)
            self.assertEqual(
                [a["candidate_uid"] for a in self.state.assets],
                ["synthetic-0", "synthetic-1", "synthetic-2", "synthetic-3"],
            )
            for a in self.state.assets:
                self.assertEqual(a["filename"], "resume.webp")
                self.assertEqual(a["mime_type"], "image/webp")
                self.assertTrue(a["is_webp"])
                self.assertEqual(a["asset_kind"], "original_image")
                self.assertEqual(a["asset_purpose"], "talent_archive")
                self.assertEqual(a["retention_days"], "0")
                self.assertIsInstance(a["candidate_record_id"], int)

            self.state.review_disk_paused = True
            reporter.report_candidate({"candidate_uid": "paused-example", "greet_status": "review",
                                       "ocr_text": "离线合成 OCR", "resume_profile_json": {"parse_confidence": 0.2}},
                                      capture_frame=frame)
            reporter._queue.join()
            self.assertEqual(self.state.candidates[-1]["candidate_uid"], "paused-example")
            self.assertEqual(self.state.review_upload_attempts, 5)
            self.assertEqual(len(self.state.assets), 4)
            self.assertEqual(client.pending_queue_size, 0)
            self.assertEqual(len(warnings), 1)
            self.assertIn("HTTP 507", warnings[0])

            for kind in ("original_image", "highlighted_image"):
                client._enqueue_retry("candidate_asset", {"candidate_uid": "old-example", "asset_kind": kind,
                                                         "image_bytes": b"legacy screenshot"}, "test")
            self.assertEqual(client.flush_retry_queue(ignore_backoff=True)["dropped"], 2)
            self.assertEqual(self.state.review_upload_attempts, 5)
            self.assertEqual(len(self.state.assets), 4)
        finally:
            reporter.close()

    def test_sidecar_platform_rpc_contract_end_to_end(self) -> None:
        token = protocol.generate_bearer_token()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provider = config_provider.LocalDesktopConfigProvider(
                configs_root=root / "configs",
                settings_file=root / "settings.json",
                secrets_store=secrets_dpapi.SecretsStore(in_memory=True),
            )
            p_client = pc.PlatformClient(in_memory=True)
            srv = sidecar_server.SidecarServer(
                bearer_token=token,
                provider=provider,
                boss_adapter=_MockBossForTelemetry(),
                db_path=root / "ledger.sqlite3",
                reply_db_path=root / "reply.sqlite3",
                platform_client=p_client,
            )

            client_conn, server_conn = protocol.make_in_memory_pair()
            t = threading.Thread(target=srv.serve_connection, args=(server_conn,), daemon=True)
            t.start()

            def rpc(req_id: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
                client_conn.write_line(
                    protocol.encode_message(protocol.make_request(method, params or {}, req_id=req_id))
                )
                while True:
                    raw = client_conn.read_line()
                    self.assertIsNotNone(raw)
                    msg = protocol.decode_message(raw)
                    if msg.get("id") == req_id:
                        return msg

            try:
                hello = rpc(1, "auth.hello", {"token": token, "client": "boss-hosting-desktop", "protocol": "2.0"})
                self.assertTrue(hello["result"]["authenticated"])

                st0 = rpc(2, "platform.status")["result"]
                self.assertFalse(st0["authenticated"])
                self.assertFalse(st0["offline_mode"])

                # Switch offline mode and back
                st_off = rpc(3, "platform.status", {"set_offline_mode": True})["result"]
                self.assertTrue(st_off["offline_mode"])

                # Whitelist register via RPC
                reg = rpc(
                    4,
                    "platform.register",
                    {
                        "base_url": self.base_url,
                        "employee_name": "示例主管乙",
                        "username": "lead_b",
                        "password": "demo-password-456",
                    },
                )["result"]
                self.assertTrue(reg["authenticated"])
                self.assertFalse(reg["offline_mode"])
                self.assertTrue(reg["cloud_ai_ready"])
                self.assertEqual(reg["user"]["role"], "recruiting_lead")

                # Runtime AI config via RPC
                rt_ai = rpc(5, "platform.runtime_ai")["result"]
                self.assertTrue(rt_ai["ok"])
                self.assertTrue(rt_ai["cloud_ai_ready"])
                self.assertEqual(rt_ai["key_masked"], "ds****7766")

                # config.test_llm & config.test_rag automatically use cloud platform defaults!
                test_llm = rpc(6, "config.test_llm")["result"]
                self.assertTrue(test_llm["ok"])
                self.assertEqual(test_llm["engine_source"], "cloud_platform")

                cfg_online = rpc(601, "config.get")["result"]
                self.assertTrue(cfg_online["platform_managed_ready"])
                self.assertTrue(cfg_online["llm"]["using_platform_default"])
                self.assertEqual(cfg_online["llm"]["source"], "cloud_platform")
                self.assertTrue(cfg_online["rag"]["using_platform_default"])
                self.assertEqual(cfg_online["rag"]["source"], "cloud_platform")

                test_rag_cloud = rpc(602, "config.test_rag")["result"]
                self.assertTrue(test_rag_cloud["ok"])
                self.assertEqual(test_rag_cloud["engine_source"], "cloud_platform")

                # Selector catalog & daily mapping & wordbook sync via RPC
                cat = rpc(7, "platform.selector_catalog")["result"]
                self.assertEqual(cat["company_count"], 1)

                mapped = rpc(
                    8,
                    "platform.confirm_mapping",
                    {
                        "boss_account_label": "主管号",
                        "boss_published_title": "数控车床技师",
                        "company_id": 10,
                        "job_id": 101,
                        "wordbook_id": 501,
                        "reply_enabled": True,
                    },
                )["result"]
                self.assertEqual(mapped["job_id"], 101)

                wbs = rpc(9, "platform.sync_wordbooks")["result"]
                self.assertTrue(wbs["ok"])
                self.assertEqual(wbs["count"], 1)

                # Logout + login via RPC
                out = rpc(10, "platform.logout")["result"]
                self.assertFalse(out["authenticated"])

                logged = rpc(
                    11,
                    "platform.login",
                    {
                        "base_url": self.base_url,
                        "username": "demo_lead",
                        "password": "demo-password-123",
                    },
                )["result"]
                self.assertTrue(logged["authenticated"])
                self.assertTrue(logged["cloud_ai_ready"])

                # Verify logs contain zero plaintext passwords or raw tokens
                logs = rpc(12, "logs.recent", {"limit": 50})["result"]
                joined_logs = json.dumps(logs, ensure_ascii=False)
                self.assertNotIn("demo-password-123", joined_logs)
                self.assertNotIn("demo-password-456", joined_logs)
                self.assertNotIn("tok-mock-", joined_logs)
                self.assertNotIn("tok-reg-", joined_logs)
            finally:
                client_conn.close()
                t.join(timeout=3.0)
                srv.shutdown()

    def test_platform_default_rag_priority_over_local_and_rebind(self) -> None:
        token = protocol.generate_bearer_token()
        platform_rag_key = "rag" + "_platform_default_9876543210abcd"
        local_rag_key = "rag" + "_local_override_1122334455667788"
        self.state.rag_config_override = {
            "base_url": "https://kb-platform.example.test/rag",
            "username": "platform_rag_user",
            "api_key": platform_rag_key,
            "source": "platform_default",
        }
        seen_tester_inputs: list[dict[str, str]] = []

        def fake_rag_tester(secrets_map: dict[str, str]) -> dict[str, Any]:
            seen_tester_inputs.append(dict(secrets_map))
            return {"ok": True, "latency_ms": 12.5}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cipher = secrets_dpapi.WindowsDpapiCipher() if os.name == "nt" else secrets_dpapi.InMemoryMockCipher()
            local_store = secrets_dpapi.SecretsStore(root / "secrets.dpapi", cipher=cipher)
            local_store.save(
                {
                    "rag_base_url": "https://kb-local.example.test/rag",
                    "rag_username": "local_user",
                    "rag_api_key": local_rag_key,
                }
            )
            provider = config_provider.LocalDesktopConfigProvider(
                configs_root=root / "configs",
                settings_file=root / "settings.json",
                secrets_store=local_store,
            )
            p_client = pc.PlatformClient(
                session_path=root / "platform_session.dpapi",
                cipher=cipher,
            )
            srv = sidecar_server.SidecarServer(
                bearer_token=token,
                provider=provider,
                boss_adapter=_MockBossForTelemetry(),
                db_path=root / "ledger.sqlite3",
                reply_db_path=root / "reply.sqlite3",
                rag_tester=fake_rag_tester,
                platform_client=p_client,
            )

            client_conn, server_conn = protocol.make_in_memory_pair()
            t = threading.Thread(target=srv.serve_connection, args=(server_conn,), daemon=True)
            t.start()

            def rpc(req_id: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
                client_conn.write_line(
                    protocol.encode_message(protocol.make_request(method, params or {}, req_id=req_id))
                )
                while True:
                    raw = client_conn.read_line()
                    self.assertIsNotNone(raw)
                    msg = protocol.decode_message(raw)
                    if msg.get("id") == req_id:
                        return msg

            try:
                rpc(1, "auth.hello", {"token": token, "client": "boss-hosting-desktop", "protocol": "2.0"})

                # Logged in -> platform RAG config takes priority over local DPAPI override
                logged = rpc(
                    2,
                    "platform.login",
                    {
                        "base_url": self.base_url,
                        "username": "demo_lead",
                        "password": "demo-password-123",
                    },
                )["result"]
                self.assertTrue(logged["authenticated"])
                self.assertTrue(logged["cloud_rag_ready"])
                self.assertIsInstance(logged["rag_profile"], dict)
                self.assertNotIn(platform_rag_key, json.dumps(logged))

                rag_res = rpc(3, "config.test_rag")["result"]
                self.assertTrue(rag_res["ok"])
                self.assertEqual(rag_res["engine_source"], "cloud_platform")
                self.assertEqual(seen_tester_inputs[-1]["rag_api_key"], platform_rag_key)
                self.assertEqual(seen_tester_inputs[-1]["rag_base_url"], "https://kb-platform.example.test/rag/")
                self.assertEqual(seen_tester_inputs[-1]["rag_username"], "platform_rag_user")

                # Combined-reply credentials module also prioritizes platform runtime RAG when online
                scripts_dir = str(ROOT / "engine" / "combined_reply" / "backend" / "scripts")
                if scripts_dir not in sys.path:
                    sys.path.insert(0, scripts_dir)
                import credentials  # noqa: E402

                old_state_env = os.environ.get("BOSS_HOSTING_DESKTOP_STATE_DIR")
                old_kb_key = os.environ.pop("BOSS_KB_API_KEY", None)
                os.environ["BOSS_HOSTING_DESKTOP_STATE_DIR"] = str(root)
                try:
                    if os.name == "nt":
                        self.assertEqual(credentials.load_key({}), local_rag_key)
                        self.assertEqual(credentials.load_key({}, platform_client=p_client), platform_rag_key)
                        self.assertEqual(
                            credentials.load_bundled_setting("cloud_url", platform_client=p_client),
                            "https://kb-platform.example.test/rag/",
                        )
                        self.assertEqual(credentials.load_bundled_setting("cloud_username", platform_client=p_client), "platform_rag_user")
                finally:
                    if old_state_env is None:
                        os.environ.pop("BOSS_HOSTING_DESKTOP_STATE_DIR", None)
                    else:
                        os.environ["BOSS_HOSTING_DESKTOP_STATE_DIR"] = old_state_env
                    if old_kb_key is not None:
                        os.environ["BOSS_KB_API_KEY"] = old_kb_key

                # Offline mode -> falls back to local DPAPI RAG override
                off = rpc(4, "platform.status", {"set_offline_mode": True})["result"]
                self.assertFalse(off["cloud_rag_ready"])
                rag_local = rpc(5, "config.test_rag")["result"]
                self.assertTrue(rag_local["ok"])
                self.assertEqual(rag_local["engine_source"], "local_dpapi")
                self.assertEqual(seen_tester_inputs[-1]["rag_api_key"], local_rag_key)

                # Explicit rebind updates custom platform URL and clears old session cleanly
                rebound = rpc(
                    6,
                    "platform.status",
                    {
                        "set_offline_mode": False,
                        "base_url": "https://platform.example.test/custom",
                        "rebind": True,
                    },
                )["result"]
                self.assertFalse(rebound["authenticated"])
                self.assertEqual(rebound["base_url"], "https://platform.example.test/custom")
                self.assertFalse(rebound["cloud_rag_ready"])
            finally:
                client_conn.close()
                t.join(timeout=3.0)
                srv.shutdown()

    def test_guest_login_blocked_and_unlocked_after_role_upgrade_refresh(self) -> None:
        token = protocol.generate_bearer_token()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provider = config_provider.LocalDesktopConfigProvider(
                configs_root=root / "configs",
                settings_file=root / "settings.json",
                secrets_store=secrets_dpapi.SecretsStore(in_memory=True),
            )
            p_client = pc.PlatformClient(in_memory=True)
            srv = sidecar_server.SidecarServer(
                bearer_token=token,
                provider=provider,
                boss_adapter=_MockBossForTelemetry(),
                db_path=root / "ledger.sqlite3",
                reply_db_path=root / "reply.sqlite3",
                platform_client=p_client,
            )
            client_conn, server_conn = protocol.make_in_memory_pair()
            t = threading.Thread(target=srv.serve_connection, args=(server_conn,), daemon=True)
            t.start()

            def rpc(req_id: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
                client_conn.write_line(
                    protocol.encode_message(protocol.make_request(method, params or {}, req_id=req_id))
                )
                while True:
                    raw = client_conn.read_line()
                    self.assertIsNotNone(raw)
                    msg = protocol.decode_message(raw)
                    if msg.get("id") == req_id:
                        return msg

            try:
                rpc(1, "auth.hello", {"token": token, "client": "boss-hosting-desktop", "protocol": "2.0"})

                # 1. Guest login succeeds for authentication, but marks is_guest=True and disables cloud AI/RAG
                guest_login = rpc(
                    2,
                    "platform.login",
                    {
                        "base_url": self.base_url,
                        "username": "demo_guest",
                        "password": "guest-password-123",
                    },
                )["result"]
                self.assertTrue(guest_login["authenticated"])
                self.assertTrue(guest_login["is_guest"])
                self.assertEqual(guest_login["user"]["role"], "guest")
                self.assertFalse(guest_login["cloud_ai_ready"])
                self.assertFalse(guest_login["cloud_rag_ready"])
                self.assertIn("游客身份", guest_login["message"])

                # 2. Starting hosting while guest is strictly blocked
                blocked = rpc(3, "run.start", {"job_id": "cloud:101", "target_count": 5})
                self.assertIn("error", blocked)
                self.assertEqual(blocked["error"]["message"], "guest_role_not_permitted")

                # 3. Admin upgrades guest -> recruiter on platform; client clicks Refresh (GET /api/v1/auth/me)
                with self.state.lock:
                    self.state.users["demo_guest"]["role"] = "recruiter"
                    self.state.users["demo_guest"]["team_id"] = "二组"
                    self.state.users["demo_guest"]["team_name"] = "二组"
                    self.state.users["demo_guest"]["ai_configured"] = True
                    self.state.users["demo_guest"]["key_masked"] = "ds****9900"

                refreshed = rpc(4, "platform.status", {"refresh": True})["result"]
                self.assertTrue(refreshed["refreshed"])
                self.assertFalse(refreshed["is_guest"])
                self.assertEqual(refreshed["user"]["role"], "recruiter")
                self.assertTrue(refreshed["cloud_ai_ready"])
                self.assertTrue(refreshed["cloud_rag_ready"])
                self.assertEqual(refreshed["ai_profile"]["key_masked"], "ds****9900")
            finally:
                client_conn.close()
                t.join(timeout=3.0)
                srv.shutdown()

    def test_cloud_wordbook_personal_override_priority_and_run_start_auto_inject(self) -> None:
        token = protocol.generate_bearer_token()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_state_env = os.environ.get("BOSS_HOSTING_DESKTOP_STATE_DIR")
            os.environ["BOSS_HOSTING_DESKTOP_STATE_DIR"] = str(root)
            try:
                # Empty local desktop configs dir: proves run.start does NOT depend on local .md!
                empty_configs = root / "empty_desktop_configs"
                empty_configs.mkdir(parents=True, exist_ok=True)
                provider = config_provider.LocalDesktopConfigProvider(
                    configs_root=empty_configs,
                    settings_file=root / "settings.json",
                    secrets_store=secrets_dpapi.SecretsStore(in_memory=True),
                )
                p_client = pc.PlatformClient(in_memory=True)
                captured_loop_configs: list[egl.LoopConfig] = []

                class _FakeLoop:
                    def __init__(self, config: egl.LoopConfig, **_kwargs: Any) -> None:
                        captured_loop_configs.append(config)

                    def run(self) -> dict[str, Any]:
                        return {
                            "state": "completed",
                            "stop_reason": "target_reached",
                            "stats": {"viewed": 1, "sent": 1, "skipped": 0, "review": 0},
                        }

                srv = sidecar_server.SidecarServer(
                    bearer_token=token,
                    provider=provider,
                    boss_adapter=_MockBossForTelemetry(),
                    db_path=root / "ledger.sqlite3",
                    reply_db_path=root / "reply.sqlite3",
                    platform_client=p_client,
                    loop_factory=_FakeLoop,
                    auto_run_loop=True,
                )
                srv.boss.read_current_native_account_id = lambda: "fixture-native"
                client_conn, server_conn = protocol.make_in_memory_pair()
                t = threading.Thread(target=srv.serve_connection, args=(server_conn,), daemon=True)
                t.start()

                def rpc(req_id: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
                    client_conn.write_line(
                        protocol.encode_message(protocol.make_request(method, params or {}, req_id=req_id))
                    )
                    while True:
                        raw = client_conn.read_line()
                        self.assertIsNotNone(raw)
                        msg = protocol.decode_message(raw)
                        if msg.get("id") == req_id:
                            return msg

                try:
                    rpc(1, "auth.hello", {"token": token, "client": "boss-hosting-desktop", "protocol": "2.0"})
                    rpc(
                        2,
                        "platform.login",
                        {
                            "base_url": self.base_url,
                            "username": "demo_lead",
                            "password": "demo-password-123",
                        },
                    )
                    mapped = rpc(
                        3,
                        "platform.confirm_mapping",
                        {
                            "boss_account_label": "主号A",
                            "boss_published_title": "数控车床操作工",
                            "company_id": 10,
                            "job_id": 101,
                            "wordbook_id": 501,
                            "reply_enabled": True,
                        },
                    )["result"]
                    self.assertEqual(mapped["job_id"], 101)
                    self.assertIsNotNone(mapped.get("effective_wordbook"))
                    self.assertTrue(mapped["effective_wordbook"]["is_personal_override"])

                    # 1. Personal draft takes priority over published v4 and caches to cloud_wordbooks/job_101.md
                    wb_personal = p_client.fetch_effective_wordbook_markdown(job_id=101, wordbook_id=501)
                    self.assertTrue(wb_personal["is_personal_override"])
                    self.assertEqual(wb_personal["source"], "personal_override")
                    cache_file = Path(wb_personal["cache_path"])
                    self.assertEqual(cache_file.name, "job_101.md")
                    self.assertEqual(cache_file.parent.name, "cloud_wordbooks")
                    self.assertIn("五轴加工", cache_file.read_text(encoding="utf-8"))

                    # 2. run.start auto-loads the live cloud wordbook into ElectronGreetingLoop even with zero local .md
                    started = rpc(4, "run.start", {"target_count": 3})["result"]
                    self.assertEqual(started["active_job_id"], "cloud:101")
                    self.assertEqual(started["active_wordbook"]["source"], "personal_override")
                    self.assertIn("个人草稿", started["active_wordbook"]["display_label"])
                    self.assertEqual(len(captured_loop_configs), 1)
                    self.assertEqual(captured_loop_configs[0].profile_path.resolve(), cache_file.resolve())

                    # Wait briefly for _FakeLoop completion so next check has clean state
                    time.sleep(0.1)

                    # 3. When personal draft is absent, falls back cleanly to published v4
                    self.state.wordbook_has_personal_override = False
                    wb_published = p_client.fetch_effective_wordbook_markdown(job_id=101, wordbook_id=501)
                    self.assertFalse(wb_published["is_personal_override"])
                    self.assertEqual(wb_published["source"], "team_published")
                    self.assertEqual(wb_published["published_version"], 4)
                    self.assertIn("正式版 v1.3", wb_published["display_label"])
                    self.assertNotIn("v4", wb_published["display_label"])
                    self.assertNotIn("五轴加工", Path(wb_published["cache_path"]).read_text(encoding="utf-8"))
                finally:
                    client_conn.close()
                    t.join(timeout=3.0)
                    srv.shutdown()
            finally:
                if old_state_env is None:
                    os.environ.pop("BOSS_HOSTING_DESKTOP_STATE_DIR", None)
                else:
                    os.environ["BOSS_HOSTING_DESKTOP_STATE_DIR"] = old_state_env

    def test_cloud_reply_routes_to_platform_sql_knowledge_chats_and_unanswered(self) -> None:
        scripts_dir = str(ROOT / "engine" / "combined_reply" / "backend" / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import cloud as cloud_mod  # noqa: E402

        client = pc.PlatformClient(self.base_url, in_memory=True)
        client.login("demo_lead", "demo-password-123")
        client.confirm_daily_mapping(
            boss_account_label="专员A",
            boss_published_title="数控车床操作工",
            company_id=10,
            job_id=101,
            wordbook_id=501,
            reply_enabled=True,
        )

        # Notice cfg has NO legacy cloud_url/cloud_username: proves new platform works standalone!
        cfg = {
            "reply_style": "自然亲切",
            "reply_identity": "hr-sim",
            "allowed_jobs": ["示例智造科技有限公司"],
        }
        cloud = cloud_mod.Cloud(cfg, platform_client=client)
        self.assertTrue(cloud.use_platform_knowledge())

        # 1. Normal knowledge-hit reply -> queries /api/v1/knowledge/query (hr-sim) + ingests /api/v1/chats/ingest
        normal_req = {
            "request_id": "req-kb-01",
            "snapshot": {
                "conversation_id": "conv-cand-01",
                "candidate_name": "示例求职者甲",
                "candidate_uid": "uid-cand-01",
                "job_id": "示例智造科技有限公司",
                "job_title": "数控车床操作工",
                "knowledge_position": "数控车床操作工",
                "messages": [
                    {"id": "m1", "role": "candidate", "text": "请问这个岗位工资多少？包吃住吗？"},
                ],
            },
        }
        res_ok = cloud.generate(normal_req)
        cloud.flush_platform_hooks(timeout=3.0)

        self.assertEqual(res_ok["action"], "reply")
        self.assertEqual(res_ok["knowledge_source"], "platform_sql_knowledge")
        self.assertFalse(res_ok["needs_verification"])
        self.assertIn("7500", res_ok["text"])
        self.assertEqual(len(self.state.knowledge_calls), 1)
        self.assertEqual(self.state.knowledge_calls[0]["job_id"], 101)
        self.assertEqual(self.state.knowledge_calls[0]["company_id"], 10)
        self.assertEqual(self.state.knowledge_calls[0]["identity_id"], "hr-sim")
        self.assertEqual(len(self.state.chats), 1)
        self.assertEqual(self.state.chats[0]["job_id"], 101)
        self.assertEqual(self.state.chats[0]["candidate_name"], "示例求职者甲")
        messages = self.state.chats[0]["messages"]
        # The platform stores one outgoing message for each generated segment.
        self.assertTrue(res_ok["segments"])
        self.assertEqual([m["source"] for m in messages], ["manual"] + ["auto_rag"] * len(res_ok["segments"]))
        self.assertEqual([m["content"] for m in messages[1:]], res_ok["segments"])
        self.assertEqual(len(self.state.unanswered), 0)

        # 2. Uncovered question (needs_verification=True) -> fallback reply + reports /api/v1/unanswered-questions + ingests chat
        gap_req = {
            "request_id": "req-kb-02",
            "snapshot": {
                "conversation_id": "conv-cand-02",
                "candidate_name": "示例求职者乙",
                "candidate_uid": "uid-cand-02",
                "job_id": "示例智造科技有限公司",
                "job_title": "数控车床操作工",
                "knowledge_position": "数控车床操作工",
                "messages": [
                    {"id": "m2", "role": "candidate", "text": "请问园区有没有免费停车场和夫妻房？"},
                ],
            },
        }
        res_gap = cloud.generate(gap_req)
        cloud.flush_platform_hooks(timeout=3.0)

        self.assertEqual(res_gap["action"], "reply")
        self.assertTrue(res_gap["needs_verification"])
        self.assertIn("handoff", res_gap)
        self.assertEqual(len(self.state.unanswered), 1)
        self.assertEqual(self.state.unanswered[0]["job_id"], 101)
        self.assertEqual(self.state.unanswered[0]["company_id"], 10)
        self.assertIn("停车场", self.state.unanswered[0]["question_text"])
        self.assertEqual(len(self.state.chats), 2)
        self.assertEqual(self.state.chats[1]["messages"][-1]["source"], "fallback")

        # 3. Offline mode gracefully falls back to legacy cloud RAG path
        client.set_offline_mode(True)
        offline_cloud = cloud_mod.Cloud(
            {
                **cfg,
                "cloud_url": "https://legacy-kb.example.test/rag",
                "cloud_username": "legacy_user",
            },
            platform_client=client,
        )
        self.assertFalse(offline_cloud.use_platform_knowledge())
        self.assertEqual(offline_cloud.base, "https://legacy-kb.example.test/rag/")

    def test_default_cloud_platform_url_and_legacy_localhost_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cipher = secrets_dpapi.InMemoryMockCipher()

            # 1. Fresh client defaults directly to the cloud /platform endpoint
            fresh_path = Path(tmp) / "fresh.dpapi"
            fresh = pc.PlatformClient(session_path=fresh_path, cipher=cipher)
            self.assertEqual(fresh.base_url, pc.DEFAULT_PLATFORM_BASE_URL)
            self.assertTrue(fresh.status()["using_default_base_url"])
            self.assertEqual(fresh.status()["default_base_url"], pc.DEFAULT_PLATFORM_BASE_URL)
            self.assertEqual(
                pc.normalize_base_url(pc.DEFAULT_PLATFORM_BASE_URL + "/"),
                pc.DEFAULT_PLATFORM_BASE_URL,
            )
            self.assertEqual(
                fresh._build_url("/health", base_url_override=pc.DEFAULT_PLATFORM_BASE_URL + "/"),
                f"{pc.DEFAULT_PLATFORM_BASE_URL}/api/v1/health",
            )
            self.assertEqual(
                fresh._build_url("/health", base_url_override=pc.DEFAULT_PLATFORM_BASE_URL),
                f"{pc.DEFAULT_PLATFORM_BASE_URL}/api/v1/health",
            )

            # 2. Legacy saved localhost:8095 / 127.0.0.1:8095 while unauthenticated auto-migrates
            for idx, legacy_url in enumerate(("http://127.0.0.1:8095", "http://localhost:8095/")):
                legacy_path = Path(tmp) / f"legacy_{idx}.dpapi"
                store = secrets_dpapi.SecretsStore(legacy_path, cipher=cipher)
                store.update({"platform_base_url": legacy_url})

                migrated = pc.PlatformClient(session_path=legacy_path, cipher=cipher)
                self.assertEqual(migrated.base_url, pc.DEFAULT_PLATFORM_BASE_URL)
                self.assertTrue(migrated.status()["using_default_base_url"])
                self.assertEqual(store.load().get("platform_base_url"), pc.DEFAULT_PLATFORM_BASE_URL)

            # 3. The previously used localhost server survives removal of the old session
            authed_path = Path(tmp) / "authed_legacy.dpapi"
            authed_store = secrets_dpapi.SecretsStore(authed_path, cipher=cipher)
            authed_store.update(
                {
                    "platform_base_url": "http://127.0.0.1:8095",
                    "platform_access_token": "tok-local-session-123",
                    "platform_user_json": json.dumps({"id": 1, "username": "dev_user", "role": "recruiter"}),
                }
            )
            authed_client = pc.PlatformClient(session_path=authed_path, cipher=cipher)
            self.assertFalse(authed_client.is_authenticated)
            self.assertEqual(authed_client.base_url, "http://127.0.0.1:8095")
            self.assertFalse(authed_client.status()["using_default_base_url"])

            # 4. Manual override back to localhost:8095 for local dev is preserved across unauthenticated restarts
            manual_path = Path(tmp) / "manual_override.dpapi"
            manual_client = pc.PlatformClient(session_path=manual_path, cipher=cipher)
            manual_client.set_base_url("http://127.0.0.1:8095")
            reloaded_manual = pc.PlatformClient(session_path=manual_path, cipher=cipher)
            self.assertEqual(reloaded_manual.base_url, "http://127.0.0.1:8095")
            self.assertFalse(reloaded_manual.status()["using_default_base_url"])

            # Resetting back to default cloud URL clears custom flag
            reloaded_manual.set_base_url(pc.DEFAULT_PLATFORM_BASE_URL + "/")
            reloaded_default = pc.PlatformClient(session_path=manual_path, cipher=cipher)
            self.assertEqual(reloaded_default.base_url, pc.DEFAULT_PLATFORM_BASE_URL)
            self.assertTrue(reloaded_default.status()["using_default_base_url"])


if __name__ == "__main__":
    unittest.main()
