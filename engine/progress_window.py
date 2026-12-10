"""Small Windows progress and control window for a recruiting run."""

from __future__ import annotations
import workspace_paths

import argparse
import contextlib
import threading
import stop_controller
import run_safety
import ctypes
import ctypes.wintypes as wintypes
import io
import json
import math
import os
import sqlite3
import time
import tkinter as tk
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tkinter import messagebox

import ledger
import daily_metrics
import display_switch
from overlay_native import NativeRoot
from keep_awake import KeepAwake
from report_paths import report_path
from report_snapshot import create as report_snapshot
from workflow_paths import workflow_dir


CN_TZ = timezone(timedelta(hours=8))
SW_HIDE = 0
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

STATUS_WIDTH = 710
BUTTON_WIDTH = 400
PANEL_HEIGHT = 80
PANEL_TOP = 6
PANEL_ALPHA = 0.78
TRANSPARENT_KEY = "#010203"
PANEL_BG = "#17212B"
PANEL_FG = "#E8EEF5"
PANEL_MUTED = "#AAB8C7"
PANEL_BORDER = "#3C4D5D"
BUTTON_BG = "#30404F"
BUTTON_ACTIVE_BG = "#42576A"
BUTTON_DISABLED_BG = "#26333E"
BUTTON_BORDER = "#3C4D5D"
DISPLAY_BUTTON_COLORS = dict(yellow=('#FACC15','#FDE047'),green=('#22C55E','#4ADE80'))
SIGNAL_COLORS = dict(green='#4ADE80',yellow='#F6C857',red='#EF6262',gray='#94A3B8')
COMBINED_WIDTH = 866
COMBINED_HEIGHT = 148
EDGE_WIDTH = 264
EDGE_HEIGHT = 9
EDGE_SIGNAL_WIDTH = 38
EDGE_COLLAPSE_DELAY_MS = 280
EDGE_TRACK = '#405160'
EDGE_PROGRESS = '#72DBCA'
COMBINED_MODES = {
    'mapping': ('岗位匹配', 'yellow'),
    'greeting': ('正在招呼', 'green'),
    'reply': ('正在回复', 'green'),
    'quiet': ('等待新消息', 'green'),
    'switching': ('正在交接', 'yellow'),
    'paused': ('已暂停', 'yellow'),
    'blocked': ('运行受阻', 'red'),
    'listening': ('正在监听', 'green'),
    'stopping': ('正在终止', 'yellow'),
    'stopped': ('已结束', 'gray'),
}
COMBINED_COMMAND_LABELS = {
    'pause': '已请求暂停，等待安全交接',
    'resume': '已请求继续',
    'stop': '已请求终止，正在等待收尾',
    'toggle_display': '已请求切屏，等待安全交接',
    'reply_current': '已请求优先回复当前会话',
    'settings': '已请求打开回复设置',
    'reply_report': '已请求打开回复报告',
}


def read_combined_snapshot(path):
    try:
        snapshot = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(snapshot, dict) or snapshot.get('mode') not in COMBINED_MODES:
            raise ValueError('invalid_combined_snapshot')
        return snapshot
    except FileNotFoundError:
        return dict(mode='mapping', health='yellow', detail='正在等待运行器完成岗位准备')
    except (OSError, ValueError, TypeError):
        return dict(mode='blocked', health='red', detail='合并运行状态暂时无法读取')


def nonnegative_number(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value < 0:
        return None
    return value


def combined_status(reply):
    mode = reply['mode']
    label, default_health = COMBINED_MODES[mode]
    health = reply.get('health')
    signal = health if health in ('red', 'yellow', 'green') else default_health
    progress = nonnegative_number(reply.get('progress'))
    eta = ''
    if mode == 'quiet':
        seconds = nonnegative_number(reply.get('quiet_seconds'))
        if seconds is None:
            seconds = nonnegative_number(reply.get('remaining_seconds'))
        if seconds is not None:
            eta = f'静默倒计时 {math.ceil(seconds)} 秒'
            if progress is None:
                progress = 1 - min(1, seconds / 30)
    elif mode == 'reply':
        seconds = nonnegative_number(reply.get('remaining_seconds'))
        eta = f'预计剩余 {math.ceil(seconds)} 秒' if seconds is not None else '回复处理中'
    else:
        progress = None
    return label, signal, eta, min(1, progress) if progress is not None else None


def combined_metrics(reply, eta):
    fields = []
    for field, label in (('pending', '待回复'), ('sent', '已回复'), ('handoff', '待人工')):
        value = nonnegative_number(reply.get(field))
        fields.append(f'{label} {int(value) if value is not None else "—"}')
    return ' · '.join(fields + ([eta] if eta else []))


def indicator(data):
    state=data['state']
    if state=='stopped':return 'gray','已结束'
    interrupt=data.get('interrupt_status') or ''
    if (state in ('login_required','expired') or
        interrupt.startswith(('failed','not_bound')) or interrupt=='unconfirmed' or
        data.get('scheduler_state') in ('needs_attention','needs_page') or data.get('stage_overdue') or
        data.get('warnings') or data.get('error') and not data.get('foreground_waiting')):
        return 'red','等待人工登录' if state=='login_required' else '运行异常'
    if data.get('foreground_required'):
        return 'yellow','需要前台'
    if state=='paused':return 'gray','已暂停'
    return 'green','完成当前候选人' if state=='draining' else '运行中'


def friendly_error(value):
    text=str(value or '')
    for code,message in (
        ('candidate_card_ambiguous_or_missing','卡片定位失败（目标卡不唯一），已保留实际错误并暂停该候选人。'),
        ('coworker_timeout_5s','同事沟通记录超过5秒，已静默跳过该判断。')):
        if code in text:return message
    return text


ESTIMATE_REVIEW_BASELINE = 300
INDICATOR_DIAMETER = 52
TEXT_LEFT = 82


def viewing_average(db,run_id,viewed,elapsed):
    # Store the sampled value so refreshes/reopening the overlay do not change it.
    db.execute('CREATE TABLE IF NOT EXISTS overlay_metrics(run_id TEXT PRIMARY KEY,viewed INTEGER,average_seconds REAL)')
    row=db.execute('SELECT * FROM overlay_metrics WHERE run_id=?',(run_id,)).fetchone()
    if row and row['viewed']==viewed:
        return row['average_seconds']
    average=round(elapsed/viewed,1) if viewed else None
    db.execute('INSERT OR REPLACE INTO overlay_metrics VALUES (?,?,?)',(run_id,viewed,average))
    return average


def workflow_detail(db,run_id,state,active,elapsed):
    if state not in ('running','draining'):
        return current_step(db,state,active)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='workflow_state'").fetchone():
        row=db.execute('SELECT * FROM workflow_state WHERE run_id=?',(run_id,)).fetchone()
        if row:
            payload=json.loads(row['payload'])
            mode=ledger.run_row(db,run_id)['evaluation_mode']
            labels=dict(select='正在选择候选人',open='正在打开电子简历' if mode!='card' else '正在查看列表名片',
                coworker='正在检查同事沟通记录',read='正在读取电子简历' if mode!='card' else '正在读取列表名片',
                assess='正在分析电子简历' if mode!='card' else '正在分析列表名片',send='正在打招呼',
                verify='正在核验招呼结果',followups='正在发送后续话术',favorite='正在处理收藏',
                finish='正在整理记录与报告',next='正在切换下一位候选人',complete='正在结束本轮')
            labels.update(worker_list='正在匹配列表关键词',worker_open='正在打开电子简历',worker_read='正在匹配简历全文')
            label=labels.get(row['phase'],current_step(db,state,active))
            if payload.get('handoff_kind')=='overall_review':label='正在AI整体复盘'
            elif payload.get('handoff_kind')=='summary':label='正在生成AI优缺点'
            if row['phase']=='next':
                import short_view_wait
                wait=payload.get('short_view_wait') or {}
                if wait.get('retry_at') and short_view_wait.enabled(db,run_id):
                    remaining=max(0,math.ceil((ledger.parse_time(wait['retry_at'])-ledger.now()).total_seconds()))
                    if remaining:label=f'查看等待：剩余 {remaining} 秒'
                elif wait.get('view_remaining_seconds',0)>0:
                    label=f"最低查看等待：剩余 {wait['view_remaining_seconds']} 秒"
                elif wait.get('rest_remaining_seconds',0)>0:
                    label=f"成功招呼后休息：剩余 {wait['rest_remaining_seconds']} 秒"
            name=payload.get('candidate',{}).get('candidate_name') or '姓名未知'
            seconds=max(0,elapsed-int(payload.get('phase_started_elapsed',elapsed)))
            return f'{label} - {name} - {seconds} 秒'
    label=current_step(db,state,active)
    if active:
        db.execute('CREATE TABLE IF NOT EXISTS overlay_stage(run_id TEXT PRIMARY KEY,candidate_hash TEXT,step TEXT,started_elapsed INTEGER)')
        clock=db.execute('SELECT * FROM overlay_stage WHERE run_id=?',(run_id,)).fetchone()
        if not clock or clock['candidate_hash']!=active['candidate_hash'] or clock['step']!=label:
            db.execute('INSERT OR REPLACE INTO overlay_stage VALUES (?,?,?,?)',(run_id,active['candidate_hash'],label,elapsed))
            started_elapsed=elapsed
        else:started_elapsed=clock['started_elapsed']
        name='姓名未知'
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='assessments'").fetchone():
            row=db.execute('SELECT candidate_name FROM assessments WHERE run_id=? AND candidate_hash=?',(run_id,active['candidate_hash'])).fetchone()
            if row:name=row['candidate_name'] or name
        return f'{label} - {name} - {max(0,elapsed-started_elapsed)} 秒'
    return label


def hide_console_window() -> None:
    if os.name != "nt":
        return
    hwnd = ctypes.windll.kernel32.GetConsoleWindow()
    if hwnd:
        ctypes.windll.user32.ShowWindow(hwnd, SW_HIDE)


def enable_dpi_awareness() -> None:
    if os.name != "nt":
        return
    try:
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except (AttributeError, OSError):
        pass
    ctypes.windll.user32.SetProcessDPIAware()


def layout_dpi_scale(window):
    if not hasattr(window, 'native_hwnd'):
        return 1.0
    try:
        dpi = ctypes.windll.user32.GetDpiForWindow(wintypes.HWND(window.native_hwnd))
    except (AttributeError, OSError):
        return 1.0
    return dpi / 96 if dpi else 1.0


def _top_level_handle(widget: tk.Misc) -> int:
    if hasattr(widget,'native_hwnd'):return int(widget.native_hwnd)
    hwnd = widget.winfo_id()
    parent = ctypes.windll.user32.GetParent(hwnd)
    return int(parent or hwnd)


def _get_window_style(hwnd: int) -> int:
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        getter = ctypes.windll.user32.GetWindowLongPtrW
        getter.restype = ctypes.c_ssize_t
        return int(getter(hwnd, GWL_EXSTYLE))
    return int(ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE))


def _set_window_style(hwnd: int, style: int) -> None:
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        setter = ctypes.windll.user32.SetWindowLongPtrW
        setter.restype = ctypes.c_ssize_t
        setter(hwnd, GWL_EXSTYLE, style)
    else:
        ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)


def _rounded_rectangle(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float, radius: float, **kwargs):
    points = [
        x1 + radius, y1, x2 - radius, y1, x2, y1,
        x2, y1 + radius, x2, y2 - radius, x2, y2,
        x2 - radius, y2, x1 + radius, y2, x1, y2,
        x1, y2 - radius, x1, y1 + radius, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, splinesteps=24, **kwargs)


def configure_overlay_windows(status_window: tk.Tk, button_window: tk.Toplevel) -> None:
    if os.name != "nt":
        return
    status_hwnd = _top_level_handle(status_window)
    status_style = _get_window_style(status_hwnd)
    shared = status_hwnd == _top_level_handle(button_window)
    status_style |= WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    _set_window_style(status_hwnd, (status_style & ~WS_EX_TRANSPARENT) if shared else (status_style | WS_EX_TRANSPARENT))
    if shared:
        alpha = getattr(status_window, 'progress_alpha', PANEL_ALPHA)
        if not isinstance(alpha, (int, float)):
            alpha = PANEL_ALPHA
        if not ctypes.windll.user32.SetLayeredWindowAttributes(wintypes.HWND(status_hwnd),0x030201,round(alpha*255),3):
            raise OSError('无法设置悬浮窗透明度。')
        flags = SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_FRAMECHANGED
        ctypes.windll.user32.SetWindowPos(wintypes.HWND(status_hwnd), wintypes.HWND(-1), 0, 0, 0, 0, flags)
        pin_overlay_to_primary(status_window,button_window)
        return
    button_hwnd = _top_level_handle(button_window)
    button_style = _get_window_style(button_hwnd)
    _set_window_style(button_hwnd, button_style | WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
    # Applying native layered styles before Tk maps the windows requires setting
    # their alpha/color key explicitly; otherwise Windows may leave them unpainted.
    for hwnd in (status_hwnd,button_hwnd):
        if not ctypes.windll.user32.SetLayeredWindowAttributes(wintypes.HWND(hwnd),0x030201,round(PANEL_ALPHA*255),3):
            raise OSError('无法设置悬浮窗透明度。')
    flags = SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_FRAMECHANGED
    ctypes.windll.user32.SetWindowPos(wintypes.HWND(status_hwnd), wintypes.HWND(-1), 0, 0, 0, 0, flags)
    ctypes.windll.user32.SetWindowPos(wintypes.HWND(button_hwnd), wintypes.HWND(-1), 0, 0, 0, 0, flags)
    pin_overlay_to_primary(status_window,button_window)


def pin_overlay_to_primary(status_window,button_window,native=None):
    if os.name!='nt':return
    native=native or display_switch.NativeDisplays()
    work = display_switch.primary_monitor(native.monitors())['work']
    shared = _top_level_handle(status_window) == _top_level_handle(button_window)
    widths = [status_window.winfo_width()] if shared else [status_window.winfo_width(), button_window.winfo_width()]
    left = work[0] + max(0, (work[2]-work[0]-sum(widths))//2)
    offset = getattr(status_window, 'progress_top_offset', PANEL_TOP)
    top = work[1] + (offset if isinstance(offset, int) else PANEL_TOP)
    positions = ((status_window,left),) if shared else ((status_window,left),(button_window,left+widths[0]))
    for widget, x in positions:
        hwnd=_top_level_handle(widget)
        api=native.api
        rect=wintypes.RECT()
        if not api.GetWindowRect(wintypes.HWND(hwnd),ctypes.byref(rect)):
            raise OSError('无法读取悬浮窗位置。')
        if (rect.left,rect.top)!=(x,top):
            api.SetWindowPos(wintypes.HWND(hwnd),None,x,top,0,0,SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE)


def _window_text(hwnd: int) -> str:
    length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    ctypes.windll.user32.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value


def _window_class(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    ctypes.windll.user32.GetClassNameW(hwnd, buffer, len(buffer))
    return buffer.value


def _window_process_name(hwnd: int) -> str:
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    process = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not process:
        return ""
    try:
        size = wintypes.DWORD(2048)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not ctypes.windll.kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
            return ""
        return Path(buffer.value).name
    finally:
        ctypes.windll.kernel32.CloseHandle(process)


def find_codex_window() -> int | None:
    if os.name != "nt":
        return None
    candidates: list[tuple[int, int]] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def collect(hwnd, _lparam):
        if not ctypes.windll.user32.IsWindowVisible(hwnd):
            return True
        if _window_process_name(hwnd).lower() != "boss-zhipin.exe":
            return True
        if "Chrome_WidgetWin" not in _window_class(hwnd):
            return True
        if not _window_text(hwnd).strip():
            return True
        rect = wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
        candidates.append((area, int(hwnd)))
        return True

    callback = callback_type(collect)
    ctypes.windll.user32.EnumWindows(callback, 0)
    return max(candidates)[1] if candidates else None


def ensure_codex_maximized() -> tuple[bool, bool]:
    """Legacy read-only probe; never resize or activate the user's Codex window."""
    hwnd = find_codex_window()
    if hwnd is None:
        return False, False
    return True, bool(ctypes.windll.user32.IsZoomed(hwnd))


def snapshot(db: sqlite3.Connection, run_id: str, output_root=None) -> dict:
    run = ledger.run_row(db, run_id)
    progress = db.execute("""SELECT COUNT(*) AS started, COUNT(finished_at) AS completed,
        COUNT(electronic_opened_at) AS electronic FROM candidate_progress WHERE run_id=?""", (run_id,)).fetchone()
    active = ledger.active_progress(db, run_id)
    sent = db.execute("SELECT COUNT(*) FROM candidates WHERE run_id=? AND status='sent'", (run_id,)).fetchone()[0]
    state = ledger.control_state(db, run_id)
    drain_reason=run_safety.quantity_reason(db,run_id)
    if state=="running" and drain_reason: state="draining"
    elapsed = ledger.active_elapsed_seconds(db, run_id)
    average_row = db.execute("""SELECT AVG((julianday(finished_at)-julianday(started_at))*86400.0)
        FROM candidate_progress WHERE run_id=? AND finished_at IS NOT NULL""", (run_id,)).fetchone()
    average_seconds = round(average_row[0]) if average_row[0] is not None else None
    remaining_minutes,basis=daily_metrics.estimate(run,progress["started"],sent,average_seconds,elapsed)
    daily=daily_metrics.daily_counts(db,run,output_root or workspace_paths.desktop_dir())
    badge=db.execute("SELECT value FROM settings WHERE key=?",('message_badge/'+run_id,)).fetchone()
    message_count=0
    if badge:
        try:message_count=max(0,int(json.loads(badge[0]).get('count') or 0))
        except (TypeError,ValueError):message_count=0
    viewing_average_seconds=viewing_average(db,run_id,progress['started'],elapsed)
    step=workflow_detail(db,run_id,state,active,elapsed)
    fallback=db.execute("SELECT value FROM settings WHERE key=?",('msaa_notice/'+run_id,)).fetchone()
    if fallback:
        try:
            fallback_at=json.loads(fallback[0]).get('at')
            fallback_age=(ledger.now()-ledger.parse_time(fallback_at)).total_seconds() if fallback_at else None
        except (ValueError,TypeError):
            fallback_age=None
        if fallback_age is not None and 0<=fallback_age<=10:
            step='正在使用 MSAA 替代 UIA 点击 · '+step
    workflow_payload={}
    has_workflow=db.execute("SELECT 1 FROM sqlite_master WHERE name='workflow_state'").fetchone()
    workflow=db.execute('SELECT phase,payload FROM workflow_state WHERE run_id=?',(run_id,)).fetchone() if has_workflow else None
    if workflow:workflow_payload=json.loads(workflow['payload'])
    phase_started=workflow_payload.get('phase_started_elapsed')
    stage_overdue=(state in ('running','draining') and isinstance(phase_started,(int,float))
                   and elapsed-phase_started>60 and not workflow_payload.get('handoff_kind')
                   and not workflow_payload.get('foreground_required')
                   and workflow_payload.get('scheduler_state') not in ('short_view_wait','notice_wait','rate_limited','needs_page','needs_attention','resume_scroll_ime_wait'))
    if workflow_payload.get('scheduler_state')=='resume_scroll_ime_wait':
        step='等待输入法组字结束'
    if stage_overdue:step='单一环节超过60秒，正在等待排查 · '+step
    import foreground_activity
    foreground_label=foreground_activity.current(db,run_id) if state in ('running','draining') else None
    return {"state": state, "elapsed": f"{elapsed // 3600:02d}:{elapsed % 3600 // 60:02d}:{elapsed % 60:02d}",
            "foreground_required":bool(foreground_label or workflow_payload.get('foreground_required')),
            "foreground_waiting":bool(workflow_payload.get('foreground_required')),
            "foreground_label":foreground_label,"error":friendly_error(workflow_payload.get('error')),
            "warnings":workflow_payload.get('warnings',[]),"scheduler_state":workflow_payload.get('scheduler_state'),
            "stage_overdue":stage_overdue,
            "notice_wait":workflow_payload.get('notice_wait'),
            "current_step": step, "drain_reason":drain_reason,
            "message_count": message_count,
            "current": active["ordinal"] if active else None, "started": progress["started"],
            "completed": progress["completed"], "electronic": progress["electronic"],
            "sent": sent, "target": run["target"], "average_seconds": average_seconds,
            "viewing_average_seconds": viewing_average_seconds,"interrupt_status":run['interrupt_status'],
            "remaining_minutes": remaining_minutes,"estimate_basis":basis,**daily,
            "estimate_review_baseline": run["max_views"],
            "started_at": run["started_at"], "profile_path": run["profile_path"]}


def current_step(db: sqlite3.Connection, state: str, active: sqlite3.Row | None) -> str:
    state_labels = {
        "paused": "等待继续",
        "login_required": "等待人工登录",
        "stopped": "任务已结束",
        "expired": "任务已到期",
    }
    if state in state_labels:
        return state_labels[state]
    if active is None:
        return "准备下一位候选人"
    if active["electronic_opened_at"] is None:
        if ledger.run_row(db,active["run_id"])["evaluation_mode"]!="card": return "正在打开电子简历"
    has_assessments = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='assessments'"
    ).fetchone()
    assessment = None
    if has_assessments:
        assessment = db.execute(
            "SELECT send_status,pdf_status FROM assessments WHERE run_id=? AND candidate_hash=?",
            (active["run_id"], active["candidate_hash"]),
        ).fetchone()
    candidate = db.execute(
        "SELECT status FROM candidates WHERE candidate_hash=?", (active["candidate_hash"],)
    ).fetchone()
    if candidate:
        if candidate["status"] == "pending":
            return "正在打招呼"
        if candidate["status"] == "sent" and assessment and assessment["pdf_status"] == "pending":
            return "正在归档简历"
        if candidate["status"] in ("review", "skipped", "not-sent"):
            return "正在整理评估记录"
    if assessment:
        if assessment["send_status"] == "pending":
            return "正在打招呼"
        if assessment["send_status"] == "assessed":
            return "正在准备打招呼"
        return "正在整理评估记录"
    return "正在评估列表名片" if ledger.run_row(db,active["run_id"])["evaluation_mode"]=="card" else "正在查看电子简历"


def metrics_text(data):
    remaining="估算中" if data['remaining_minutes'] is None else str(data['remaining_minutes'])+" 分钟"
    pending=" · 表格待同步" if data.get('report_pending') else ""
    average=data.get('viewing_average_seconds')
    speed='--' if average is None else f'{average:g}'
    judged=data.get('daily_judged',0)
    viewed=data.get('daily_resume_viewed',0)
    judged='--' if judged is None else judged
    viewed='--' if viewed is None else viewed
    return f"今日已判断 {judged} 人，已查看 {viewed} 人，已招呼 {data.get('daily_sent',0)} 人 · 平均速度 {speed} 秒/人 · 预计剩余 {remaining}{pending}"


def button_geometry(scale=1.0):
    height=round(PANEL_HEIGHT/scale)
    button_h=round(64/scale)
    return dict(y=(height-button_h)//2,height=button_h,gap=round(8/scale),x=round(8/scale),widths=[round(v/scale) for v in (80,80,108,88)])


def create_overlay_root():
    if os.name=='nt':return NativeRoot()
    root=tk.Tk()
    root.withdraw()
    return root


def dialog_parent(root):
    return None if hasattr(root,'native_hwnd') else root


class ProgressWindow:
    def __init__(self, root: tk.Tk, db_path: Path, run_id: str, output_root: Path, demo: bool = False):
        self.root, self.db_path, self.run_id, self.output_root = root, db_path, run_id, output_root
        root.withdraw()
        self.demo = demo
        self.combined = self.combined_mode_enabled()
        self.wake = KeepAwake()
        self.timer: str | None = None
        self.detail_metrics_key: tuple | None = None
        self.pause_enabled = False
        self.switching_display = False
        self.display_result = None
        self.display_notice = ''
        self.display_notice_until = 0
        self.display_button=dict(label='副屏',color='yellow')
        self.last_message_poll = 0.0
        self.message_poll_busy = False
        logical_screen_width = max(1, root.winfo_screenwidth())
        physical_screen_width = ctypes.windll.user32.GetSystemMetrics(0) if os.name == "nt" else logical_screen_width
        preferred_width = COMBINED_WIDTH if self.combined else STATUS_WIDTH + BUTTON_WIDTH
        available_width = logical_screen_width
        if self.combined and os.name == 'nt':
            primary = display_switch.primary_monitor(display_switch.NativeDisplays().monitors())
            available_width = max(1, primary['work'][2] - primary['work'][0] - 8)
        pixel_ratio = max(1.0, physical_screen_width / logical_screen_width)
        dpi_scale = layout_dpi_scale(root) if self.combined else 1.0
        self.ui_scale = max(pixel_ratio / dpi_scale, preferred_width / available_width)
        if self.combined:
            root.progress_top_offset = 0
            root.progress_alpha = 0.94
            self.combined_path = workflow_dir(run_id) / 'combined.json'
            self.edge_collapsed = True
            self.edge_timer = None
            self.last_command = None
            self.hovered_buttons = set()
            title = '自动打招呼与回复 · 运行进度'
        else:
            title = '自动打招呼 · 演示窗口' if demo else '自动打招呼 · 运行进度'
        root.title(title)
        root.overrideredirect(True)
        root.configure(bg=TRANSPARENT_KEY)
        root.attributes("-alpha", getattr(root, 'progress_alpha', PANEL_ALPHA))
        try:
            root.attributes("-transparentcolor", TRANSPARENT_KEY)
        except tk.TclError:
            pass

        self.button_window = root
        self.create_panel()

        root.withdraw()
        self.button_window.withdraw()
        if os.name=='nt':
            root.attributes('-disabled',True)
            self.button_window.attributes('-disabled',True)
        configure_overlay_windows(root,self.button_window)
        root.update_idletasks()
        self.button_window.update_idletasks()
        configure_overlay_windows(root, self.button_window)
        if os.name=='nt':
            for widget in (root,self.button_window):
                ctypes.windll.user32.ShowWindow(wintypes.HWND(widget.winfo_id()),4)
                ctypes.windll.user32.ShowWindow(wintypes.HWND(_top_level_handle(widget)),4)
        else:
            root.deiconify()
            self.button_window.deiconify()
        root.update_idletasks()
        self.button_window.update_idletasks()
        configure_overlay_windows(root, self.button_window)
        root.protocol("WM_DELETE_WINDOW", self.stop)
        self.button_window.protocol("WM_DELETE_WINDOW", self.stop)
        root.update()
        if os.name=='nt':
            root.attributes('-disabled',False)
            self.button_window.attributes('-disabled',False)
            configure_overlay_windows(root,self.button_window)
        self.refresh()

    def combined_mode_enabled(self):
        if self.demo:
            return False
        from combined_run import is_enabled
        with contextlib.closing(ledger.connect(self.db_path)) as db:
            return is_enabled(db, self.run_id)

    def create_panel(self):
        root = self.root
        scale = self.ui_scale
        combined = self.combined
        total_width = round(COMBINED_WIDTH / scale) if combined else round(STATUS_WIDTH / scale) + round(BUTTON_WIDTH / scale)
        panel_height = round((COMBINED_HEIGHT if combined else PANEL_HEIGHT) / scale)
        self.panel_size = (total_width, panel_height)
        self.resize_panel(*self.panel_size)

        self.status_canvas = (root.make_canvas if hasattr(root, 'native_hwnd') else lambda **options: tk.Canvas(root, **options))(
            width=total_width, height=panel_height, bg=TRANSPARENT_KEY, highlightthickness=0, bd=0,
        )
        canvas = self.status_canvas
        canvas.place(x=0, y=0, relwidth=1, relheight=1)
        background = _rounded_rectangle(canvas, 0, 0, total_width, panel_height, round(18 / scale),
                                        fill=PANEL_BG, outline=PANEL_BORDER, width=1)
        dot = (16, 12, 46, 42) if combined else (
            14, (PANEL_HEIGHT - INDICATOR_DIAMETER) / 2, 14 + INDICATOR_DIAMETER, (PANEL_HEIGHT + INDICATOR_DIAMETER) / 2)
        self.state_dot = canvas.create_oval(*(round(value / scale) for value in dot), fill=SIGNAL_COLORS['green'], outline='')
        self.state_count = canvas.create_text(
            round((dot[0] + dot[2]) / 2 / scale), round((dot[1] + dot[3]) / 2 / scale),
            text='', fill=PANEL_BG if combined else '#FFFFFF',
            font=('Microsoft YaHei UI', -max(9, round((12 if combined else 18) / scale)), 'bold'),
        )
        text_left = round((56 if combined else TEXT_LEFT) / scale)
        self.state_item = canvas.create_text(
            text_left, round((26 if combined else 24) / scale),
            text='正在读取账本…', anchor='w', fill=PANEL_FG,
            font=('Microsoft YaHei UI', -max(9, round((17 if combined else 13) / scale)), 'bold'),
        )
        self.detail_item = canvas.create_text(
            text_left, round((75 if combined else 51) / scale), text='', anchor='w', fill=PANEL_MUTED,
            font=('Microsoft YaHei UI', -max(8, round((12 if combined else 11) / scale))),
        )

        self.button_canvas = canvas
        self.button_rects = []
        self.button_texts = []
        labels = ['暂停', '终止', '招呼报告', '副屏', '回复当前窗口', '回复设置', '回复报告'] if combined else ['暂停', '结束', '查看报告', '主屏']
        actions = [self.pause_or_resume, self.stop, self.open_report, self.toggle_display]
        if combined:
            self.reply_item = canvas.create_text(
                text_left, round(53 / scale), text='', anchor='w', fill='#9DE8DB',
                font=('Microsoft YaHei UI', -max(9, round(13 / scale))),
            )
            actions.extend((lambda: self.send_combined_command('reply_current'),
                            lambda: self.send_combined_command('settings'),
                            lambda: self.send_combined_command('reply_report')))
            inset = round(16 / scale)
            gap = max(3, round(8 / scale))
            button_y = round(96 / scale)
            button_height = round(37 / scale)
            available = total_width - inset * 2 - gap * (len(labels) - 1)
            positions = [inset + round(available * index / len(labels)) + gap * index for index in range(len(labels))]
            widths = [round(available * (index + 1) / len(labels)) - round(available * index / len(labels)) for index in range(len(labels))]
        else:
            geometry = button_geometry(scale)
            button_y, button_height, widths = geometry['y'], geometry['height'], geometry['widths']
            first = round(STATUS_WIDTH / scale) + geometry['x']
            positions = [first + sum(widths[:index]) + geometry['gap'] * index for index in range(len(labels))]
        self.button_enabled = [False] + [True] * (len(labels) - 1)
        for index, (label, left, width, action) in enumerate(zip(labels, positions, widths, actions)):
            self.add_button(index, label, left, button_y, width, button_height, action)

        if combined:
            self.expanded_items = (background, self.state_dot, self.state_count, self.state_item,
                                   self.detail_item, self.reply_item, *self.button_rects, *self.button_texts)
            self.edge_width = max(1, round(EDGE_WIDTH / scale))
            self.edge_height = max(6, round(EDGE_HEIGHT / scale))
            self.edge_signal_width = max(10, round(EDGE_SIGNAL_WIDTH / scale))
            start = self.edge_signal_width + 2
            self.edge_track = canvas.create_rectangle(0, 0, self.edge_width, self.edge_height, fill=EDGE_TRACK, outline='')
            self.edge_signal = canvas.create_rectangle(0, 0, self.edge_signal_width, self.edge_height,
                                                       fill=SIGNAL_COLORS['yellow'], outline='')
            self.edge_progress = canvas.create_rectangle(start, 0, start, self.edge_height, fill=EDGE_PROGRESS, outline='')
            self.edge_items = (self.edge_track, self.edge_signal, self.edge_progress)
            self.edge_progress_width = 0
            canvas.bind('<Enter>', self.expand_edge)
            canvas.bind('<Button-1>', self.expand_edge)
            canvas.bind('<Leave>', self.defer_collapse)
            self.show_edge(True)

    def add_button(self, index, label, left, top, width, height, action):
        scale = self.ui_scale
        right = left + width
        tag = f'button-{index}'
        radius = round((10 if self.combined else 12) / scale)
        rect = _rounded_rectangle(self.button_canvas, left, top, right, top + height, radius,
                                  fill=BUTTON_BG, outline=BUTTON_BORDER, width=1, tags=(tag,))
        text = self.button_canvas.create_text(
            (left + right) / 2, top + height / 2, text=label, fill='#F4F7FA',
            font=('Microsoft YaHei UI', -max(8, round((13 if self.combined else 11) / scale))), tags=(tag,),
        )
        self.button_rects.append(rect)
        self.button_texts.append(text)
        self.button_canvas.tag_bind(tag, '<Enter>', lambda _e: self._hover_button(index, True))
        self.button_canvas.tag_bind(tag, '<Leave>', lambda _e: self._hover_button(index, False))
        self.button_canvas.tag_bind(tag, '<Button-1>', lambda _e: action() if self.button_enabled[index] else None)

    def resize_panel(self, width, height):
        left = max(0, (self.root.winfo_screenwidth() - width) // 2)
        top = 0 if self.combined else round(PANEL_TOP / self.ui_scale)
        self.root.geometry(f'{width}x{height}+{left}+{top}')
        if self.combined:
            pin_overlay_to_primary(self.root, self.root)

    def show_edge(self, collapsed):
        self.edge_collapsed = collapsed
        canvas = self.status_canvas
        for item in self.expanded_items:
            canvas.itemconfigure(item, state='hidden' if collapsed else 'normal')
        for item in self.edge_items:
            visible = collapsed and (item != self.edge_progress or self.edge_progress_width > 0)
            canvas.itemconfigure(item, state='normal' if visible else 'hidden')
        self.resize_panel(*(self.edge_width, self.edge_height) if collapsed else self.panel_size)

    def expand_edge(self, _event=None):
        if self.edge_timer is not None:
            self.root.after_cancel(self.edge_timer)
            self.edge_timer = None
        if self.edge_collapsed:
            self.show_edge(False)

    def defer_collapse(self, _event=None):
        if not self.edge_collapsed and self.edge_timer is None:
            self.edge_timer = self.root.after(EDGE_COLLAPSE_DELAY_MS, self.collapse_edge)

    def collapse_edge(self):
        self.edge_timer = None
        if not self.edge_collapsed:
            self.show_edge(True)

    def update_edge(self, signal, progress):
        self.status_canvas.itemconfigure(self.edge_signal, fill=SIGNAL_COLORS[signal])
        start = self.edge_signal_width + 2
        self.edge_progress_width = round((self.edge_width - start) * (progress or 0))
        self.status_canvas.coords(self.edge_progress, start, 0, start + self.edge_progress_width, self.edge_height)
        self.status_canvas.itemconfigure(
            self.edge_progress, state='normal' if self.edge_collapsed and self.edge_progress_width else 'hidden',
        )

    def _hover_button(self, index: int, hovering: bool) -> None:
        enabled = self.button_enabled[index]
        self.button_canvas.configure(cursor="hand2" if enabled else "")
        fill = BUTTON_ACTIVE_BG if enabled and hovering else (BUTTON_BG if enabled else BUTTON_DISABLED_BG)
        if self.combined:
            if hovering:
                self.hovered_buttons.add(index)
            else:
                self.hovered_buttons.discard(index)
        if index==3 and enabled:
            fill=DISPLAY_BUTTON_COLORS[self.display_button['color']][bool(hovering)]
        self.button_canvas.itemconfigure(self.button_rects[index], fill=fill)

    def toggle_display(self) -> None:
        if getattr(self,'terminating',False) or self.switching_display:
            return
        if self.demo:
            self.display_notice='演示模式不移动真实 Codex 窗口。'
            self.display_notice_until=time.monotonic()+8
            self.refresh()
            return
        if self.combined:
            self.send_combined_command('toggle_display')
            return
        self.switching_display=True
        self.display_result=None
        self.button_enabled[3]=False
        self.button_canvas.itemconfigure(self.button_texts[3],text='切换中…')
        self.button_canvas.itemconfigure(self.button_rects[3],fill=BUTTON_DISABLED_BG)
        def worker():
            try:
                with contextlib.closing(ledger.connect(self.db_path)) as db:
                    result=display_switch.toggle(db,self.run_id)
                self.display_result=f"Codex 已切换到{result['display']}。"
            except Exception as exc:
                self.display_result='屏幕切换未完成：'+str(exc)
        threading.Thread(target=worker,daemon=True).start()
        self.root.after(100,self.finish_display_switch)

    def finish_display_switch(self) -> None:
        if getattr(self,'terminating',False):return
        if self.display_result is None:
            self.root.after(100,self.finish_display_switch)
            return
        self.switching_display=False
        self.display_notice=self.display_result
        self.display_notice_until=time.monotonic()+10
        self.refresh()

    def read(self) -> dict:
        db = ledger.connect(self.db_path)
        try:
            return snapshot(db, self.run_id, self.output_root)
        finally:
            db.close()

    def change(self, action: str) -> None:
        db = ledger.connect(self.db_path)
        try:
            from argparse import Namespace
            with contextlib.redirect_stdout(io.StringIO()):
                ledger.control(db, Namespace(run=self.run_id, action=action))
        finally:
            db.close()
        self.refresh()

    def send_combined_command(self, action):
        now = time.monotonic()
        if self.last_command and self.last_command[0] == action and now - self.last_command[1] < 1:
            return
        try:
            from combined_run import submit_command
            with contextlib.closing(ledger.connect(self.db_path)) as db:
                result = submit_command(self.run_id, action, db=db)
            self.last_command = (action, now)
            if result.get('state') == 'stopped' and action != 'stop':
                self.display_notice = '任务正在终止'
            else:
                self.display_notice = COMBINED_COMMAND_LABELS[action]
            self.display_notice_until = now + 3
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.display_notice = f'操作未能排队 · {exc}'
            self.display_notice_until = now + 5
        self.refresh()

    def refresh_combined(self):
        reply = read_combined_snapshot(self.combined_path)
        if reply['mode'] == 'stopped':
            self.wake.close()
            self.root.destroy()
            return
        canvas = self.status_canvas
        label, signal, eta, progress = combined_status(reply)
        detail = str(reply.get('detail') or '').replace('\n', ' ')
        state = None
        try:
            data = self.read()
            state = data['state']
            self.wake.set_running(state in ('running', 'draining') and reply['mode'] not in ('paused', 'blocked'))
            if reply['mode'] == 'greeting':
                greet_color, _ = indicator(data)
                if greet_color == 'red' or greet_color == 'yellow' and signal == 'green':
                    signal = greet_color
                    detail = data.get('foreground_label') or data.get('error') or detail
                detail = detail or data.get('current_step', '')
            judged = data.get('daily_judged')
            viewed = data.get('daily_resume_viewed')
            greeting = (f"本次招呼 {data['sent']} / {data['target']} · 今日判断 "
                        f"{judged if judged is not None else '—'} 人 · 今日查看 "
                        f"{viewed if viewed is not None else '—'} 人")
            with contextlib.closing(ledger.connect(self.db_path)) as db:
                try:
                    self.display_button = display_switch.button_state(db, self.run_id)
                except (OSError, ValueError):
                    pass  # A click queues a move for the bound display owner.
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.wake.close()
            label, signal, greeting = '读取账本失败', 'red', str(exc)
        if time.monotonic() < self.display_notice_until:
            greeting = self.display_notice
        pending = nonnegative_number(reply.get('pending'))
        canvas.itemconfigure(self.state_item, text=' · '.join(part for part in (label, detail) if part))
        canvas.itemconfigure(self.detail_item, text=greeting)
        reply_metrics = combined_metrics(reply, eta)
        canvas.itemconfigure(self.reply_item, text=reply_metrics)
        canvas.itemconfigure(self.state_dot, fill=SIGNAL_COLORS[signal])
        canvas.itemconfigure(self.state_count, text='' if not pending else '99+' if pending > 99 else str(int(pending)))
        self.update_edge(signal, progress)
        self.root.title(f'自动打招呼与回复 · {label} · {reply_metrics}')
        self.pause_enabled = state in ('running', 'draining', 'paused')
        display_state = self.display_button
        labels = ['继续' if state == 'paused' or reply['mode'] == 'paused' else '暂停',
                  '终止', '招呼报告', display_state['label'], '回复当前窗口', '回复设置', '回复报告']
        self.button_enabled = [self.pause_enabled, True, True, True,
                               reply['mode'] in ('greeting', 'reply', 'quiet', 'listening'), True, True]
        if reply['mode'] == 'stopping' or state == 'stopped':
            labels[1] = '收尾中…'
            self.button_enabled = [False] * len(labels)
        for index, text in enumerate(labels):
            enabled = self.button_enabled[index]
            hovering = index in self.hovered_buttons
            fill = BUTTON_DISABLED_BG
            text_color = PANEL_MUTED
            if index == 3 and enabled:
                fill = DISPLAY_BUTTON_COLORS[display_state['color']][hovering]
                text_color = PANEL_BG
            elif enabled:
                fill = BUTTON_ACTIVE_BG if hovering else BUTTON_BG
                text_color = '#F4F7FA'
            self.button_canvas.itemconfigure(self.button_rects[index], fill=fill)
            self.button_canvas.itemconfigure(self.button_texts[index], text=text, fill=text_color)
        pin_overlay_to_primary(self.root, self.button_window)
        self.timer = self.root.after(1000, self.refresh)

    def refresh(self) -> None:
        if getattr(self,'terminating',False):return
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None
        if self.combined:
            self.refresh_combined()
            return
        if not self.demo and not self.message_poll_busy and time.monotonic()-self.last_message_poll >= 15:
            self.last_message_poll = time.monotonic()
            self.message_poll_busy = True
            def poll_messages():
                try:
                    import message_badge
                    with contextlib.closing(ledger.connect(self.db_path)) as badge_db:
                        message_badge.poll(badge_db,self.run_id)
                except (OSError,RuntimeError,ValueError,sqlite3.Error):
                    pass  # An unreadable badge never becomes a new-message event.
                finally:
                    self.message_poll_busy = False
            threading.Thread(target=poll_messages,daemon=True).start()
        try:
            data = self.read()
            state = data["state"]
            with contextlib.closing(ledger.connect(self.db_path)) as monitor_db:
                monitor = monitor_db.execute('SELECT value FROM settings WHERE key=?', ('chat_watchdog/'+self.run_id,)).fetchone()
                if not self.demo and not self.switching_display:
                    try:self.display_button=display_switch.button_state(monitor_db,self.run_id)
                    except (OSError,ValueError):pass  # Clicking still performs the full live binding check.
            monitor = json.loads(monitor[0]) if monitor else {}
            import chat_watchdog
            monitor = chat_watchdog.display_state(monitor)
            if not self.demo: self.wake.set_running(state in ("running","draining"))
            if state in ("expired","stopped") or (state=="draining" and data["current"] is None):
                self.begin_termination("run_expired" if state=="expired" else data.get("drain_reason") or "manual_stop")
                return
            signal,label=indicator(data)
            self.status_canvas.itemconfigure(self.state_dot, fill=SIGNAL_COLORS[signal])
            count=int(data.get('message_count') or 0)
            self.status_canvas.itemconfigure(self.state_count,
                text=(str(count) if 0<count<=99 else '99+' if count>99 else ''))
            interrupt=data.get('interrupt_status') or ''
            step=data['current_step']
            if data.get('notice_wait'):
                step=f"等待调整岗位/筛选 {data['notice_wait'].get('remaining_seconds',30)} 秒 · 回复“继续”可跳过"
            if signal=='yellow':step=data.get('foreground_label') or data.get('error') or step
            elif signal=='red' and data.get('error'):step=data['error']
            if state=='paused' and getattr(self,'pausing',False):step='正在中断 Codex…'
            elif state=='paused' and interrupt.startswith(('failed','not_bound')):
                step='招聘已暂停，Codex中断失败，请手动停止'
            elif state=='paused' and interrupt=='unconfirmed':
                step='招聘已暂停，尚未确认聊天停止，请检查Codex状态'
            self.status_canvas.itemconfigure(
                self.state_item, text=f"{label} · {data['elapsed']} · {step}"+(' · GPT'+{'active':'运行中','idle':'空闲','unknown':'状态未知'}.get(monitor.get('measured'),'状态未知') if monitor else '')
            )
            metrics_key = (data.get("daily_judged"),data.get("daily_resume_viewed"),data.get("daily_sent"),data["remaining_minutes"],data.get("report_pending"),data.get('viewing_average_seconds'),monitor.get('alert'))
            if metrics_key != self.detail_metrics_key:
                self.status_canvas.itemconfigure(self.detail_item, text=metrics_text(data))
                self.detail_metrics_key = metrics_key
            if monitor.get('alert'):
                self.status_canvas.itemconfigure(self.detail_item, text=monitor['alert'])
            self.pause_enabled = state == 'running' and not getattr(self,'pausing',False)
            self.button_enabled = [self.pause_enabled, True, True, not self.switching_display]
            self.button_canvas.itemconfigure(
                self.button_texts[0], text="请在 Codex中\n回复“继续”" if state == "paused" else "暂停",
                fill="#F4F7FA" if state == 'paused' or self.pause_enabled else "#7C8A97",
            )
            self.button_canvas.itemconfigure(
                self.button_rects[0],
                fill=BUTTON_BG if self.pause_enabled else BUTTON_DISABLED_BG,
            )
            self.button_canvas.itemconfigure(self.button_rects[1], fill=BUTTON_BG)
            self.button_canvas.itemconfigure(self.button_texts[1], fill="#F4F7FA")
            self.button_canvas.itemconfigure(self.button_rects[2], fill=BUTTON_BG)
            self.button_canvas.itemconfigure(self.button_texts[2], fill="#F4F7FA")
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.wake.close()
            import error_alert
            if getattr(self,'last_refresh_error',None)!=str(exc):error_alert.play()
            self.last_refresh_error=str(exc)
            self.status_canvas.itemconfigure(self.state_dot, fill="#EF6262")
            self.status_canvas.itemconfigure(self.state_item, text="读取状态失败")
            self.status_canvas.itemconfigure(self.detail_item, text=str(exc)[:100])
            self.pause_enabled = False
            self.detail_metrics_key = None
            self.button_enabled = [False, True, True, not self.switching_display]
            self.button_canvas.itemconfigure(self.button_rects[0], fill=BUTTON_DISABLED_BG)
            self.button_canvas.itemconfigure(self.button_texts[0], fill="#7C8A97")
            self.button_canvas.itemconfigure(self.button_rects[1], fill=BUTTON_BG)
            self.button_canvas.itemconfigure(self.button_texts[1], fill="#F4F7FA")
            self.button_canvas.itemconfigure(self.button_rects[2], fill=BUTTON_BG)
            self.button_canvas.itemconfigure(self.button_texts[2], fill="#F4F7FA")
        if time.monotonic()<self.display_notice_until:
            self.status_canvas.itemconfigure(self.detail_item,text=self.display_notice)
            self.detail_metrics_key=None
        self.button_canvas.itemconfigure(self.button_texts[3],text='切换中…' if self.switching_display else self.display_button['label'],fill=PANEL_MUTED if self.switching_display else PANEL_BG)
        self.button_canvas.itemconfigure(self.button_rects[3],fill=BUTTON_DISABLED_BG if self.switching_display else DISPLAY_BUTTON_COLORS[self.display_button['color']][0])
        configure_overlay_windows(self.root, self.button_window)
        self.timer = self.root.after(1000, self.refresh)

    def pause_or_resume(self) -> None:
        if self.combined:
            try:
                paused = self.read()['state'] == 'paused' or read_combined_snapshot(self.combined_path)['mode'] == 'paused'
            except (OSError, ValueError, sqlite3.Error):
                self.refresh()
                return
            self.send_combined_command('resume' if paused else 'pause')
            return
        if getattr(self,'terminating',False) or getattr(self,'pausing',False) or self.read()['state']!='running':return
        try:
            self.pausing=True
            self.change('pause')
            def worker():
                try:
                    with contextlib.closing(ledger.connect(self.db_path)) as db:
                        if not self.demo:stop_controller.interrupt_run(db,self.run_id)
                finally:self.pausing=False
            threading.Thread(target=worker,daemon=False).start()
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.pausing=False
            import error_alert
            error_alert.play()
            messagebox.showerror("状态更新失败", str(exc))

    def begin_termination(self, reason):
        if getattr(self, "terminating", False): return
        self.terminating = True
        self.wake.close()
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None
        self.pause_enabled=False
        self.button_enabled=[False,False,False,False]
        self.status_canvas.itemconfigure(self.state_dot,fill=SIGNAL_COLORS['gray'])
        self.status_canvas.itemconfigure(self.state_item,text='正在关闭……')
        self.status_canvas.itemconfigure(self.detail_item,text='正在停止任务并整理记录，请稍候。')
        for rect in self.button_rects:
            self.button_canvas.itemconfigure(rect,fill=BUTTON_DISABLED_BG)
        for text in self.button_texts:
            self.button_canvas.itemconfigure(text,fill='#7C8A97')
        if len(self.button_texts) > 1:
            self.button_canvas.itemconfigure(self.button_texts[1],text='关闭中…')
        self.termination_result = None
        def worker():
            try:
                with contextlib.closing(ledger.connect(self.db_path)) as db:
                    run_safety.request_stop(db,self.run_id,reason)
                    report=stop_controller.finalize(db,self.run_id,self.output_root,
                        interrupt=not self.demo,opener=lambda _:None)
                    if report is None:raise ValueError('记录仍在由另一收尾任务整理，请稍后再次点击结束。')
                self.termination_result=(report,None)
            except Exception as exc: self.termination_result=(None,str(exc))
        threading.Thread(target=worker,daemon=True).start()
        self.root.after(100,self.finish_termination)

    def finish_termination(self):
        if self.termination_result is None:
            self.root.after(100,self.finish_termination)
            return
        report,error=self.termination_result
        if error:
            import error_alert
            error_alert.play()
            # A report failure must not trap an already stopped run's window.
            with contextlib.closing(ledger.connect(self.db_path)) as db:
                stopped=bool(ledger.run_row(db,self.run_id)['stop_reason'])
                if stopped:
                    db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',
                        ('close_report_pending/'+self.run_id,error))
            if stopped:
                self.root.destroy()
                messagebox.showwarning('任务已停止，记录待补',
                    '任务已停止，窗口将关闭。记录整理尚未完成，下次启动时会重新尝试。\n'+error)
                return
            self.terminating=False
            self.status_canvas.itemconfigure(self.state_dot,fill=SIGNAL_COLORS['red'])
            self.status_canvas.itemconfigure(self.state_item,text='关闭失败，请重试结束')
            self.status_canvas.itemconfigure(self.detail_item,text=error[:100])
            self.button_enabled=[False,True,True,True]
            for rect in self.button_rects[1:4]:
                self.button_canvas.itemconfigure(rect,fill=BUTTON_BG)
            for text in self.button_texts[1:4]:
                self.button_canvas.itemconfigure(text,fill='#F4F7FA')
            if len(self.button_texts) > 1:
                self.button_canvas.itemconfigure(self.button_texts[1],text='结束')
            messagebox.showerror("结束失败",error,parent=dialog_parent(self.root))
            return
        if not self.demo:
            with contextlib.closing(ledger.connect(self.db_path)) as db:
                status=ledger.run_row(db,self.run_id)['interrupt_status'] or ''
            if status.startswith(('failed','not_bound')):
                import error_alert
                error_alert.play()
                messagebox.showwarning('招聘已结束','招聘已停止并完成收尾，但中断当前聊天时出现问题，请检查 Codex 状态；详细原因已记录在运行结果。',parent=dialog_parent(self.root))
            # An unavailable chat/composer state is recorded as unconfirmed;
            # it must not turn successful recruiting cleanup into an error popup.
        # The no-activate overlay must disappear before a modal report prompt.
        # Otherwise an unseen prompt can leave a misleading "已关闭" bar on screen.
        try:
            import virtual_display
            virtual_display.release_all()
        except Exception:
            pass
        self.root.destroy()
        if messagebox.askyesno('招聘已结束','是否打开 Excel 招呼记录？'):
            if report:
                try:os.startfile(report)
                except OSError as exc:
                    import error_alert
                    error_alert.play()
                    messagebox.showerror('打开 Excel 失败',str(exc))
            else:
                messagebox.showinfo('Excel 待同步','任务已结束，但 Excel 报表尚未同步完成，暂时无法打开。')

    def stop(self) -> None:
        if self.combined:
            self.send_combined_command('stop')
            return
        try:
            import virtual_display
            virtual_display.release_all()
        except Exception:
            pass
        if getattr(self,'terminating',False):
            with contextlib.closing(ledger.connect(self.db_path)) as db:
                if ledger.run_row(db,self.run_id)['stop_reason']:
                    db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',
                        ('close_report_pending/'+self.run_id,'window_closed_while_finalizing'))
                    self.wake.close()
                    self.root.destroy()
            return
        self.begin_termination("manual_stop")

    def open_report(self) -> None:
        if getattr(self,'terminating',False):return
        try:
            with contextlib.closing(ledger.connect(self.db_path)) as db:
                path=report_snapshot(db,self.run_id,self.output_root)
            if not path.is_file():
                messagebox.showinfo("简报尚未生成", "处理完第一位候选人后，简报才会生成。", parent=dialog_parent(self.root))
                return
            os.startfile(path)
        except (OSError, ValueError, sqlite3.Error) as exc:
            import error_alert
            error_alert.play()
            messagebox.showerror("打开报告失败", str(exc), parent=dialog_parent(self.root))


def main() -> None:
    hide_console_window()
    enable_dpi_awareness()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ledger.DEFAULT_DB)
    parser.add_argument("--run", required=True)
    parser.add_argument("--output-root", type=Path, default=workspace_paths.desktop_dir())
    parser.add_argument("--demo", action="store_true", help="Label a temporary test run as demo data")
    args = parser.parse_args()
    with contextlib.closing(ledger.connect(args.db)) as db:
        ledger.run_row(db, args.run)
    root = create_overlay_root()
    window=ProgressWindow(root,args.db,args.run,args.output_root,demo=args.demo)
    try: root.mainloop()
    finally: window.wake.close()


if __name__ == "__main__":
    main()
