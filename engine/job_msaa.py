"""Read already mounted job cards through MSAA, scoped to one live BOSS frame."""
import re
import time
from urllib.parse import urlsplit


def read_mounted_jobs(handles, frame_url, parse_card, deadline, *, evidence=None):
    import ctypes as c
    from ctypes import wintypes
    import comtypes.client
    from comtypes import COMError
    from comtypes.automation import VARIANT

    api = comtypes.client.GetModule("oleacc.dll")
    ole = c.OleDLL("oleacc")
    target = urlsplit(frame_url)
    if target.hostname != "www.zhipin.com" or not target.path.startswith("/web/frame/job"):
        return [], 0, 0

    def children(obj):
        n = min(obj.accChildCount, 512)
        if n <= 0:
            return
        arr = (VARIANT * n)()
        count = c.c_long()
        ole.AccessibleChildren(obj, 0, n, arr, c.byref(count))
        for i in range(count.value):
            child = arr[i].value
            if isinstance(child, int):
                yield obj, child
            elif child is not None:
                yield child.QueryInterface(api.IAccessible), 0

    def visit(obj, key, depth, inside=False, tokens=None):
        nonlocal count, total, visited, found, mixed
        if depth > 64 or visited >= 8000 or time.monotonic() >= deadline:
            raise TimeoutError("msaa_budget")
        visited += 1
        role = obj.accRole[key]
        if role == 15:  # ROLE_SYSTEM_DOCUMENT
            if inside:
                return
            url = urlsplit(obj.accValue[key] or "")
            inside = (url.scheme, url.netloc, url.path) == (target.scheme, target.netloc, target.path)
            if inside:
                if obj.accState[key] & 0x8000:  # invisible, distinct from offscreen
                    return
                found = True
        if inside and role == 41:  # ROLE_SYSTEM_STATICTEXT
            label = (obj.accName[key] or "").strip()
            if tokens is not None and label:
                tokens.append(label)
            elif match := re.fullmatch(r"共\s*(\d+)\s*个职位", label):
                if not obj.accState[key] & (0x8000 | 0x10000):  # invisible or offscreen
                    total = int(match[1])
                    totals.add(total)
            return
        card = inside and role == 34 and tokens is None
        if card:
            tokens = []
        if not key:
            for child, index in children(obj):
                visit(child, index, depth + 1, inside, tokens)
                if found and not inside:
                    return
        if card and ("编辑" in tokens or "看过我" in tokens) and (
                {"待开放", "已关闭", "已下线", "审核中", "已暂停"} & set(tokens)):
            mixed = True
        if card and "开放中" in tokens and ("编辑" in tokens or "看过我" in tokens):
            count += 1
            # The optional promotion banner is a sibling of the card body.
            for i, text in enumerate(tokens):
                if "优先曝光" in text or text.startswith("倒计时"):
                    tokens = tokens[:i]
                    break
            row = parse_card(tokens, read_metrics=False)
            if row and row["status"] == "active":
                rows.append(row)

    for hwnd in handles:
        rows = []
        count = total = visited = 0
        mixed, totals = False, set()
        found = False
        root = c.POINTER(api.IAccessible)()
        try:
            ole.AccessibleObjectFromWindow(wintypes.HWND(hwnd), wintypes.DWORD(0xfffffffc),
                                           c.byref(api.IAccessible._iid_), c.byref(root))
            visit(root, 0, 0)
        except (OSError, COMError):
            continue
        if found:
            if evidence is not None:
                evidence.update(mixed=mixed, visible_totals=totals)
            return rows, total, count
    return [], 0, 0
