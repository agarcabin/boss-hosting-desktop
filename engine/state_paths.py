"""Unified local state directory helpers for Boss Hosting Desktop.

All runtime state is physically isolated under ``%LOCALAPPDATA%\\BossHostingDesktop``
(overridable via ``BOSS_HOSTING_DESKTOP_STATE_DIR`` for tests). Legacy Codex paths
are never read or written.
"""
from __future__ import annotations

import os
from pathlib import Path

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


def workflow_root() -> Path:
    return state_dir() / "workflow"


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
