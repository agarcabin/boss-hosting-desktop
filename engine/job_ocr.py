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
    rows: tuple[tuple[str, int, int, int], ...]
    positions: tuple[int, ...]
    total: int | None
    partial: bool
    cut_top: bool = False


def parse_page(boxes, height):
    """Match a title, three numeric columns, their labels and an open status by geometry."""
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
    statuses = [b for b in items if b.text.lstrip("·•.● ") == "开放中" and b.score >= .9]
    labels = [b for b in items if any(k in b.text for k in ("看过我", "沟通过", "感兴趣"))]
    for anchor in sorted((b for b in labels if "看过我" in b.text), key=lambda b: b.y):
        h = anchor.height
        # OCR may combine two or all three labels into one box.
        group = sorted([b for b in labels if abs(b.y - anchor.y) < .5*h], key=lambda b: b.x)
        label = re.sub(r"[\s·•‧.丨|]+", "", "".join(b.text for b in group))
        left, right = group[0].left, group[-1].right
        step = (right - left) / 3
        if label != "看过我沟通过感兴趣" or min(b.score for b in group) < .8 or step < 1.5*h:
            misses.append(anchor.y)
            continue
        digits = sorted([b for b in items if left <= b.x <= right and
                         .85*h < anchor.y - b.y < 2.9*h and re.fullmatch(r"[0-9]{1,7}", b.text)],
                        key=lambda b: b.x)
        if (len(digits) != 3 or max(b.y for b in digits) - min(b.y for b in digits) > .45*h
                or any(b.score < .9 or abs(b.x - left - (i + .5)*step) > .32*step
                       for i, b in enumerate(digits))):
            misses.append(anchor.y)
            continue
        y = digits[1].y
        status = [b for b in statuses if b.left > right and y - .6*h < b.y < anchor.y + .15*h]
        titles = [b for b in items if b.right < left and -.25*h < y - b.y < 1.45*h
                  and b.text not in ("集", "竞", "□", "☐")]
        if (len(status) != 1 or len(titles) != 1 or titles[0].score < .88
                or re.search(r"…|[.．]{2,}", titles[0].text)):
            misses.append(anchor.y)
            continue
        title = titles[0].text
        values = tuple(int(b.text) for b in digits)
        card = make_card(title, values)
        if not card or card["status"] != "active" or not card["metrics_complete"]:
            misses.append(anchor.y)
            continue
        rows.append((title, *values))
        positions.append(round(y))

    if len({r[0] for r in rows}) != len(rows):
        raise VisualReadError("duplicate_titles")
    if not rows:
        raise VisualReadError("no_complete_rows")
    # An unmatched label or status in the body can indicate a missing card.
    misses.extend(b.y for b in labels if not any(.6*b.height < b.y - y < 3.2*b.height for y in positions))
    misses.extend(b.y for b in statuses if b.y > positions[0] - b.height and
                  all(abs(b.y - y) > 1.6*b.height for y in positions))
    if any(positions[0] < y < positions[-1] for y in misses):
        raise VisualReadError("incomplete_row")
    return Page(tuple(rows), tuple(positions), next(iter(totals), None),
                any(y > positions[-1] for y in misses) or height - positions[-1] < 2.5*anchor.height,
                any(y <= positions[0] for y in misses))


def make_card(title, values):
    from adapters.boss_electron import parse_boss_published_job_card
    viewed, chatted, interested = values
    return parse_boss_published_job_card(
        [title, f"看过我 {viewed}", f"沟通过 {chatted}", f"感兴趣 {interested}", "开放中"],
        title_candidates=[title],
    )


def recognize(frame):
    if not frame.get("ok"):
        raise VisualReadError("capture_failed")
    import numpy as np
    from resume_ocr import run_rapidocr_on_bgra
    w, h = frame["width"], frame["height"]
    # Suppress warm red 集/竞 badges, without stripping legitimate title suffixes.
    pixels = np.frombuffer(frame["bgra"], dtype=np.uint8).reshape(h, w, 4).copy()
    pixels[pixels[:, :, 2].astype("int16") - pixels[:, :, 0] > 20, :3] = 255
    result = run_rapidocr_on_bgra(pixels.tobytes(), w, h)
    if not result.get("ok"):
        raise VisualReadError("ocr_unavailable")
    return parse_page(result["boxes"], h)


def read_visual_jobs(snapshot, scroll, mark):
    """Require two independent captures per viewport and continuous overlap between pages."""
    scroll(120, 20)
    rows = []
    total = previous = None
    stationary = 0
    for page_no in range(1, 17):
        try:
            page = snapshot()
        except VisualReadError as exc:
            if str(exc) != "no_complete_rows":
                raise
            page = snapshot()  # The filter can briefly show an empty list during reload.
        if snapshot() != page:
            raise VisualReadError("unstable_page")
        mark("ocr_page", page=page_no, visible=len(page.rows), total=page.total, partial=page.partial)
        if not previous and page.cut_top:
            raise VisualReadError("incomplete_top")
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
        if len({r[0] for r in rows}) != len(rows):
            raise VisualReadError("duplicate_titles")
        if total is not None and len(rows) > total:
            raise VisualReadError("count_mismatch")
        stationary = stationary + 1 if page == previous else 0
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
    cards = [make_card(title, values) for title, *values in rows]
    if len({card["title"] for card in cards}) != len(cards):
        raise VisualReadError("duplicate_titles")
    return cards, page_no
