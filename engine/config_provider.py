"""Configuration provider abstraction for Boss Hosting Desktop.

MVP uses ``LocalDesktopConfigProvider``:
- Reads the HR company/job tree from ``Desktop\\自动招呼\\02 招呼配置``.
- Safely updates key switches in HR Markdown job files (validated via ``hr_job.parse``).
- Persists non-sensitive app settings in ``%LOCALAPPDATA%\\BossHostingDesktop\\settings.json``.
- Stores all sensitive credentials exclusively via ``SecretsStore`` (Windows DPAPI).

Phase 3 reserves ``JieboConsoleConfigProvider`` for remote configuration center sync
without requiring any server-side changes during MVP.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
import copy
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

import hr_job
import local_catalog
import secrets_dpapi
import state_paths
import workspace_paths

_DEPRECATED_DEEPSEEK_MODEL_ALIASES: dict[str, str] = {
    "deepseek-chat": "deepseek-flash",
    "deepseek-reasoner": "deepseek-v4-pro",
}


def normalize_llm_model(model: Any, *, default: str = "deepseek-flash") -> str:
    raw = str(model or "").strip()
    if not raw:
        return default
    return _DEPRECATED_DEEPSEEK_MODEL_ALIASES.get(raw.lower(), raw)


DEFAULT_LLM_PRESETS: dict[str, dict[str, str]] = {
    "deepseek": {
        "label": "DeepSeek (默认)",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-flash",
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
    },
    "custom": {
        "label": "自定义 OpenAI 兼容接口",
        "base_url": "",
        "model": "",
    },
}

FOLLOWUP_DATE_RANGES: frozenset[str] = frozenset({"today", "yesterday", "recent_3d", "recent_7d", "all"})
_FOLLOWUP_CUSTOM_RANGE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s*(?:\.\.|~|,|到|至)\s*(\d{4}-\d{2}-\d{2})$")
_FOLLOWUP_AT_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def validate_followup_date_range(value: Any) -> str:
    norm = str(value or "").strip().lower()
    if norm in FOLLOWUP_DATE_RANGES:
        return norm
    m = _FOLLOWUP_CUSTOM_RANGE_RE.fullmatch(norm)
    if m:
        from datetime import date as _date

        try:
            start_d = _date.fromisoformat(m.group(1))
            end_d = _date.fromisoformat(m.group(2))
        except ValueError as exc:
            raise ValueError("invalid_followup_date_range") from exc
        if start_d <= end_d:
            return f"{start_d.isoformat()}..{end_d.isoformat()}"
    raise ValueError("invalid_followup_date_range")


def validate_followup_interval_hours(value: Any) -> int:
    if type(value) is not int or not 1 <= value <= 168:
        raise ValueError("invalid_followup_interval_hours")
    return value


def validate_followup_at_time(value: Any) -> str:
    norm = str(value or "").strip()
    if not _FOLLOWUP_AT_TIME_RE.fullmatch(norm):
        raise ValueError("invalid_followup_at_time")
    return norm


DEFAULT_SETTINGS: dict[str, Any] = {
    "version": 1,
    "llm_preset": "deepseek",
    "llm_base_url": "https://api.deepseek.com/v1",
    "llm_model": "deepseek-flash",
    "llm_timeout_seconds": 30,
    "llm_confidence_threshold": 0.65,
    "mouse_trajectory_enabled": False,
    "input_avoidance_enabled": True,
    "boss_window_lost_check_enabled": True,
    "exit_with_boss": True,
    "keep_awake": True,
    "prevent_lock": True,
    "background_hosting": False,
    "secondary_hosting": False,
    "smart_background": True,
    "auto_start_tray": False,
    "check_beta_updates": False,
    "reply_style": "自然亲切",
    "reply_quiet_seconds": 30,
    "default_greeting_target": 150,
    "default_max_views": 300,
    "default_min_score": 70,
    "boss_exe_path": "",
    "followup_date_range": "today",
    "followup_reply_peer_read_unreplied": True,
    "followup_reply_we_unreplied": True,
    "followup_before_greeting": False,
    "followup_after_greeting": True,
    "followup_at_time_enabled": False,
    "followup_at_time": "18:00",
    "followup_interval_enabled": False,
    "followup_interval_hours": 2,
}

SENSITIVE_KEYS = frozenset(secrets_dpapi.SECRET_FIELDS)


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".cfg-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _format_bool_switch(value: bool) -> str:
    return "开" if bool(value) else "关"


def _format_seconds(value: float | int) -> str:
    num = float(value)
    if num < 0 or num > 86400:
        raise ValueError("invalid_seconds_range")
    if num.is_integer():
        return f"{int(num)} 秒"
    return f"{num:g} 秒"


def _format_days(value: float | int) -> str:
    num = float(value)
    if num < 0 or num > 3650:
        raise ValueError("invalid_days_range")
    if num.is_integer():
        return f"{int(num)} 天"
    return f"{num:g} 天"


# Mapping from API switch key -> (canonical label in ## 三、其他配置, alias labels, formatter)
_SWITCH_SPECS: dict[str, tuple[str, tuple[str, ...], Any]] = {
    "greeting_mode": (
        "三句招呼（关闭为单句）",
        ("三句招呼（关闭为单句）",),
        lambda v: _format_bool_switch(v == "triple" if isinstance(v, str) else bool(v)),
    ),
    "triple_greeting": (
        "三句招呼（关闭为单句）",
        ("三句招呼（关闭为单句）",),
        lambda v: _format_bool_switch(bool(v)),
    ),
    "ai_total_review": (
        "AI优缺点判断",
        ("AI优缺点判断", "AI总评"),
        lambda v: _format_bool_switch(bool(v)),
    ),
    "overall_review": (
        "减分至合格线后AI整体复盘",
        ("减分至合格线后AI整体复盘",),
        lambda v: _format_bool_switch(bool(v)),
    ),
    "overall_review_on_pass": (
        "过及格线就进行AI整体复盘",
        ("过及格线就进行AI整体复盘",),
        lambda v: _format_bool_switch(bool(v)),
    ),
    "preferred_location_filter_enabled": (
        "偏好地点筛选",
        ("偏好地点筛选",),
        lambda v: _format_bool_switch(bool(v)),
    ),
    "coworker_days": (
        "同事几天以上可打招呼（填 0 为不判断同事）",
        (
            "同事几天以上可打招呼",
            "同事几天以上可打招呼（填 0 为不判断同事）",
            "同事几天以上可打招呼（填0为不判断同事）",
        ),
        _format_days,
    ),
    "average_seconds": (
        "单简历查看时间不低于",
        (
            "单简历查看时间不低于",
            "单简历查看时间（为期望平均值）",
            "单简历查看时间（不足时补足）",
        ),
        _format_seconds,
    ),
    "rest_seconds": (
        "连续招呼五次后额外休息",
        ("连续招呼五次后额外休息", "查看十人后休息"),
        _format_seconds,
    ),
}


def patch_hr_job_markdown(markdown_text: str, switches: dict[str, Any]) -> str:
    """Safely update key settings inside ``## 三、其他配置`` and validate with ``hr_job.parse``."""
    if not isinstance(switches, dict) or not switches:
        raise ValueError("switches_required")
    unknown = set(switches) - set(_SWITCH_SPECS)
    if unknown:
        raise ValueError(f"unsupported_job_switches:{','.join(sorted(unknown))}")

    has_bom = markdown_text.startswith("\ufeff")
    body = markdown_text[1:] if has_bom else markdown_text
    newline = "\r\n" if "\r\n" in body else "\n"
    lines = body.splitlines()

    # Locate "## 三、其他配置" section boundaries
    sec_start = None
    sec_end = len(lines)
    for idx, line in enumerate(lines):
        if re.fullmatch(r"##\s*三、其他配置\s*[：:]?\s*", line):
            sec_start = idx
            continue
        if sec_start is not None and re.match(r"^##\s+", line):
            # Note: "## 偏好地点筛选：开/关" is an inline switch inside 三、其他配置, not a new section
            if not re.fullmatch(r"##\s*偏好地点筛选\s*[：:]\s*(?:开|关)\s*", line):
                sec_end = idx
                break
    if sec_start is None:
        raise ValueError("other_settings_section_missing")

    section_lines = lines[sec_start + 1 : sec_end]

    for key, raw_value in switches.items():
        canonical_label, aliases, formatter = _SWITCH_SPECS[key]
        formatted = formatter(raw_value)
        alias_pattern = "|".join(re.escape(a) for a in aliases)
        line_re = re.compile(
            rf"^(\s*(?:[-*]\s+)?(?:##\s*)?)({alias_pattern})(\s*[：:]\s*)(.*)$"
        )
        replaced = False
        for i, sec_line in enumerate(section_lines):
            m = line_re.match(sec_line)
            if m:
                section_lines[i] = f"{m.group(1)}{m.group(2)}{m.group(3)}{formatted}"
                replaced = True
                break
        if not replaced:
            section_lines.append(f"{canonical_label}：{formatted}")

    rebuilt_lines = lines[: sec_start + 1] + section_lines + lines[sec_end:]
    rebuilt = newline.join(rebuilt_lines)
    if body.endswith(("\n", "\r\n")):
        rebuilt += newline
    if has_bom:
        rebuilt = "\ufeff" + rebuilt

    # Validate before returning — guarantees no corrupt HR job markdown is ever written.
    hr_job.parse(rebuilt)
    return rebuilt


class ConfigProvider(ABC):
    """Abstract configuration provider contract for MVP local & Phase 3 remote console."""

    provider_id: str = "abstract"
    supports_remote_sync: bool = False

    @abstractmethod
    def list_jobs(self) -> dict[str, Any]:
        """Return company/position tree, flat jobs list, and parse errors."""

    @abstractmethod
    def get_job(self, job_ref: str) -> dict[str, Any]:
        """Return full parsed details, switches, and markdown preview for one job."""

    @abstractmethod
    def update_job_switches(self, job_ref: str, switches: dict[str, Any]) -> dict[str, Any]:
        """Safely update key switches for a job and return updated job descriptor."""

    @abstractmethod
    def get_settings(self) -> dict[str, Any]:
        """Return non-sensitive settings plus masked secret status (never plaintext keys)."""

    @abstractmethod
    def save_settings(
        self,
        settings_patch: dict[str, Any] | None = None,
        secrets_patch: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persist non-sensitive settings and DPAPI-encrypted secrets."""

    @abstractmethod
    def get_runtime_secrets(self) -> dict[str, str]:
        """Return decrypted secrets strictly for in-process runtime clients."""

    @abstractmethod
    def import_rag_file(self, source_path: str | Path, *, delete_source: bool = False) -> dict[str, Any]:
        """Import a local RAG JSON configuration directly into DPAPI storage."""

    def sync_metadata(self) -> dict[str, Any]:
        """Extension hook for Phase 3 remote version/sync checks."""
        return {
            "provider": self.provider_id,
            "supports_remote_sync": self.supports_remote_sync,
            "synced": True,
            "version": None,
        }


class LocalDesktopConfigProvider(ConfigProvider):
    """MVP configuration provider backed by Desktop job folders + local JSON + DPAPI."""

    provider_id = "local_desktop"
    supports_remote_sync = False

    def __init__(
        self,
        *,
        configs_root: Path | str | None = None,
        settings_file: Path | str | None = None,
        secrets_store: secrets_dpapi.SecretsStore | None = None,
    ):
        self._configs_root = Path(configs_root) if configs_root is not None else None
        self.settings_file = (
            Path(settings_file) if settings_file is not None else state_paths.settings_path()
        )
        self.secrets = secrets_store or secrets_dpapi.default_store()

    @property
    def configs_root(self) -> Path:
        if self._configs_root is not None:
            return self._configs_root
        return workspace_paths.configs_dir()

    def _extract_switches(self, parsed: dict[str, Any]) -> dict[str, Any]:
        return {
            "greeting_mode": parsed.get("greeting_mode", "single"),
            "triple_greeting": parsed.get("greeting_mode") == "triple",
            "ai_total_review": bool(parsed.get("ai_total_review", False)),
            "overall_review": bool(parsed.get("overall_review", True)),
            "overall_review_on_pass": bool(parsed.get("overall_review_on_pass", False)),
            "preferred_location_filter_enabled": bool(
                parsed.get("preferred_location_filter_enabled", True)
            ),
            "coworker_days": parsed.get("coworker_days", 7),
            "average_seconds": parsed.get("average_seconds", 30),
            "rest_seconds": parsed.get("rest_seconds", 30),
        }

    def _resolve_job_entry(self, job_ref: str) -> tuple[dict[str, Any], Path]:
        catalog = local_catalog.scan(self.configs_root)
        ref = str(job_ref or "").strip()
        if not ref:
            raise ValueError("job_ref_required")
        for item in catalog["projects"]:
            if item.get("project_id") == ref or str(item.get("profile")) == ref:
                return item, Path(item["profile"])
        candidate = Path(ref)
        if candidate.is_file():
            resolved = candidate.resolve()
            root_resolved = self.configs_root.resolve()
            if not resolved.is_relative_to(root_resolved):
                raise ValueError("job_path_outside_configs_root")
            for item in catalog["projects"]:
                if Path(item["profile"]).resolve() == resolved:
                    return item, resolved
        raise FileNotFoundError(f"job_not_found:{ref}")

    def list_jobs(self) -> dict[str, Any]:
        if self._configs_root is None:
            workspace_paths.ensure_desktop_layout()
        catalog = local_catalog.scan(self.configs_root)
        enriched_companies = []
        for comp in catalog["companies"]:
            positions = []
            for pos in comp["positions"]:
                entry = dict(pos)
                try:
                    raw = Path(pos["profile"]).read_text(encoding="utf-8-sig")
                    if hr_job.is_hr(raw):
                        parsed = hr_job.parse(raw)
                        entry["switches"] = self._extract_switches(parsed)
                except (OSError, ValueError):
                    entry["switches"] = {}
                positions.append(entry)
            enriched_companies.append(dict(comp, positions=positions))
        return {
            "provider": self.provider_id,
            "root": catalog["root"],
            "missing": catalog["missing"],
            "company_count": len(enriched_companies),
            "job_count": len(catalog["projects"]),
            "companies": enriched_companies,
            "jobs": catalog["projects"],
            "errors": catalog["errors"],
        }

    def get_job(self, job_ref: str) -> dict[str, Any]:
        item, path = self._resolve_job_entry(job_ref)
        raw = path.read_text(encoding="utf-8-sig")
        parsed = hr_job.parse(raw) if hr_job.is_hr(raw) else {}
        return {
            "project_id": item["project_id"],
            "company": item["company"],
            "position": item["position"],
            "display_name": item["display_name"],
            "profile": str(path),
            "is_hr_format": hr_job.is_hr(raw),
            "switches": self._extract_switches(parsed) if parsed else {},
            "parsed": parsed,
            "markdown": raw,
        }

    def update_job_switches(self, job_ref: str, switches: dict[str, Any]) -> dict[str, Any]:
        _, path = self._resolve_job_entry(job_ref)
        original = path.read_text(encoding="utf-8")
        if not hr_job.is_hr(original):
            raise ValueError("job_file_not_hr_markdown_format")
        updated = patch_hr_job_markdown(original, switches)
        _atomic_write_text(path, updated)
        return self.get_job(str(path))

    def _load_raw_settings(self) -> dict[str, Any]:
        merged = copy.deepcopy(DEFAULT_SETTINGS)
        has_explicit_beta_pref = False
        if self.settings_file.is_file():
            data = json.loads(self.settings_file.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                if data.get("secondary_hosting") and "background_hosting" not in data:
                    data.update(background_hosting=True, secondary_hosting=False, smart_background=True)
                has_explicit_beta_pref = "check_beta_updates" in data
                for key, value in data.items():
                    if key not in SENSITIVE_KEYS:
                        merged[key] = value
        if not has_explicit_beta_pref:
            try:
                import updater as updater_mod
                ver_info = updater_mod.load_installed_version_info()
                if str(ver_info.get("channel") or "").strip().lower() == "beta":
                    merged["check_beta_updates"] = True
            except Exception:
                pass
        merged["llm_model"] = normalize_llm_model(merged.get("llm_model"))
        return merged

    def get_settings(self) -> dict[str, Any]:
        settings = self._load_raw_settings()
        return {
            "provider": self.provider_id,
            "settings": settings,
            "secrets": self.secrets.masked_summary(),
            "llm_presets": copy.deepcopy(DEFAULT_LLM_PRESETS),
        }

    def save_settings(
        self,
        settings_patch: dict[str, Any] | None = None,
        secrets_patch: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        current = self._load_raw_settings()
        merged_secrets: dict[str, Any] = dict(secrets_patch or {})

        for key, value in (settings_patch or {}).items():
            if key in SENSITIVE_KEYS:
                # Never allow sensitive keys to land in plaintext settings.json
                merged_secrets[key] = value
                continue
            if key == "llm_timeout_seconds":
                timeout = float(value)
                if not 3 <= timeout <= 180:
                    raise ValueError("invalid_llm_timeout_seconds")
                current[key] = timeout
            elif key == "llm_confidence_threshold":
                threshold = float(value)
                if not 0.0 <= threshold <= 1.0:
                    raise ValueError("invalid_llm_confidence_threshold")
                current[key] = threshold
            elif key == "llm_base_url":
                url = str(value or "").strip()
                if url and not url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
                    raise ValueError("invalid_llm_base_url")
                current[key] = url.rstrip("/")
            elif key == "llm_model":
                current[key] = normalize_llm_model(value)
            elif key == "followup_date_range":
                current[key] = validate_followup_date_range(value)
            elif key == "followup_interval_hours":
                current[key] = validate_followup_interval_hours(value)
            elif key == "followup_at_time":
                current[key] = validate_followup_at_time(value)
            elif key in (
                "boss_window_lost_check_enabled",
                "exit_with_boss",
                "keep_awake",
                "prevent_lock",
                "background_hosting",
                "secondary_hosting",
                "smart_background",
                "followup_reply_peer_read_unreplied",
                "followup_reply_we_unreplied",
                "followup_before_greeting",
                "followup_after_greeting",
                "followup_at_time_enabled",
                "followup_interval_enabled",
            ):
                current[key] = bool(value)
            else:
                current[key] = value

        _atomic_write_text(
            self.settings_file,
            json.dumps(current, ensure_ascii=False, indent=2) + "\n",
        )
        if merged_secrets:
            self.secrets.update(merged_secrets)
        return self.get_settings()

    def get_runtime_secrets(self) -> dict[str, str]:
        return self.secrets.load()

    def import_rag_file(
        self,
        source_path: str | Path,
        *,
        delete_source: bool = False,
    ) -> dict[str, Any]:
        return self.secrets.import_rag_json_file(source_path, delete_source=delete_source)


class JieboConsoleConfigProvider(ConfigProvider):
    """Phase 3 placeholder contract for remote configuration console synchronization.

    Design contract (reserved for Phase 3):
    - Consumes remote console endpoint configured at runtime via DPAPI (never hardcoded).
    - Supports ETag/version-checked read-through caching into local read-only snapshots.
    - Enforces fail-closed validation on remote job schemas before activation.
    """

    provider_id = "jiebo_console"
    supports_remote_sync = True

    def __init__(self, *, console_base_url: str = "", secrets_store: secrets_dpapi.SecretsStore | None = None):
        self.console_base_url = console_base_url
        self.secrets = secrets_store

    def _reserved(self) -> None:
        raise NotImplementedError("jiebo_console_provider_reserved_for_phase3")

    def list_jobs(self) -> dict[str, Any]:
        self._reserved()

    def get_job(self, job_ref: str) -> dict[str, Any]:
        self._reserved()

    def update_job_switches(self, job_ref: str, switches: dict[str, Any]) -> dict[str, Any]:
        self._reserved()

    def get_settings(self) -> dict[str, Any]:
        self._reserved()

    def save_settings(
        self,
        settings_patch: dict[str, Any] | None = None,
        secrets_patch: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._reserved()

    def get_runtime_secrets(self) -> dict[str, str]:
        self._reserved()

    def import_rag_file(self, source_path: str | Path, *, delete_source: bool = False) -> dict[str, Any]:
        self._reserved()

    def sync_metadata(self) -> dict[str, Any]:
        return {
            "provider": self.provider_id,
            "supports_remote_sync": True,
            "synced": False,
            "status": "reserved_for_phase3",
            "version": None,
        }
