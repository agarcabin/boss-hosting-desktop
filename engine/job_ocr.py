"""Local, read-only OCR for the final Job Management retry. Never persist frames."""
from __future__ import annotations

import re
from dataclasses import dataclass


class VisualReadError(Exception):
    """Only fixed reason codes may be written to traces."""


@dataclass(frozen=True)
class Box:
    text: str
    score: float
    left: float
    top: float
    right: float
    bottom: float

    @property
    def x(self):
        return (self.left + self.right) / 2

    @property
    def y(self):
        return (self.top + self.bottom) / 2

    @property
    def height(self):
        return max(1, self.bottom - self.top)


@dataclass(frozen=True)
class Page:
    rows: tuple[str, ...]
    positions: tuple[int, ...]
    total: int | None
    partial: bool
    cut_top: bool = False
    gaps: bool = False


def parse_page(boxes, height, *, allow_gaps=False):
    """Pair the left title with the open status. Never depend on traffic counters."""
    items = [Box(b["text"].strip(), b["score"], *b["box"]) for b in boxes]
    totals = set()
    for b in items:
        m = re.fullmatch(r"(?:共(\d+)个职位|开放中[（(](\d+)[）)])", re.sub(r"\s", "", b.text))
        if m and b.score >= .9:
            totals.add(int(m[1] or m[2]))
    if len(totals) > 1:
        raise VisualReadError("count_changed")

    rows, positions = [], []
    misses = []
    # A real status has a title above and to its left. A subtitle is
    # level with or below the status. Never infer an open job from a title alone.
    statuses = sorted((b for b in items if b.text.lstrip("·•.● ") == "开放中"), key=lambda b: b.y)
    for status in statuses:
        h = status.height
        titles = [b for b in items if b.left < .45 * status.left and b.right < .85 * status.left
                  and .35 * h < status.y - b.y < 2.1 * h
                  and b.text not in ("集", "竞", "□", "☐", "全部", "待开放", "审核未通过", "已关闭")
                  and not b.text.isdecimal()]
        if not titles and status.y < 3*h:
            continue  # status filter, not a row
        if (status.score < .9 or len(titles) != 1 or titles[0].score < .88
                or not titles[0].text.strip(" .．…")):
            misses.append(status.y)
            continue
        # RapidOCR often decodes a double dash before hourly pay as two Han characters.
        title = re.sub(r"一一(?=\s*\d+(?:\.\d+)?\s*元?[/／]小时)", "——", titles[0].text)
        card = make_card(title)
        if not card or card["status"] != "active":
            misses.append(status.y)
            continue
        rows.append(title)
        positions.append(round(status.y))

    if len(set(rows)) != len(rows):
        raise VisualReadError("duplicate_titles")
    if not rows:
        raise VisualReadError("no_complete_rows")
    # A caption without a corresponding status can indicate a clipped row.
    misses.extend(b.y for b in items if "看过我" in b.text
                  and not any(-.3*b.height < b.y - y < 2.3*b.height for y in positions))
    gaps = any(positions[0] < y < positions[-1] for y in misses)
    if gaps and not allow_gaps:
        raise VisualReadError("incomplete_row")
    return Page(tuple(rows), tuple(positions), next(iter(totals), None),
                any(y > positions[-1] for y in misses) or height - positions[-1] < 2.5*statuses[-1].height,
                any(y <= positions[0] for y in misses), gaps)


def make_card(title):
    from adapters.boss_electron import parse_boss_published_job_card
    return parse_boss_published_job_card(
        [title, "开放中"], title_candidates=[title], read_metrics=False,
    )


def _management_rows(boxes, frame):
    """A full-window screenshot needs stronger evidence than a trusted /job/list iframe."""
    from adapters.boss_electron import _OPEN_JOB_FILTER_TAB_RE, _OTHER_JOB_FILTER_TABS
    items = [Box(re.sub(r"\s+", "", b["text"]), b["score"], *b["box"]) for b in boxes]
    if any(re.search(r"安全验证|人机验证|滑块验证|请完成验证|拖动滑块|扫码登录|重新登录|登录失效|登录已过期", b.text)
           for b in items):
        raise VisualReadError("blocked")

    w, h = frame["width"], frame["height"]
    filters = [b for b in items if b.score >= .90 and b.y < .36*h and _OPEN_JOB_FILTER_TAB_RE.fullmatch(b.text)
               and any(s.score >= .88 and s.text.startswith(_OTHER_JOB_FILTER_TABS)
                       and abs(s.y-b.y) < .75*b.height and abs(s.x-b.x) > b.height for s in items)]
    if len(filters) != 1:
        raise VisualReadError("management_unverified")
    tab = filters[0]
    # Only the selected 开放中 filter has the teal underline. Never click an
    # unverified text position to change the tab, or read a mixed-status list.
    x0, x1 = max(0, int(tab.left)), min(w, int(tab.right))
    selected = False
    for y in range(max(0, int(tab.bottom)), min(h, int(tab.bottom + 1.7*tab.height))):
        row = frame["bgra"][(y*w+x0)*4:(y*w+x1)*4]
        if x1-x0 > 12 and sum(row[i] > row[i+2]+50 and row[i+1] > row[i+2]+50
                              for i in range(0, len(row), 4)) >= .55*(x1-x0):
            selected = True
            break
    if not selected:
        raise VisualReadError("filter_unverified")
    # Discard navigation labels and other tabs before pairing titles and statuses.
    below = [b for b, item in zip(boxes, items) if item.y > tab.bottom + .5*tab.height]
    if not any(item.x > .5*w and item.y > tab.bottom and item.text.lstrip("·•.●") == "开放中"
               for item in items):
        raise VisualReadError("management_unverified")
    if count := re.search(r"\d+", tab.text):
        below.append(dict(text=f"共{count[0]}个职位", score=tab.score, box=[0, 0, 0, 0]))
    return below


def recognize(frame, *, allow_gaps=False, full_window=False):
    if not frame.get("ok"):
        raise VisualReadError("capture_failed")
    import numpy as np
    from resume_ocr import run_rapidocr_on_bgra
    w, h = frame["width"], frame["height"]
    # Suppress warm red 集/竞 badges, without stripping legitimate title suffixes.
    pixels = np.frombuffer(frame["bgra"], dtype=np.uint8).reshape(h, w, 4).copy()
    if not full_window:  # A full capture must retain any colored security warnings.
        pixels[pixels[:, :, 2].astype("int16") - pixels[:, :, 0] > 20, :3] = 255
    result = run_rapidocr_on_bgra(pixels.tobytes(), w, h)
    if not result.get("ok"):
        raise VisualReadError("ocr_unavailable")
    boxes = _management_rows(result["boxes"], frame) if full_window else result["boxes"]
    return parse_page(boxes, h, allow_gaps=allow_gaps)


def localized_change(before, after):
    """Only a small, confined repaint merits a second full-window OCR check."""
    import numpy as np
    w, h = before["width"], before["height"]
    if w != after["width"] or h != after["height"] or w <= 0 or h <= 0:
        return False
    if any(len(frame["bgra"]) != 4*w*h for frame in (before, after)):
        return False
    # Check every pixel, including the alpha channel. A small number of
    # changes scattered across an entire list may also indicate navigation.
    changed = (np.frombuffer(before["bgra"], dtype=np.uint32) !=
               np.frombuffer(after["bgra"], dtype=np.uint32)).reshape(h, w)
    if not 0 < np.count_nonzero(changed) <= w*h*.01:
        return False
    ys, xs = np.nonzero(changed)
    return (ys.max()-ys.min()+1) * (xs.max()-xs.min()+1) <= w*h*.10


def read_visual_jobs(snapshot, scroll, mark, *, progress=None):
    """Read each viewport once on the fast path, requiring overlap across pages."""
    scroll(120, 20)
    rows = []
    total = previous = None
    stationary = 0
    incomplete = False
    for page_no in range(1, 97 if progress else 17):
        page = snapshot()
        if progress is None and snapshot() != page:
            raise VisualReadError("unstable_page")
        mark("ocr_page", page=page_no, visible=len(page.rows), total=page.total, partial=page.partial)
        if not previous and page.cut_top and not progress:
            raise VisualReadError("incomplete_top")
        if progress and (page.gaps or (not previous and page.cut_top)):
            incomplete = True
        if page.total is not None:
            if total is not None and total != page.total:
                raise VisualReadError("count_changed")
            total = page.total
        overlap = 0
        if previous:
            for size in range(min(len(rows), len(page.rows)), 0, -1):
                if tuple(rows[-size:]) == page.rows[:size]:
                    overlap = size
                    break
            if not overlap:
                raise VisualReadError("no_overlap")
        rows.extend(page.rows[overlap:])
        if len(set(rows)) != len(rows):
            raise VisualReadError("duplicate_titles")
        if total is not None and len(rows) > total:
            raise VisualReadError("count_mismatch")
        stationary = stationary + 1 if page == previous else 0
        if progress:
            progress(list(rows), page_no, total)
        if total == len(rows):
            break
        if stationary >= 2:
            # With a cropped footer, require actual movement, overlap and a clear last row.
            if total is not None or page.partial or len(rows) == len(page.rows):
                raise VisualReadError("unverified_bottom")
            break
        previous = page
        scroll(-120, 2)
    else:
        raise VisualReadError("page_limit")
    if incomplete and total != len(rows):
        raise VisualReadError("incomplete_row")
    cards = [make_card(title) for title in rows]
    if len({card["title"] for card in cards}) != len(cards):
        raise VisualReadError("duplicate_titles")
    return cards, page_no
