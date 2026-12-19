"""Unified local state directory helpers for Boss Hosting Desktop.

All runtime state is physically isolated under ``%LOCALAPPDATA%\\BossHostingDesktop``
(overridable via ``BOSS_HOSTING_DESKTOP_STATE_DIR`` for tests). Legacy Codex paths
are never read or written.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import time

STATE_DIR_ENV = "BOSS_HOSTING_DESKTOP_STATE_DIR"
APP_STATE_FOLDER = "BossHostingDesktop"


def engine_root() -> Path:
    """Return the ``engine/`` directory containing Python core modules and assets."""
    return Path(__file__).resolve().parent


def references_dir() -> Path:
    """Return the ``engine/references/`` directory."""
    return engine_root() / "references"


def templates_dir() -> Path:
    """Return the ``engine/templates/`` directory."""
    return engine_root() / "templates"


def state_dir() -> Path:
    """Return the isolated desktop state root directory.

    Priority:
    1. ``BOSS_HOSTING_DESKTOP_STATE_DIR`` (primary isolation/test env var)
    2. ``%LOCALAPPDATA%\\BossHostingDesktop`` (default Windows desktop state root)
    """
    configured = (os.environ.get(STATE_DIR_ENV) or "").strip()
    if configured:
        return Path(configured).expanduser()
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / APP_STATE_FOLDER
    return Path.home() / "AppData" / "Local" / APP_STATE_FOLDER


def ledger_db_path() -> Path:
    return state_dir() / "ledger.sqlite3"


def reply_state_dir() -> Path:
    configured = (os.environ.get("BOSS_HOSTING_REPLY_STATE_DIR") or "").strip()
    if configured:
        return Path(configured).expanduser()
    return state_dir()


def reply_db_path() -> Path:
    return reply_state_dir() / "reply.sqlite3"


def secrets_path() -> Path:
    return state_dir() / "secrets.dpapi"


def platform_session_path() -> Path:
    return state_dir() / "platform_session.dpapi"


def settings_path() -> Path:
    return state_dir() / "settings.json"


def logs_dir() -> Path:
    return state_dir() / "logs"


def updates_dir() -> Path:
    return state_dir() / "updates"


def error_reports_queue_path() -> Path:
    return state_dir() / "error_reports_queue.json"


def platform_retry_queue_path() -> Path:
    return state_dir() / "platform_retry_queue.json"


def wordbook_versions_path() -> Path:
    return state_dir() / "wordbook_versions.json"


def performance_sync_state_path() -> Path:
    return state_dir() / "performance_sync_state.json"


def boss_jobs_fetch_timings_path() -> Path:
    return state_dir() / "boss_jobs_fetch_timings.json"


def followup_state_path() -> Path:
    return state_dir() / "followup_state.json"


def hosting_schedule_path() -> Path:
    return state_dir() / "hosting_schedule.json"


def manual_reminders_state_path() -> Path:
    return state_dir() / "manual_reminders_state.json"


def workflow_root() -> Path:
    return state_dir() / "workflow"


def resume_capture_cache_dir() -> Path:
    return state_dir() / "resume-capture-cache"


def prune_resume_capture_cache(*, now: float | None = None) -> int:
    """Remove aged screenshots written by the desktop OCR worker, including interrupted runs."""
    cutoff = (time.time() if now is None else now) - 7 * 24 * 60 * 60
    root = resume_capture_cache_dir()

    def is_reparse_point(info: os.stat_result) -> bool:
        return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)

    try:
        root_info = root.lstat()
        if not stat.S_ISDIR(root_info.st_mode) or is_reparse_point(root_info):
            return 0
        runs = list(root.iterdir())
    except OSError:
        return 0

    removed = 0
    for run in runs:
        if re.fullmatch(r"resume_[A-Za-z0-9_-]+\.(?:webp|png|jpg)", run.name):
            try:
                finfo = run.lstat()
                if stat.S_ISREG(finfo.st_mode) and not is_reparse_point(finfo) and finfo.st_mtime < cutoff:
                    run.unlink()
                    removed += 1
            except OSError:
                pass
            continue
        if not re.fullmatch(r"boss-ocr-[a-z0-9_]+", run.name):
            continue
        try:
            folder_info = run.lstat()
            if not stat.S_ISDIR(folder_info.st_mode) or is_reparse_point(folder_info):
                continue
        except OSError:
            continue
        for name in ("resume-crop.png", "resume-crop-marked.png"):
            image = run / name
            try:
                info = image.lstat()
                if stat.S_ISREG(info.st_mode) and not is_reparse_point(info) and info.st_mtime < cutoff:
                    image.unlink()
                    removed += 1
            except OSError:
                continue
        if folder_info.st_mtime < cutoff:
            try:
                run.rmdir()
            except OSError:
                pass
    return removed


def startup_dir() -> Path:
    return state_dir() / "startup"


def launches_dir() -> Path:
    return state_dir() / "launches"


def cloud_wordbooks_dir() -> Path:
    return state_dir() / "cloud_wordbooks"


def project_metadata_dir() -> Path:
    configured = (os.environ.get("BOSS_PROJECT_METADATA_DIR") or "").strip()
    if configured:
        return Path(configured).expanduser()
    return state_dir() / "project-metadata"
