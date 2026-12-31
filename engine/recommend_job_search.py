"""Scoped UIA ValuePattern search in the open BOSS recommendation job menu."""
from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass

import focus_guard
from adapters import boss_electron as be


def _key(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def _identity(control):
    try:
        rid = tuple(control.GetRuntimeId() or ())
        if rid:
            return rid
    except Exception:
        pass
    # Only the same live object is acceptable when the provider has no runtime ID.
    return id(control)


def _parts(label):
    # A literal underscore can also be part of a job title.
    fields = re.split(r"\s+_\s+|\s+_|_\s+", label, maxsplit=2)
    title = fields[0].strip()
    company = fields[1].strip() if len(fields) > 1 else ""
    city = be._BOSS_SALARY_RE.split(fields[2], maxsplit=1)[0].strip() if len(fields) == 3 else ""
    return title, company, city


def _rows(menu, walker, edit, footer):
    result = []
    rows = be.iter_raw_children(menu, walker)
    if len(rows) > 80:
        raise ValueError("oversized_menu")
    for row in rows:
        if be._element_control_type(row) != be.CT_LIST_ITEM:
            continue
        box = be._element_bounds(row)
        # Mixed-DPI secondary displays may report every descendant offscreen.
        # Keep the row within the same popup's UIA coordinates, never screen pixels.
        x, y, width, height = (box[k] for k in ("x", "y", "width", "height"))
        overlap = min(x + width, edit["x"] + edit["width"]) - max(x, edit["x"])
        inside = (overlap >= edit["width"] * .45 and 8 <= height <= max(140, edit["height"] * 3)
                  and y >= edit["y"] + edit["height"] * .5
                  and y + height <= (footer["y"] + 5 if footer else edit["y"] + edit["height"] * 12))
        texts = [n for n in be.iter_raw_descendants(row, walker=walker, max_nodes=24)
                 if be._element_control_type(n) == be.CT_TEXT]
        texts.sort(key=lambda n: be._element_bounds(n)["x"])
        label = "".join(be._element_name(n) for n in texts).strip()
        title, company, city = _parts(label)
        valid = (bool(title and company and city)
                    and not be.is_closed_job_title(label) and not be.is_closed_job_title(title)
                    and not re.search("待开放|审核中|审核失败|审核未通过|已暂停", label))
        complete = valid and "…" not in label and "..." not in label
        clipped_company = (inside and valid and bool(re.fullmatch(r"[^….]{3,}(?:…+|\.\.\.)", company))
                           and not re.search(r"…|\.\.\.", title + city)
                           and bool(be._BOSS_SALARY_RE.search(label)))
        result.append(dict(element=row, label=label, bounds=box, title=title, company=company,
                           city=city, selectable=inside and complete, clipped_company=clipped_company,
                           source="popup_value"))
    return result


class _Conflict(Exception):
    """A known conflict also rules out the legacy wheel path."""


def _frame_key(frame):
    # detect_state builds a new DocumentInfo for the same live UIA document.
    return tuple(getattr(frame, "runtime_id", ()) or ()) or id(frame)


def _snapshot(adapter, origin=None, *, start=False, cleanup=False):
    frame = adapter.bound_layers.recommend_frame
    if frame is None or not be._is_live_element(frame.element):
        raise ValueError("no_frame")
    walker = adapter._resolve_walker()
    nodes = be.iter_raw_descendants(
        frame.element, walker=walker, max_nodes=220,
        skip_subtree=lambda n: be._element_control_type(n) in (be.CT_DOCUMENT, be.CT_LIST)
        or be._element_automation_id(n) == "recommend-list",
    )
    edits = [n for n in nodes if be._element_control_type(n) == be.CT_EDIT
             and be._element_name(n) == "请输入职位名称"]
    if not edits:
        return None
    if len(edits) != 1 or len(nodes) >= 220:
        raise _Conflict("uncertain_menu")
    edit = edits[0]
    try:
        pattern = edit.GetCurrentPattern(be.PAT_VALUE)
        if not hasattr(pattern, "SetValue"):
            import comtypes.gen.UIAutomationClient as U
            pattern = pattern.QueryInterface(U.IUIAutomationValuePattern)
        value = pattern.CurrentValue
    except Exception:
        if be._element_value(edit):
            raise _Conflict("existing_input")
        return None
    if start and value:
        raise _Conflict("existing_input")
    pane = walker.GetParentElement(walker.GetParentElement(edit))
    if not be._is_live_element(pane) or be._element_control_type(pane) == be.CT_DOCUMENT:
        raise ValueError("no_popup")
    nodes = be.iter_raw_descendants(pane, walker=walker, max_nodes=180)
    menus = [n for n in nodes if be._element_control_type(n) == be.CT_LIST]
    footers = [n for n in nodes if be._element_name(n) == "调整顺序"]
    if (len(nodes) >= 180 or len(menus) > 1 or len(footers) > 1
            or sum(be._element_control_type(n) == be.CT_EDIT for n in nodes) != 1):
        raise _Conflict("uncertain_structure")
    if not menus and not cleanup:
        return None
    hdr = adapter._extract_live_recommend_header(frame, walker=walker)
    selector = hdr.get("job_selector")
    if not be._is_live_element(selector) or be._element_control_type(selector) != be.CT_GROUP:
        raise ValueError("no_selector")
    owner = (_frame_key(frame), _identity(pane), _identity(edit), hdr.get("current_job_title"))
    if origin is not None and owner != origin["owner"]:
        raise ValueError("changed_popup")
    s, e = be._element_bounds(selector), be._element_bounds(edit)
    order = footers[0] if footers else None
    f = be._element_bounds(order) if order is not None else None
    gap = e["y"] - s["y"] - s["height"]
    if not (s["width"] >= 100 and s["height"] > 0 and e["height"] > 0
            and abs(s["x"] - e["x"]) < s["width"] * .6
            and abs(s["width"] - e["width"]) < s["width"] * .6
            and 0 <= gap <= max(60, 2 * s["height"])):
        raise ValueError("unrelated_edit")
    if f and not (e["y"] + e["height"] < f["y"] <= e["y"] + max(700, e["height"] * 20)
                  and f["x"] < e["x"] + e["width"] and f["x"] + f["width"] > e["x"]):
        raise ValueError("unrelated_footer")
    if not isinstance(value, str) or not (order is not None or value or origin is not None or cleanup):
        raise ValueError("unverified_value")
    rows = _rows(menus[0], walker, e, f) if menus and not cleanup else []
    return dict(open=True, search=edit, order=order, owner=owner, pane=pane, pattern=pattern, value=value,
                rows=rows, options=[r for r in rows if r["selectable"]])


def inspect_job_popup(adapter):
    """Read the active recommendation popup even when its offscreen flags are unreliable."""
    try:
        state = _snapshot(adapter)
        if state is not None:
            return dict(open=True, search=state["search"], order=state["order"],
                        options=[] if state["value"] else state["options"])
    except Exception:
        pass
    return None


def _write(adapter, state, expected, text, guard):
    pattern = state["pattern"]
    with adapter._noactivate_scope(), focus_guard.self_input_scope():
        if (not guard() or pattern.CurrentIsReadOnly or pattern.CurrentValue != expected
                or _frame_key(adapter.bound_layers.recommend_frame) != state["owner"][0]):
            return False
        pattern.SetValue(text)
        return True


def _window_key(adapter):
    win = getattr(adapter, "bound_window", None)
    return getattr(win, "hwnd", None), getattr(win, "pid", None)


@dataclass
class _OwnedQuery:
    # Keep only scalar identities, never stale COM pointers.
    window: tuple
    owner: tuple
    term: str
    expires: float
    selected_label: str = ""
    observed: bool = False


def cleanup_search(adapter, guard, *, restore_rows=None, final=False):
    """Clear only our own query. A hidden menu must never be reopened for cleanup."""
    owned = getattr(adapter, "_owned_job_query", None)
    if not isinstance(owned, _OwnedQuery):
        return "none"
    sleep = getattr(adapter, "_sleep", time.sleep)

    def forget(reason):
        if getattr(adapter, "_owned_job_query", None) is owned:
            adapter._owned_job_query = None
        return reason

    # A completed switch can leave only a hidden menu. Expired ownership
    # must not turn the next, unrelated switch into a window-guard failure.
    if time.monotonic() >= owned.expires or _window_key(adapter) != owned.window:
        return forget("none")

    def safe():
        layers = getattr(adapter, "bound_layers", None)
        return (guard() and getattr(adapter, "_owned_job_query", None) is owned
                and _window_key(adapter) == owned.window and time.monotonic() < owned.expires
                and getattr(layers, "recommend_frame", None) is not None
                and not getattr(layers, "resume_frame", None))

    # Chromium may return a pre-search tree immediately after SetValue, or
    # restore a queued search after it has already acknowledged an empty edit.
    stable = writes = 0
    clearing = False
    filtered = None
    for attempt in range(6):
        try:
            if attempt:
                sleep(.15)
            if not safe():
                return forget("guard_changed")
            state = _snapshot(adapter, cleanup=restore_rows is None)
            if state is None:
                if restore_rows is not None:
                    continue
                # A successful dispatch often unmounts the whole menu. The next
                # open may reuse this same live edit. Never trust a replacement.
                if not all(isinstance(k, tuple) for k in owned.owner[:3]):
                    forget("closed")
                return "closed"
            owner = state["owner"]
            if (owner[:3] != owned.owner[:3] or not owner[3]
                    or owner[3] not in (owned.owner[3], owned.selected_label)):
                return forget("context_changed")
            if state["value"] not in ("", owned.term):
                return forget("input_changed")
            if state["value"]:
                owned.observed = True
                stable = 0
                if not clearing:
                    if writes >= 2:
                        return "unconfirmed"
                    if getattr(state["search"], "CurrentHasKeyboardFocus", False):
                        return forget("input_changed")
                    filtered = [r["label"] for r in state["rows"]]
                    if not _write(adapter, state, owned.term, "", safe):
                        return forget("input_changed")
                    writes += 1
                    clearing = True
                continue
            clearing = False
            if restore_rows is not None:
                restored = [r["label"] for r in state["rows"]]
                if (not owned.observed or state["order"] is None or not state["options"]
                        or (restored != restore_rows and restored == filtered)):
                    stable = 0
                    continue
            stable += 1
            if stable >= 2 or (restore_rows is None and not writes and owned.observed):
                if not safe():
                    return forget("guard_changed")
                return forget("cleared") if final else "cleared"
        except Exception:
            return "unconfirmed"
    return "unconfirmed"


def search_job(adapter, target, *, guard, company="", city=""):
    """Return matched/option, fallback (safe to reread), or blocked. Never invoke a row here."""
    def blocked(reason):
        return dict(status="blocked", reason=reason)

    title, target_company, target_city = _parts(target)
    if (not title or "…" in target or "..." in target
            or (company and target_company and _key(company) != _key(target_company))
            or (city and target_city and _key(city) != _key(target_city))):
        return blocked("uncertain_target")
    company, city = company or target_company, city or target_city
    # Some BOSS builds limit the search edit to seven characters. Only own exactly what we wrote.
    term = title[:7].rstrip()
    sleep = getattr(adapter, "_sleep", time.sleep)
    try:
        if not guard():
            return blocked("guard_changed")
        try:
            origin = _snapshot(adapter, start=True)
        except _Conflict as exc:
            return blocked(str(exc))
        except Exception:
            # No writes took place. Older builds can still use the adapter's
            # independently verified popup-wheel path.
            origin = None
        if not guard():
            return blocked("guard_changed")
        if origin is None:
            return dict(status="fallback", reason="no_search")
        if origin["value"] or origin["order"] is None:
            return blocked("existing_input")
        if sum(_key(r["title"]) == _key(title) for r in origin["rows"]) > 1:
            return blocked("ambiguous")
        if origin["pattern"].CurrentIsReadOnly:
            return dict(status="fallback", reason="readonly")
    except Exception:
        return blocked("unverified_popup")

    used = False

    def clear():
        nonlocal used
        if used:
            return False
        used = True
        if getattr(adapter, "_owned_job_query", None) is not owned:
            return False
        before = [r["label"] for r in origin["rows"]]
        return cleanup_search(adapter, guard, restore_rows=before) == "cleared"

    try:
        if not _write(adapter, origin, "", term, guard):
            return blocked("input_changed")
    except Exception:
        # A failed call provides no ownership proof for a subsequent deletion.
        return blocked("write_unconfirmed")

    owned = _OwnedQuery(_window_key(adapter), origin["owner"], term, time.monotonic() + 45)
    adapter._owned_job_query = owned
    reason = "no_result"
    previous_clipped = None
    try:
        for _ in range(5):
            prior, previous_clipped = previous_clipped, None
            sleep(.23)
            if not guard():
                adapter._owned_job_query = None
                return blocked("guard_changed")
            state = _snapshot(adapter, origin)
            if state is None:
                continue
            if state["value"] != term:
                if state["value"]:
                    adapter._owned_job_query = None
                    return blocked("input_changed")
                continue
            owned.observed = True
            matches = [r for r in state["rows"] if _key(r["title"]) == _key(title)]
            # BOSS shortens the company even when the full job title is visible.
            # A search can also return longer titles containing the search term.
            # Require a single exact title. Every sibling must be identifiable and
            # distinct even after removing status badges, never just a prefix.
            clipped = (len(matches) == 1 and not company and matches[0].get("clipped_company")
                       and all(r is matches[0] or (
                           (r["selectable"] or r.get("clipped_company"))
                           and be.match_recommend_job_title(r["label"], title) < 3
                       ) for r in state["rows"]))
            if not clipped and any(not row["selectable"] and _key(be.clean_boss_job_title(row["title"])[0]) == _key(title)
                   for row in state["rows"]):
                reason = "identity_conflict"
                continue
            if len(matches) > 1:
                reason = "ambiguous"
                break
            if any(not r["title"] or "…" in r["title"] or "..." in r["title"] for r in state["rows"]):
                # A second, incomplete row might be another occurrence of this job.
                reason = "incomplete"
                continue
            if matches:
                row = matches[0]
                if ((not clipped and not row["selectable"]) or (company and _key(row["company"]) != _key(company))
                        or (city and _key(row["city"]) != _key(city))):
                    reason = "identity_conflict"
                    continue
                if clipped:
                    previous_clipped = tuple(r["label"] for r in state["rows"])
                    if prior != previous_clipped:
                        reason = "incomplete"
                        continue
                if not guard() or state["pattern"].CurrentValue != term:
                    adapter._owned_job_query = None
                    return blocked("input_changed")
                owned.selected_label = row["label"]
                return dict(status="matched", reason="exact", option=row, clear=clear)
    except Exception:
        reason = "search_failed"
    if not clear():
        return blocked("restore_unverified")
    if reason in ("ambiguous", "identity_conflict", "incomplete"):
        return blocked(reason)
    return dict(status="fallback", reason=reason)
