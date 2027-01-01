"""BOSS region selector. Work only inside the recommendation document, never card text."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from . import boss_electron as be

LOCAL = "仅推荐期望城市为本城市的牛人"


class RegionError(RuntimeError):
    pass


class CityMismatch(RegionError):
    pass


@dataclass
class Panel:
    trigger: object
    label: str
    city: str = ""
    districts: tuple = ()
    areas: tuple = ()
    checkbox: object = None
    confirm: object = None

    def option(self, name, *, area=False):
        matches = [node for text, node in (self.areas if area else self.districts) if text == name]
        if len(matches) != 1:
            raise RegionError("未找到唯一匹配的" + ("商圈" if area else "区县"))
        return matches[0]

    def checked(self):
        try:
            state = self.checkbox.GetCurrentPropertyValue(30086)  # Toggle.ToggleState
            if type(state) is int and state in (0, 1):
                return bool(state)
        except Exception:
            pass
        try:
            state = self.checkbox.GetCurrentPropertyValue(30095)  # LegacyIAccessible.State
            if type(state) is int and not state & 0x20:
                return bool(state & 0x10)
        except Exception:
            pass
        raise RegionError("无法核验期望城市开关")


def _rows(root, walker):
    # RawView is hierarchical. Preserve document order (the generic BFS interleaves columns).
    stack = [root]
    for _ in range(1500):
        if not stack:
            return
        n = stack.pop()
        if be._element_automation_id(n) == "recommend-list":
            continue
        ct = be._element_control_type(n)
        name = be._element_name(n).strip()
        if ct in (be.CT_CHECKBOX, be.CT_TEXT, be.CT_BUTTON) and name:
            if not re.fullmatch(r"[\ue000-\uf8ff]+", name):
                yield (name, n, ct)
            if ct != be.CT_CHECKBOX:
                continue
        stack.extend(reversed(be.iter_raw_children(n, walker)))
    raise RegionError("区域控件树不完整")


def read(adapter, target):
    frame = getattr(adapter.bound_layers, "recommend_frame", None)
    if not frame:
        raise RegionError("推荐页不可用")
    walker = adapter._resolve_walker()
    header = adapter._extract_live_recommend_header(frame, walker=walker)
    title = header.get("current_job_title", "")
    if not target or be.match_recommend_job_title(title, target) < 3:
        raise RegionError("当前推荐岗位不匹配")
    rows = []
    found = False
    for name, node, ct in _rows(frame.element, walker):
        if not found:
            found = name == title
        elif re.fullmatch(r"筛选(?:[·•\s(（]*\d+[)）]?)?", name):
            break
        else:
            rows.append((name, node, ct))
    else:
        raise RegionError("未定位到独立区域入口")
    if not rows or rows[0][2] != be.CT_TEXT:
        raise RegionError("区域入口异常")
    label, trigger, _ = rows[0]
    # BOSS splits the selected-area count across three text nodes, even when closed.
    if (len(rows) >= 3 and rows[1][0] in ("·", "•") and rows[2][0].isdigit()
            and rows[1][2] == rows[2][2] == be.CT_TEXT):
        label += "·" + rows[2][0]
        del rows[1:3]
    if len(rows) == 1:
        return Panel(trigger, label)
    local = [i for i, (s, _, t) in enumerate(rows) if s == LOCAL and t == be.CT_CHECKBOX]
    if len(local) != 1 or local[0] < 3 or rows[2][0] != "不限":
        raise RegionError("区域面板结构不匹配")
    stop = local[0]
    buttons = [n for s, n, t in rows[stop:] if s == "确认" and t == be.CT_BUTTON]
    if len(buttons) != 1:
        raise RegionError("无法识别区域确认按钮")
    mid = next((i for i in range(3, stop) if rows[i][0] == "不限"), stop)
    def column(items):
        result = []
        for s, n, t in items:
            if t not in (be.CT_TEXT, be.CT_CHECKBOX):
                raise RegionError("无法确认区域列表边界")
            if not result or s != result[-1][0]:
                result.append((s, n))
        return tuple(result)
    return Panel(trigger, label, rows[1][0], column(rows[2:mid]), column(rows[mid:stop]),
                 rows[stop][1], buttons[0])


def apply(adapter, target, region, guard):
    """Confirm and re-open the selector before trusting the header (it changes on preview)."""
    city, district, area = (region[k] for k in ("city", "district", "area"))
    targets = area.split("、") if area else []
    if targets and (not district or len(set(targets)) != len(targets)
                    or any(not n or n == "不限" for n in targets)):
        raise RegionError("商圈选择不完整")
    sleep = getattr(adapter, "_sleep", time.sleep)
    # Only the selected column is present in RawView. Verify the district before the area.
    def names_of(panel):
        return [s for s, _ in panel.areas if s != "不限"]

    def snapshot():
        guard()
        panel = read(adapter, target)
        if panel.city and panel.city.removesuffix("市") != city.removesuffix("市"):
            raise CityMismatch("当前岗位城市与配置不符，请核对岗位映射和词库地区")
        return panel

    def click(panel, locate):
        guard()
        node = locate(panel)
        if be._element_is_offscreen(node):
            if not adapter.scroll_into_view(node).get("ok"):
                raise RegionError("无法滚动至指定区域")
            # Chromium can replace the whole district column during scrolling.
            # Reacquire the exact option in the same panel, never click a stale handle.
            for _ in range(6):
                sleep(.15)
                fresh = snapshot()
                if (fresh.city, fresh.label) != (panel.city, panel.label):
                    raise RegionError("滚动期间区域面板已变化")
                node = locate(fresh)
                if not be._element_is_offscreen(node):
                    break
            else:
                raise RegionError("区域选项不可见")
            guard()
        if not adapter.dispatch_action_once(node).get("ok"):
            raise RegionError("区域操作没有响应")
        sleep(.18)

    def wait(matches):
        for _ in range(10):
            p = snapshot()
            if matches(p):
                return p
            sleep(.16)
        raise RegionError("未能核实区域选择结果")

    def opened(p):
        if not p.city:
            click(p, lambda x: x.trigger)
            p = wait(lambda x: bool(x.city))
        # The city and the "不限" placeholder can mount before the district list.
        # Only observe. A changed selection or an ambiguous option must still stop us.
        if district and not any(s == district for s, _ in p.districts):
            original = p.city, p.label
            def ready(current):
                if (current.city, current.label) != original:
                    raise RegionError("读取区县期间区域面板已变化")
                return any(s == district for s, _ in current.districts)
            p = wait(ready)
        if district:
            p.option(district)
        return p

    def matches_count(p, count):
        if count == 0:
            return p.label == district
        if count == 1 and p.label in (targets[0], district + "·" + targets[0], district + "-" + targets[0]):
            return True
        return p.label == district + "·" + str(count)

    def selected(p):
        if targets:
            return matches_count(p, len(targets))
        return p.label == district if district else p.label in ("不限", "区域", "地区", city, city + "市", "地点")

    p = opened(snapshot())
    # Reset a previously selected area before targeting the same district again.
    if district and p.label != district and names_of(p):
        click(p, lambda x: x.option("不限"))
        p = wait(lambda x: x.city and not names_of(x))
    if not district or p.label != district:
        click(p, lambda x: x.option(district or "不限"))
        p = wait(lambda x: x.city and (x.label == district if district else selected(x)))
    if district:
        p.option(district)
        if area:
            p = wait(lambda x: x.city and x.label == district and all(n in names_of(x) for n in targets))
            initial = names_of(p)
            for n in targets:
                p.option(n, area=True)
            for count, name in enumerate(targets, 1):
                click(p, lambda x: x.option(name, area=True))
                p = wait(lambda x: x.city and matches_count(x, count))
                if names_of(p) != initial:
                    raise RegionError("商圈选项已变化，请重新核验")
    original_names = names_of(p)
    if p.checked() != region["only_local"]:
        click(p, lambda x: x.checkbox)
        p = wait(lambda x: x.city and x.checked() == region["only_local"])
    if not selected(p):
        raise RegionError("所选区域与目标不一致")
    click(p, lambda x: x.confirm)
    closed = wait(lambda x: not x.city and selected(x))
    sleep(.35)
    verified = opened(closed)
    for name in targets:
        verified.option(name, area=True)
    names = names_of(verified) if district else []
    if (not selected(verified) or verified.checked() != region["only_local"]
            or (district and names != original_names)):
        raise RegionError("区域确认后回读不一致")
    if targets and verified.label == district + "·" + str(len(targets)):
        # Prove membership, not just the count. In the reopened draft, remove
        # exactly our options in reverse order and restore them without saving.
        def toggle(panel, name, expected):
            click(panel, lambda x: x.option(name, area=True))
            return wait(lambda x: x.city and matches_count(x, expected)
                        and names_of(x) == original_names and x.checked() == region["only_local"])

        for i in reversed(range(len(targets))):
            verified = toggle(verified, targets[i], i)
        for i, name in enumerate(targets, 1):
            verified = toggle(verified, name, i)
    click(verified, lambda x: x.trigger)
    final = wait(lambda x: not x.city and selected(x))
    return final.label, names
