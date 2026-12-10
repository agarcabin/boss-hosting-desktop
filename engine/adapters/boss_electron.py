"""BOSS Zhipin official Electron client adapter (boss-zhipin.exe).

Strictly implements the contracts locked in ``docs/GATE0-ELECTRON-SELECTORS.md``:
- Monitors ``boss-zhipin.exe`` and ``boss-zhipin-daemon.exe`` across four states:
  ``not_running``, ``tray_hidden``, ``login_page``, ``workbench_ready``.
- Single-instance tray wake via ``boss-zhipin.exe`` with 200ms polling up to 5000ms.
- Main window filtering: ``ClassName in ("Chrome_WidgetWin_0", "Chrome_WidgetWin_1")``,
  ``IsWindowVisible == True``, ``width >= 400 and height >= 300``, supporting seamless
  login-window -> pre-allocated workbench-window HWND rebinding.
- UIA3 document discovery traverses BOTH the top-level HWND and all
  ``Chrome_RenderWidgetHostHWND`` child windows, deduplicating by ``RuntimeId`` with
  200ms/2000ms AXTree retry backoff.
- Action dispatch strictly prefers UIA3 ``LegacyIAccessiblePattern (10018)`` with
  ``InvokePattern (10000)`` fallback (zero UIA2 / zero oleacc).
- Screenshot capture defaults to ``PrintWindow(hwnd, dc, PW_RENDERFULLCONTENT=2)``
  with mandatory in-memory blank/flat-frame health assertions (fail-closed to ``review``).
- Post-login business selectors live in the pluggable ``ELECTRON_SELECTORS`` table for
  Gate 0.5 drop-in replacement, plus read-only pre-flight ``self_check()``.
"""
from __future__ import annotations

import copy
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

# ------------------------------------------------------------------ Locked Gate 0 constants

BOSS_MAIN_EXE = "boss-zhipin.exe"
BOSS_DAEMON_EXE = "boss-zhipin-daemon.exe"
BOSS_PROCESS_NAMES = frozenset({BOSS_MAIN_EXE, BOSS_DAEMON_EXE})
DEFAULT_BOSS_EXE_CANDIDATES = (
    Path(r"C:\APP\BOSS直聘\boss-zhipin\boss-zhipin.exe"),
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "boss-zhipin" / "boss-zhipin.exe",
)

ALLOWED_WINDOW_CLASSES = frozenset({"Chrome_WidgetWin_0", "Chrome_WidgetWin_1"})
RENDER_HOST_CLASS = "Chrome_RenderWidgetHostHWND"
MIN_MAIN_WINDOW_WIDTH = 400
MIN_MAIN_WINDOW_HEIGHT = 300

WAKE_POLL_INTERVAL_SECONDS = 0.2
WAKE_TIMEOUT_SECONDS = 5.0
AXTREE_POLL_INTERVAL_SECONDS = 0.2
AXTREE_TIMEOUT_SECONDS = 2.0

PAT_INVOKE = 10000
PAT_VALUE = 10002
PAT_SCROLL = 10004
PAT_TEXT = 10014
PAT_LEGACY = 10018

CT_DOCUMENT = 50030
SCOPE_DESCENDANTS = 4

PW_RENDERFULLCONTENT = 2
DWMWA_EXTENDED_FRAME_BOUNDS = 9
MONITOR_DEFAULTTONEAREST = 2
MDT_EFFECTIVE_DPI = 0
BI_RGB = 0
DIB_RGB_COLORS = 0

# Frame health thresholds locked by Gate 0
MIN_NONZERO_PIXEL_RATIO = 0.01
MIN_LUMA_VARIANCE = 2.0
MIN_UNIQUE_LUMA_BUCKETS = 3  # fail-closed when <= 2

# Document URL classification patterns
LOGIN_ROUTE_RE = re.compile(r"#/login(?:[/?]|$)", re.I)
WORKBENCH_SHELL_RE = re.compile(r"#/main/webview(?:[/?]|$)", re.I)
BOSS_BUSINESS_URL_RE = re.compile(r"^https://www\.zhipin\.com(?:/|$)", re.I)
BOSS_RECOMMEND_URL_RE = re.compile(
    r"^https://www\.zhipin\.com/web/(?:chat/recommend|frame/(?:recommend|c-resume)/)", re.I
)
BOSS_CHAT_URL_RE = re.compile(r"^https://www\.zhipin\.com/web/chat/index(?:[/?#]|$)", re.I)

# Pluggable post-login business selector registry (ready for Gate 0.5 replacement)
ELECTRON_SELECTORS: dict[str, Any] = {
    "schema_version": "gate0.5-placeholder/v1",
    "provider_mode": "msaa_proxy_or_native_uia",
    "verified_post_login": False,
    "documents": {
        "login_route": r"#/login(?:[/?]|$)",
        "workbench_shell_route": r"#/main/webview(?:[/?]|$)",
        "recommendation_url": r"^https://www\.zhipin\.com/web/(?:chat/recommend|frame/recommend/)",
        "resume_url": r"^https://www\.zhipin\.com/web/frame/c-resume/",
        "chat_url": r"^https://www\.zhipin\.com/web/chat/index",
    },
    "controls": {
        "recommendation_card": {
            "class_names": ["card-item", "candidate-card-wrap"],
            "control_types": ["ListItem", "Group"],
            "semantic_hints": [],
        },
        "card_has_viewed": {
            "class_names": ["has-viewed"],
            "semantic_hints": ["已查看"],
        },
        "resume_dialog": {
            "class_names": ["lib-standard-resume", "boss-layer__lock-scroll"],
            "control_types": ["Document", "Group"],
        },
        "greeting_button": {
            "class_names": ["resumeGreet"],
            "control_types": ["Button"],
            "names": ["打招呼", "继续沟通", "继续打招呼"],
        },
        "next_candidate_button": {
            "class_names": ["turn-btn next", "turn-btn"],
            "control_types": ["Button"],
            "names": ["下一位"],
        },
        "close_resume_button": {
            "class_names": ["close-btn", "boss-popup__close"],
            "control_types": ["Button"],
            "names": ["关闭"],
        },
        "coworker_tab": {
            "control_types": ["TabItem", "Text", "Button"],
            "names": ["同事沟通进度"],
        },
        "chat_list_container": {
            "class_names": ["user-list b-scroll-stable", "user-list"],
            "control_types": ["List", "Group"],
        },
        "chat_conversation_item": {
            "class_names": ["geek-item-wrap"],
            "control_types": ["ListItem", "Group"],
        },
        "chat_message_item": {
            "class_names": ["message-item", "message-card-wrap"],
            "control_types": ["ListItem", "Group"],
        },
        "chat_editor": {
            "class_names": ["boss-chat-editor-input"],
            "control_types": ["Edit"],
        },
        "chat_send_button": {
            "class_names": ["submit"],
            "control_types": ["Button"],
            "names": ["发送", "submit"],
        },
        "login_notice_confirm": {
            "control_types": ["Button"],
            "names": ["确定", "确认", "OK"],
        },
    },
}


class BossElectronError(RuntimeError):
    """Base error for BOSS Electron adapter failures."""


class BlackOrFlatFrameError(BossElectronError):
    """Raised when captured screenshot fails Gate 0 non-black / non-flat assertions."""

    def __init__(self, reason: str, stats: dict[str, Any]):
        super().__init__(reason)
        self.reason = reason
        self.stats = stats
        self.fallback_decision = "review"


@dataclass
class ProcessInfo:
    pid: int
    exe: str
    path: str = ""
    ppid: int = 0


@dataclass
class WindowInfo:
    hwnd: int
    pid: int
    class_name: str
    title: str
    is_visible: bool
    width: int
    height: int
    is_iconic: bool = False
    is_zoomed: bool = False
    is_foreground: bool = False
    exe: str = BOSS_MAIN_EXE
    dpi: int = 96
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    dwm_rect: tuple[int, int, int, int] | None = None
    monitor_work: tuple[int, int, int, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "hwnd_hex": hex(self.hwnd),
            "pid": self.pid,
            "exe": self.exe,
            "class_name": self.class_name,
            "title": "BOSS直聘" if "BOSS直聘" in (self.title or "") else "<redacted>",
            "is_visible": self.is_visible,
            "is_iconic": self.is_iconic,
            "is_zoomed": self.is_zoomed,
            "is_foreground": self.is_foreground,
            "width": self.width,
            "height": self.height,
            "dpi": self.dpi,
            "scale_percent": round(self.dpi * 100 / 96.0, 1) if self.dpi else 100.0,
            "rect": list(self.rect),
            "dwm_rect": list(self.dwm_rect) if self.dwm_rect else None,
            "monitor_work": list(self.monitor_work) if self.monitor_work else None,
        }


@dataclass
class DocumentInfo:
    runtime_id: tuple[int, ...]
    url: str
    source_hwnd: int
    class_name: str = ""
    is_offscreen: bool = False
    provider_description: str = ""
    child_class_populated_ratio: float | None = None
    element: Any = None

    def sanitized_url(self) -> str:
        raw = self.url or ""
        if not raw:
            return ""
        try:
            parts = urlsplit(raw)
        except Exception:
            return "<unparseable-url>"
        scheme = (parts.scheme or "").lower()
        if scheme == "file":
            segs = [s for s in (parts.path or "").replace("\\", "/").split("/") if s]
            tail = "/".join(segs[-3:])
            frag = "#" + parts.fragment.split("?", 1)[0] if parts.fragment else ""
            return f"file:///<path>/{tail}{frag}"
        frag = "#" + parts.fragment.split("?", 1)[0] if parts.fragment else ""
        return f"{scheme}://{parts.netloc}{parts.path}{frag}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "runtime_id": list(self.runtime_id),
            "url": self.sanitized_url(),
            "source_hwnd": self.source_hwnd,
            "class_name": self.class_name,
            "is_offscreen": self.is_offscreen,
            "provider_description": self.provider_description,
            "child_class_populated_ratio": self.child_class_populated_ratio,
        }


@dataclass
class FrameHealthResult:
    ok: bool
    fallback_decision: str | None
    reason: str
    stats: dict[str, Any]


# ------------------------------------------------------------------ Frame health guard (Gate 0 locked)

def compute_luma_stats_from_bgra(
    bgra: bytes,
    width: int,
    height: int,
    *,
    center_roi_fraction: float = 0.6,
) -> dict[str, Any]:
    """Compute in-memory luminance stats on BGRA pixels (zero disk writes)."""
    if width <= 0 or height <= 0 or len(bgra) < width * height * 4:
        return {
            "width": width,
            "height": height,
            "sample_count": 0,
            "mean_luma": 0.0,
            "var_luma": 0.0,
            "nonzero_pixel_ratio": 0.0,
            "unique_luma_buckets": 0,
        }

    # Inspect central ROI to avoid window borders/titlebars hiding a black client canvas
    margin_x = int(width * (1.0 - center_roi_fraction) / 2.0)
    margin_y = int(height * (1.0 - center_roi_fraction) / 2.0)
    x0, x1 = max(0, margin_x), max(1, width - margin_x)
    y0, y1 = max(0, margin_y), max(1, height - margin_y)

    step_x = max(1, (x1 - x0) // 160)
    step_y = max(1, (y1 - y0) // 160)

    count = 0
    nonzero = 0
    total = 0.0
    total_sq = 0.0
    buckets: set[int] = set()
    stride = width * 4

    for y in range(y0, y1, step_y):
        row_off = y * stride
        for x in range(x0, x1, step_x):
            off = row_off + x * 4
            b = bgra[off]
            g = bgra[off + 1]
            r = bgra[off + 2]
            luma = 0.114 * b + 0.587 * g + 0.299 * r
            count += 1
            if luma > 0.5:
                nonzero += 1
            total += luma
            total_sq += luma * luma
            buckets.add(int(luma // 4))

    if count == 0:
        return {
            "width": width,
            "height": height,
            "sample_count": 0,
            "mean_luma": 0.0,
            "var_luma": 0.0,
            "nonzero_pixel_ratio": 0.0,
            "unique_luma_buckets": 0,
        }

    mean = total / count
    var = max(0.0, (total_sq / count) - (mean * mean))
    return {
        "width": width,
        "height": height,
        "sample_count": count,
        "mean_luma": round(mean, 3),
        "var_luma": round(var, 3),
        "nonzero_pixel_ratio": round(nonzero / count, 6),
        "unique_luma_buckets": len(buckets),
    }


def assess_frame_health(stats: dict[str, Any]) -> FrameHealthResult:
    """Enforce Gate 0 anti-black / anti-flat frame assertions (fail-closed -> review)."""
    nonzero_ratio = float(stats.get("nonzero_pixel_ratio") or 0.0)
    var_luma = float(stats.get("var_luma") or 0.0)
    unique_buckets = int(stats.get("unique_luma_buckets") or 0)

    reasons: list[str] = []
    if nonzero_ratio < MIN_NONZERO_PIXEL_RATIO:
        reasons.append(f"nonzero_pixel_ratio={nonzero_ratio:.6f}<{MIN_NONZERO_PIXEL_RATIO}")
    if var_luma < MIN_LUMA_VARIANCE:
        reasons.append(f"var_luma={var_luma:.3f}<{MIN_LUMA_VARIANCE}")
    if unique_buckets <= 2:
        reasons.append(f"unique_luma_buckets={unique_buckets}<=2")

    if reasons:
        return FrameHealthResult(
            ok=False,
            fallback_decision="review",
            reason="blank_or_flat_frame:" + ";".join(reasons),
            stats=stats,
        )
    return FrameHealthResult(ok=True, fallback_decision=None, reason="ok", stats=stats)


# ------------------------------------------------------------------ UIA3 Action Dispatch

def dispatch_uia3_action(element: Any) -> dict[str, Any]:
    """Dispatch UIA3 action with LegacyIAccessiblePattern (10018) first -> InvokePattern (10000)."""
    if element is None:
        raise BossElectronError("uia3_target_element_none")

    legacy_err = None
    try:
        pat = element.GetCurrentPattern(PAT_LEGACY)
        if pat is not None:
            # QueryInterface if real comtypes pointer, or call directly on mock/interface
            if hasattr(pat, "DoDefaultAction"):
                pat.DoDefaultAction()
            else:
                import comtypes.gen.UIAutomationClient as U

                pat.QueryInterface(U.IUIAutomationLegacyIAccessiblePattern).DoDefaultAction()
            return {"ok": True, "pattern": "LegacyIAccessiblePattern", "pattern_id": PAT_LEGACY}
    except Exception as exc:
        legacy_err = str(exc)

    try:
        pat = element.GetCurrentPattern(PAT_INVOKE)
        if pat is not None:
            if hasattr(pat, "Invoke"):
                pat.Invoke()
            else:
                import comtypes.gen.UIAutomationClient as U

                pat.QueryInterface(U.IUIAutomationInvokePattern).Invoke()
            return {
                "ok": True,
                "pattern": "InvokePattern",
                "pattern_id": PAT_INVOKE,
                "legacy_fallback_reason": legacy_err,
            }
    except Exception as exc:
        raise BossElectronError(
            f"uia3_action_dispatch_failed:legacy={legacy_err};invoke={exc}"
        ) from None

    raise BossElectronError(f"uia3_no_supported_action_pattern:legacy={legacy_err}")


# ------------------------------------------------------------------ Platform Backend Protocol

class PlatformBackend(Protocol):
    def list_boss_processes(self) -> list[ProcessInfo]: ...
    def list_top_windows(self, pids: set[int]) -> list[WindowInfo]: ...
    def list_render_child_hwnds(self, hwnd: int) -> list[int]: ...
    def find_documents_for_hwnd(self, hwnd: int) -> list[DocumentInfo]: ...
    def launch_exe(self, exe_path: Path) -> None: ...
    def capture_print_window_bgra(self, hwnd: int, flags: int = PW_RENDERFULLCONTENT) -> tuple[bytes, int, int]: ...


class Win32BossBackend:
    """Real read-only Win32 + UIA3 COM backend implementing Gate 0 contracts."""

    def __init__(self) -> None:
        self._uia = None

    def _enable_dpi(self) -> None:
        if os.name != "nt":
            return
        try:
            ctypes.WinDLL("shcore", use_last_error=True).SetProcessDpiAwareness(2)
        except Exception:
            pass
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            pass

    def _get_uia(self) -> Any:
        if self._uia is not None:
            return self._uia
        import sys
        import state_paths

        vendor = state_paths.engine_root() / "_vendor"
        if vendor.is_dir() and str(vendor) not in sys.path:
            sys.path.insert(0, str(vendor))
        import comtypes.client
        try:
            import comtypes.gen.UIAutomationClient as U
        except ImportError:
            comtypes.client.GetModule("UIAutomationCore.dll")
            import comtypes.gen.UIAutomationClient as U

        self._uia = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
        return self._uia

    def list_boss_processes(self) -> list[ProcessInfo]:
        if os.name != "nt":
            return []
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        if not snap or snap == wintypes.HANDLE(-1).value:
            return []
        found: list[ProcessInfo] = []
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                exe = entry.szExeFile
                if exe.lower() in BOSS_PROCESS_NAMES:
                    pid = int(entry.th32ProcessID)
                    path = self._query_image(kernel32, pid)
                    found.append(ProcessInfo(pid=pid, exe=exe, path=path, ppid=int(entry.th32ParentProcessID)))
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)
        return found

    def _query_image(self, kernel32: Any, pid: int) -> str:
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
            return ""
        finally:
            kernel32.CloseHandle(handle)

    def list_top_windows(self, pids: set[int]) -> list[WindowInfo]:
        if os.name != "nt" or not pids:
            return []
        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        fg = int(user32.GetForegroundWindow() or 0)
        cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        result: list[WindowInfo] = []

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        def _cb(hwnd: int, _lparam: int) -> bool:
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) not in pids:
                return True
            cls_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls_buf, len(cls_buf))
            title_buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, title_buf, len(title_buf))
            wr = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(wr))
            dwm = RECT()
            dwm_ok = dwmapi.DwmGetWindowAttribute(
                hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(dwm), ctypes.sizeof(dwm)
            ) == 0
            work_rect = None
            hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
            if hmon:
                mi = MONITORINFO()
                mi.cbSize = ctypes.sizeof(MONITORINFO)
                if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    work_rect = (int(mi.rcWork.left), int(mi.rcWork.top), int(mi.rcWork.right), int(mi.rcWork.bottom))
            dpi = int(user32.GetDpiForWindow(hwnd) or 96)
            result.append(
                WindowInfo(
                    hwnd=int(hwnd),
                    pid=int(pid.value),
                    class_name=cls_buf.value,
                    title=title_buf.value,
                    is_visible=bool(user32.IsWindowVisible(hwnd)),
                    width=int(wr.right - wr.left),
                    height=int(wr.bottom - wr.top),
                    is_iconic=bool(user32.IsIconic(hwnd)),
                    is_zoomed=bool(user32.IsZoomed(hwnd)),
                    is_foreground=int(hwnd) == fg,
                    dpi=dpi,
                    rect=(int(wr.left), int(wr.top), int(wr.right), int(wr.bottom)),
                    dwm_rect=(int(dwm.left), int(dwm.top), int(dwm.right), int(dwm.bottom)) if dwm_ok else None,
                    monitor_work=work_rect,
                )
            )
            return True

        cb = cb_type(_cb)
        user32.EnumWindows(cb, 0)
        return result

    def list_render_child_hwnds(self, hwnd: int) -> list[int]:
        if os.name != "nt":
            return []
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        handles: list[int] = []

        def _cb(child: int, _lparam: int) -> bool:
            if len(handles) >= 64:
                return False
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(child, buf, len(buf))
            if buf.value == RENDER_HOST_CLASS:
                handles.append(int(child))
            return True

        cb = cb_type(_cb)
        user32.EnumChildWindows(int(hwnd), cb, 0)
        return handles

    def find_documents_for_hwnd(self, hwnd: int) -> list[DocumentInfo]:
        if os.name != "nt":
            return []
        uia = self._get_uia()
        try:
            root = uia.ElementFromHandle(int(hwnd))
        except Exception:
            return []
        cond = uia.CreatePropertyCondition(30003, CT_DOCUMENT)
        nodes = []
        try:
            if int(root.CurrentControlType) == CT_DOCUMENT:
                nodes.append(root)
        except Exception:
            pass
        try:
            arr = root.FindAll(SCOPE_DESCENDANTS, cond)
            if arr:
                for i in range(int(arr.Length)):
                    nodes.append(arr.GetElement(i))
        except Exception:
            pass

        docs: list[DocumentInfo] = []
        for node in nodes:
            try:
                rid = tuple(int(v) for v in (node.GetRuntimeId() or ()))
            except Exception:
                continue
            url = ""
            try:
                val = node.GetCurrentPropertyValue(30045)
                if isinstance(val, str):
                    url = val
            except Exception:
                pass
            cls_name = ""
            try:
                cls_name = str(node.CurrentClassName or "")
            except Exception:
                pass
            offscreen = False
            try:
                offscreen = bool(node.CurrentIsOffscreen)
            except Exception:
                pass
            provider = ""
            try:
                provider = str(node.GetCurrentPropertyValue(30107) or "")
            except Exception:
                pass
            docs.append(
                DocumentInfo(
                    runtime_id=rid,
                    url=url,
                    source_hwnd=int(hwnd),
                    class_name=cls_name,
                    is_offscreen=offscreen,
                    provider_description=provider,
                    element=node,
                )
            )
        return docs

    def launch_exe(self, exe_path: Path) -> None:
        if not Path(exe_path).is_file():
            raise FileNotFoundError(f"boss_exe_not_found:{exe_path}")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen([str(exe_path)], creationflags=flags)

    def capture_print_window_bgra(
        self,
        hwnd: int,
        flags: int = PW_RENDERFULLCONTENT,
    ) -> tuple[bytes, int, int]:
        if os.name != "nt":
            raise BossElectronError("print_window_requires_windows")
        self._enable_dpi()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

        wr = RECT()
        if not user32.GetWindowRect(int(hwnd), ctypes.byref(wr)):
            raise BossElectronError("get_window_rect_failed")
        width = int(wr.right - wr.left)
        height = int(wr.bottom - wr.top)
        if width <= 0 or height <= 0:
            raise BossElectronError("window_empty_dimensions")

        wnd_dc = user32.GetDC(int(hwnd))
        if not wnd_dc:
            raise BossElectronError("get_dc_failed")
        mem_dc = gdi32.CreateCompatibleDC(wnd_dc)
        bmp = gdi32.CreateCompatibleBitmap(wnd_dc, width, height)
        old = gdi32.SelectObject(mem_dc, bmp)
        try:
            ok = bool(user32.PrintWindow(int(hwnd), mem_dc, int(flags)))
            if not ok:
                raise BossElectronError("print_window_failed")
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = width
            bmi.bmiHeader.biHeight = -height  # top-down DIB
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            buf = ctypes.create_string_buffer(width * height * 4)
            lines = gdi32.GetDIBits(mem_dc, bmp, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
            if lines == 0:
                raise BossElectronError("get_dibits_failed")
            return buf.raw, width, height
        finally:
            gdi32.SelectObject(mem_dc, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(int(hwnd), wnd_dc)


# ------------------------------------------------------------------ BossElectronAdapter

class BossElectronAdapter:
    """Single-host adapter for BOSS Zhipin official Electron desktop client."""

    def __init__(
        self,
        *,
        backend: PlatformBackend | None = None,
        exe_path: Path | str | None = None,
        selectors: dict[str, Any] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ):
        self.backend: PlatformBackend = backend or Win32BossBackend()
        self._explicit_exe = Path(exe_path) if exe_path else None
        self.selectors: dict[str, Any] = copy.deepcopy(selectors or ELECTRON_SELECTORS)
        self._sleep = sleep_fn
        self._monotonic = monotonic_fn
        self.bound_window: WindowInfo | None = None
        self.bound_state: str = "not_running"

    def register_selectors(self, table: dict[str, Any]) -> None:
        """Replace or merge the pluggable selector table (e.g. after Gate 0.5)."""
        if not isinstance(table, dict) or "controls" not in table:
            raise ValueError("invalid_selector_table")
        self.selectors = copy.deepcopy(table)

    def get_selector(self, name: str) -> dict[str, Any]:
        controls = self.selectors.get("controls") or {}
        if name not in controls:
            raise KeyError(f"unknown_electron_selector:{name}")
        return copy.deepcopy(controls[name])

    def resolve_exe_path(self, processes: list[ProcessInfo] | None = None) -> Path | None:
        if self._explicit_exe and self._explicit_exe.is_file():
            return self._explicit_exe
        procs = processes if processes is not None else self.backend.list_boss_processes()
        for proc in procs:
            if proc.exe.lower() == BOSS_MAIN_EXE and proc.path:
                return Path(proc.path)
        for proc in procs:
            if proc.exe.lower() == BOSS_DAEMON_EXE and proc.path:
                sibling = Path(proc.path).with_name(BOSS_MAIN_EXE)
                if sibling.is_file():
                    return sibling
        for candidate in DEFAULT_BOSS_EXE_CANDIDATES:
            if str(candidate) and candidate.is_file():
                return candidate
        return self._explicit_exe

    @staticmethod
    def is_eligible_main_window(win: WindowInfo) -> bool:
        """Gate 0 locked filter: Chrome_WidgetWin_0/1 + visible + >=400x300 + boss-zhipin.exe."""
        return (
            win.exe.lower() == BOSS_MAIN_EXE
            and win.class_name in ALLOWED_WINDOW_CLASSES
            and bool(win.is_visible)
            and not bool(win.is_iconic)
            and int(win.width) >= MIN_MAIN_WINDOW_WIDTH
            and int(win.height) >= MIN_MAIN_WINDOW_HEIGHT
        )

    def find_main_windows(self, processes: list[ProcessInfo] | None = None) -> list[WindowInfo]:
        procs = processes if processes is not None else self.backend.list_boss_processes()
        main_pids = {p.pid for p in procs if p.exe.lower() == BOSS_MAIN_EXE}
        if not main_pids:
            return []
        windows = self.backend.list_top_windows(main_pids)
        eligible = [w for w in windows if self.is_eligible_main_window(w)]
        # Prefer larger windows (e.g. workbench over small auxiliary windows) and foreground
        eligible.sort(key=lambda w: (w.is_foreground, w.width * w.height), reverse=True)
        return eligible

    def discover_documents(
        self,
        hwnd: int,
        *,
        timeout_s: float = AXTREE_TIMEOUT_SECONDS,
        poll_interval_s: float = AXTREE_POLL_INTERVAL_SECONDS,
    ) -> list[DocumentInfo]:
        """Traverse top-level HWND + all Chrome_RenderWidgetHostHWND children, deduplicated by RuntimeId."""
        deadline = self._monotonic() + max(0.0, timeout_s)
        while True:
            handles = [int(hwnd)]
            for child in self.backend.list_render_child_hwnds(int(hwnd)):
                if int(child) not in handles:
                    handles.append(int(child))

            dedup: dict[tuple[int, ...], DocumentInfo] = {}
            for handle in handles:
                for doc in self.backend.find_documents_for_hwnd(handle):
                    key = tuple(doc.runtime_id)
                    if key not in dedup:
                        dedup[key] = doc
            if dedup:
                return list(dedup.values())

            remaining = deadline - self._monotonic()
            if remaining <= 0:
                return []
            self._sleep(min(poll_interval_s, remaining))

    @staticmethod
    def classify_documents(docs: list[DocumentInfo]) -> str:
        """Distinguish ``login_page`` vs ``workbench_ready`` from discovered UIA3 documents."""
        urls = [d.url or "" for d in docs]
        if any(WORKBENCH_SHELL_RE.search(u) or BOSS_BUSINESS_URL_RE.match(u) for u in urls):
            # If workbench shell or real zhipin.com page is active, it's workbench_ready
            if not any(LOGIN_ROUTE_RE.search(u) for u in urls):
                return "workbench_ready"
        if any(LOGIN_ROUTE_RE.search(u) for u in urls):
            return "login_page"
        if any(BOSS_BUSINESS_URL_RE.match(u) for u in urls):
            return "workbench_ready"
        # Visible window with shell loaded but unknown route defaults conservatively to login_page
        return "login_page"

    def detect_state(self, *, ax_timeout_s: float = AXTREE_TIMEOUT_SECONDS) -> dict[str, Any]:
        """Detect current BOSS Electron four-state and rebind seamlessly across login -> workbench."""
        procs = self.backend.list_boss_processes()
        main_procs = [p for p in procs if p.exe.lower() == BOSS_MAIN_EXE]
        daemon_procs = [p for p in procs if p.exe.lower() == BOSS_DAEMON_EXE]

        if not main_procs and not daemon_procs:
            self.bound_window = None
            self.bound_state = "not_running"
            return {
                "state": "not_running",
                "main_process_count": 0,
                "daemon_process_count": 0,
                "window": None,
                "documents": [],
                "rebound": False,
            }

        eligible = self.find_main_windows(procs)
        if not eligible:
            self.bound_window = None
            self.bound_state = "tray_hidden"
            return {
                "state": "tray_hidden",
                "main_process_count": len(main_procs),
                "daemon_process_count": len(daemon_procs),
                "window": None,
                "documents": [],
                "rebound": False,
            }

        # Check all eligible windows; prefer a workbench_ready window over login_page during transition
        chosen_win: WindowInfo | None = None
        chosen_docs: list[DocumentInfo] = []
        chosen_state = "login_page"
        for win in eligible:
            docs = self.discover_documents(win.hwnd, timeout_s=ax_timeout_s)
            state = self.classify_documents(docs)
            if state == "workbench_ready":
                chosen_win, chosen_docs, chosen_state = win, docs, state
                break
            if chosen_win is None:
                chosen_win, chosen_docs, chosen_state = win, docs, state

        assert chosen_win is not None
        previous_hwnd = self.bound_window.hwnd if self.bound_window else None
        rebound = previous_hwnd is not None and previous_hwnd != chosen_win.hwnd
        self.bound_window = chosen_win
        self.bound_state = chosen_state
        return {
            "state": chosen_state,
            "main_process_count": len(main_procs),
            "daemon_process_count": len(daemon_procs),
            "window": chosen_win.to_dict(),
            "documents": [d.to_dict() for d in chosen_docs],
            "rebound": rebound,
            "previous_hwnd": previous_hwnd,
        }

    def wake_from_tray(
        self,
        *,
        timeout_s: float = WAKE_TIMEOUT_SECONDS,
        poll_interval_s: float = WAKE_POLL_INTERVAL_SECONDS,
    ) -> dict[str, Any]:
        """Wake BOSS Electron via single-instance launch and poll 200ms up to 5000ms."""
        started = self._monotonic()
        initial = self.detect_state(ax_timeout_s=0.2)
        if initial["state"] in ("login_page", "workbench_ready"):
            return dict(initial, woke=False, elapsed_ms=0.0)

        procs = self.backend.list_boss_processes()
        exe = self.resolve_exe_path(procs)
        if exe is None:
            raise BossElectronError("boss_exe_path_not_found")

        self.backend.launch_exe(exe)
        deadline = started + max(0.0, timeout_s)
        while True:
            eligible = self.find_main_windows()
            if eligible:
                detected = self.detect_state()
                return dict(
                    detected,
                    woke=True,
                    elapsed_ms=round((self._monotonic() - started) * 1000.0, 1),
                )
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                return {
                    "state": "tray_hidden" if self.backend.list_boss_processes() else "not_running",
                    "woke": False,
                    "timed_out": True,
                    "elapsed_ms": round((self._monotonic() - started) * 1000.0, 1),
                    "window": None,
                    "documents": [],
                }
            self._sleep(min(poll_interval_s, remaining))

    def capture_window_frame(
        self,
        hwnd: int | None = None,
        *,
        flags: int = PW_RENDERFULLCONTENT,
    ) -> dict[str, Any]:
        """Capture window via PrintWindow(PW_RENDERFULLCONTENT=2) + Gate 0 anti-black guard."""
        target_hwnd = int(hwnd or (self.bound_window.hwnd if self.bound_window else 0))
        if not target_hwnd:
            return {
                "ok": False,
                "fallback_decision": "review",
                "reason": "boss_window_not_bound",
                "stats": {},
            }
        try:
            bgra, width, height = self.backend.capture_print_window_bgra(target_hwnd, flags=flags)
        except Exception as exc:
            return {
                "ok": False,
                "fallback_decision": "review",
                "reason": f"capture_error:{exc}",
                "stats": {},
            }
        stats = compute_luma_stats_from_bgra(bgra, width, height)
        health = assess_frame_health(stats)
        if not health.ok:
            return {
                "ok": False,
                "fallback_decision": "review",
                "reason": health.reason,
                "stats": stats,
                "bgra": None,
            }
        return {
            "ok": True,
            "fallback_decision": None,
            "reason": "ok",
            "stats": stats,
            "width": width,
            "height": height,
            "bgra": bgra,
        }

    def dispatch_action(self, element: Any) -> dict[str, Any]:
        """Dispatch UIA3 action via LegacyIAccessiblePattern (10018) first -> InvokePattern (10000)."""
        return dispatch_uia3_action(element)

    def self_check(self, *, include_screenshot: bool = True) -> dict[str, Any]:
        """Read-only pre-flight health check (zero clicks, zero inputs, zero disk writes)."""
        state_info = self.detect_state()
        warnings: list[str] = []
        blocking_issues: list[str] = []
        docs = state_info.get("documents") or []

        if state_info["state"] == "not_running":
            blocking_issues.append("boss_client_not_running")
        elif state_info["state"] == "tray_hidden":
            warnings.append("boss_client_in_tray_wake_required")
        elif state_info["state"] == "login_page":
            blocking_issues.append("boss_login_required")
        elif state_info["state"] == "workbench_ready":
            if not docs:
                blocking_issues.append("uia3_documents_empty")

        msaa_proxy_detected = any(
            "msaa proxy" in str(d.get("provider_description") or "").lower() for d in docs
        )
        if msaa_proxy_detected:
            warnings.append("uia3_msaa_proxy_active_class_names_may_be_empty")
        if not self.selectors.get("verified_post_login"):
            warnings.append("gate0_5_post_login_selectors_pending_verification")

        screenshot_result: dict[str, Any] | None = None
        if include_screenshot and state_info.get("window"):
            cap = self.capture_window_frame(state_info["window"]["hwnd"])
            screenshot_result = {
                "ok": cap["ok"],
                "reason": cap["reason"],
                "fallback_decision": cap["fallback_decision"],
                "stats": cap["stats"],
            }
            if not cap["ok"]:
                blocking_issues.append("screenshot_health_check_failed:" + cap["reason"])

        return {
            "healthy": len(blocking_issues) == 0 and state_info["state"] == "workbench_ready",
            "state": state_info["state"],
            "main_process_count": state_info["main_process_count"],
            "daemon_process_count": state_info["daemon_process_count"],
            "window": state_info["window"],
            "document_count": len(docs),
            "documents": docs,
            "msaa_proxy_detected": msaa_proxy_detected,
            "selector_schema": self.selectors.get("schema_version"),
            "selectors_verified_post_login": bool(self.selectors.get("verified_post_login")),
            "screenshot_check": screenshot_result,
            "warnings": warnings,
            "blocking_issues": blocking_issues,
        }
