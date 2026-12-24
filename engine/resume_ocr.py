"""Dual-engine local resume OCR: resident in-memory RapidOCR primary + Windows WinRT OCR fallback.

Design goals:
- RapidOCR consumes PrintWindow BGRA frames directly in memory (zero temp files,
  zero lossy compression, single warm ONNX session cached per process).
- Windows WinRT OCR (`engine/windows_ocr.ps1`) serves as an automatic fallback when
  RapidOCR is unavailable, fails, returns empty text, or yields insufficient/unanchored
  fields. Ephemeral PNG temp files for WinRT are deleted immediately after recognition.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from typing import Any, Callable

import llm_client
import powershell_host
from resume_image import encode_bgra_to_png
import state_paths
from windows_process import decode_output, hidden_options


_WINRT_CJK_GAP_RE = re.compile(
    r"(?<=[\u3400-\u9fff\u3000-\u303f\uff00-\uffef])[ \t]+(?=[\u3400-\u9fff\u3000-\u303f\uff00-\uffef])"
)
_WINRT_CJK_NUM_GAP_RE = re.compile(
    r"(?<=[\u3400-\u9fff])[ \t]+(?=\d)|(?<=\d)[ \t]+(?=[\u3400-\u9fff])"
)
_COMPACT_WS_RE = re.compile(r"\s+")

# BOSS <canvas id="resume"> sometimes draws a narrow left-side table-of-contents column
# beside the main resume body. Only strip these exact jump labels when they sit inside
# the narrow left margin AND real content exists to their right.
_LEFT_TOC_LABELS = frozenset({
    "基本资料",
    "个人优势",
    "求职期望",
    "期望职位",
    "工作经历",
    "项目经历",
    "教育经历",
    "资格证书",
    "牛人分析器",
})

_RAPIDOCR_LOCK = threading.Lock()
_RAPIDOCR_ENGINE: Any = None
_RAPIDOCR_ENGINE_NAME: str = ""
_RAPIDOCR_LOAD_ATTEMPTED: bool = False
_RAPIDOCR_LOAD_ERROR: str = ""
_RAPIDOCR_WARMUP_THREAD: threading.Thread | None = None


def normalize_winrt_ocr_text(raw: str) -> str:
    """Collapse spurious single-character CJK spaces injected by Windows WinRT zh-Hans OCR.

    Windows ``Windows.Media.Ocr.OcrEngine`` joins every CJK character with a space
    (e.g. ``"装 配 工 质 检"``), which breaks multi-character Chinese keyword matching
    unless collapsed per line while keeping newlines and Latin word spacing intact.
    """
    lines = []
    for line in str(raw or "").splitlines():
        s = _WINRT_CJK_GAP_RE.sub("", line)
        s = _WINRT_CJK_NUM_GAP_RE.sub("", s)
        lines.append(s.strip())
    return "\n".join(ln for ln in lines if ln)


def reset_rapidocr_engine_cache() -> None:
    """Clear the cached RapidOCR singleton (primarily for deterministic unit tests)."""
    global _RAPIDOCR_ENGINE, _RAPIDOCR_ENGINE_NAME, _RAPIDOCR_LOAD_ATTEMPTED, _RAPIDOCR_LOAD_ERROR, _RAPIDOCR_WARMUP_THREAD
    with _RAPIDOCR_LOCK:
        _RAPIDOCR_ENGINE = None
        _RAPIDOCR_ENGINE_NAME = ""
        _RAPIDOCR_LOAD_ATTEMPTED = False
        _RAPIDOCR_LOAD_ERROR = ""
        _RAPIDOCR_WARMUP_THREAD = None


def rapidocr_status() -> dict[str, Any]:
    """Return non-blocking status of the resident RapidOCR engine."""
    with _RAPIDOCR_LOCK:
        warming = bool(_RAPIDOCR_WARMUP_THREAD is not None and _RAPIDOCR_WARMUP_THREAD.is_alive())
        return {
            "ready": _RAPIDOCR_ENGINE is not None,
            "warming": warming,
            "attempted": _RAPIDOCR_LOAD_ATTEMPTED,
            "backend": _RAPIDOCR_ENGINE_NAME,
            "error": _RAPIDOCR_LOAD_ERROR,
        }


_INFERENCE_LOCK = threading.Lock()


def _prime_inference(engine: Any) -> None:
    """Warm detector and recognizer without touching a user's window or files."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    sample = Image.new("RGB", (960, 640), "white")
    font = ImageFont.truetype("msyh.ttc", 28)
    draw = ImageDraw.Draw(sample)
    for i, line in enumerate(("示例简历", "工作经历", "设备操作与生产记录", "教育经历")):
        draw.text((60, 60 + i * 90), line, font=font, fill="black")
    with _INFERENCE_LOCK:
        engine(np.array(sample))


def warmup_rapidocr_async(
    on_ready: Callable[[dict[str, Any]], None] | None = None,
) -> threading.Thread:
    """Pre-load and keep RapidOCR resident in memory as soon as the Sidecar boots.

    WinRT OCR is intentionally NOT warmed or kept alive in the background; it is only
    invoked on-demand as an emergency fallback if RapidOCR fails or returns incomplete text.
    """
    global _RAPIDOCR_WARMUP_THREAD
    with _RAPIDOCR_LOCK:
        if _RAPIDOCR_WARMUP_THREAD is not None and _RAPIDOCR_WARMUP_THREAD.is_alive():
            return _RAPIDOCR_WARMUP_THREAD

        def _worker() -> None:
            engine, _, _ = _load_rapidocr_engine()
            if callable(engine):
                try:
                    _prime_inference(engine)
                except Exception:
                    # Optional warmup must not disable a working OCR engine.
                    pass
            status = rapidocr_status()
            if callable(on_ready):
                try:
                    on_ready(status)
                except Exception:
                    pass

        thread = threading.Thread(target=_worker, name="rapidocr-resident-warmup", daemon=True)
        _RAPIDOCR_WARMUP_THREAD = thread
        thread.start()
        return thread


def _load_rapidocr_engine() -> tuple[Any | None, str, str]:
    """Lazily initialize and cache one RapidOCR ONNX engine for the current process."""
    global _RAPIDOCR_ENGINE, _RAPIDOCR_ENGINE_NAME, _RAPIDOCR_LOAD_ATTEMPTED, _RAPIDOCR_LOAD_ERROR
    with _RAPIDOCR_LOCK:
        if _RAPIDOCR_LOAD_ATTEMPTED:
            return _RAPIDOCR_ENGINE, _RAPIDOCR_ENGINE_NAME, _RAPIDOCR_LOAD_ERROR
        _RAPIDOCR_LOAD_ATTEMPTED = True
        errors: list[str] = []
        for module_name in ("rapidocr", "rapidocr_onnxruntime"):
            try:
                mod = __import__(module_name, fromlist=["RapidOCR"])
                cls = getattr(mod, "RapidOCR", None)
                if cls is None:
                    errors.append(f"{module_name}:missing_RapidOCR")
                    continue
                if module_name == "rapidocr_onnxruntime":
                    try:
                        _RAPIDOCR_ENGINE = cls(intra_op_num_threads=min(4, os.cpu_count() or 2),
                                                inter_op_num_threads=1)
                    except TypeError:
                        _RAPIDOCR_ENGINE = cls()
                else:
                    _RAPIDOCR_ENGINE = cls()
                _RAPIDOCR_ENGINE_NAME = module_name
                _RAPIDOCR_LOAD_ERROR = ""
                return _RAPIDOCR_ENGINE, _RAPIDOCR_ENGINE_NAME, ""
            except Exception as exc:
                errors.append(f"{module_name}:{type(exc).__name__}")
        _RAPIDOCR_ENGINE = None
        _RAPIDOCR_ENGINE_NAME = ""
        _RAPIDOCR_LOAD_ERROR = ";".join(errors) or "rapidocr_unavailable"
        return None, "", _RAPIDOCR_LOAD_ERROR


def is_rapidocr_available() -> bool:
    """Return True if a warm RapidOCR engine is loaded or loadable in this process."""
    engine, _, _ = _load_rapidocr_engine()
    return engine is not None


def _normalize_rapidocr_items(result: Any) -> list[tuple[tuple[float, float, float, float], str, float]]:
    """Extract normalized ``((left, top, right, bottom), text, score)`` tuples from RapidOCR output."""
    if isinstance(result, tuple) and result:
        result = result[0]
    raw_boxes: list[Any] = []
    raw_texts: list[str] = []
    raw_scores: list[float] = []
    if hasattr(result, "boxes") and hasattr(result, "txts"):
        raw_boxes = list(result.boxes) if result.boxes is not None else []
        raw_texts = [str(t) for t in (result.txts or [])]
        scores_attr = getattr(result, "scores", None)
        raw_scores = [float(s) for s in scores_attr] if scores_attr is not None else [1.0] * len(raw_texts)
    elif isinstance(result, list):
        for item in result:
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            raw_boxes.append(item[0])
            raw_texts.append(str(item[1]))
            raw_scores.append(float(item[2]) if len(item) >= 3 and item[2] is not None else 1.0)
    else:
        return []

    items: list[tuple[tuple[float, float, float, float], str, float]] = []
    for idx, text in enumerate(raw_texts):
        cleaned = str(text or "").strip()
        if not cleaned:
            continue
        score = float(raw_scores[idx]) if idx < len(raw_scores) else 1.0
        box = raw_boxes[idx] if idx < len(raw_boxes) else None
        bounds = _extract_box_bounds(box)
        items.append((bounds, cleaned, score))
    return items


def _extract_box_bounds(box: Any) -> tuple[float, float, float, float]:
    """Convert a 4-point polygon or 4-element rect into ``(left, top, right, bottom)``."""
    if box is None:
        return (0.0, 0.0, 0.0, 0.0)
    try:
        if hasattr(box, "tolist"):
            box = box.tolist()
        if isinstance(box, (list, tuple)) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
            x1, y1, x2, y2 = (float(v) for v in box)
            return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
        xs: list[float] = []
        ys: list[float] = []
        for pt in box:
            if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                xs.append(float(pt[0]))
                ys.append(float(pt[1]))
        if xs and ys:
            return (min(xs), min(ys), max(xs), max(ys))
    except Exception:
        pass
    return (0.0, 0.0, 0.0, 0.0)


def _filter_and_order_rapidocr_rows(
    items: list[tuple[tuple[float, float, float, float], str, float]],
    *,
    image_width: int,
) -> list[list[tuple[tuple[float, float, float, float], str, float]]]:
    """Filter left-margin TOC jump labels and group RapidOCR boxes into reading-order rows."""
    if not items:
        return []
    width = max(1.0, float(image_width))
    has_main_column = any(bounds[0] >= width * 0.18 for bounds, _, _ in items)
    filtered: list[tuple[tuple[float, float, float, float], str, float]] = []
    for bounds, text, score in items:
        left, top, right, bottom = bounds
        compact = _COMPACT_WS_RE.sub("", text)
        if (
            has_main_column
            and right > 0
            and right <= width * 0.16
            and compact in _LEFT_TOC_LABELS
        ):
            continue
        filtered.append((bounds, text, score))
    if not filtered:
        filtered = items

    # Sort primarily by vertical center, then left coordinate.
    def _sort_key(entry: tuple[tuple[float, float, float, float], str, float]) -> tuple[float, float]:
        left, top, _right, bottom = entry[0]
        return ((top + bottom) * 0.5, left)

    ordered = sorted(filtered, key=_sort_key)
    rows: list[list[tuple[tuple[float, float, float, float], str, float]]] = []
    for entry in ordered:
        left, top, _right, bottom = entry[0]
        cy = (top + bottom) * 0.5
        h = max(1.0, bottom - top)
        if not rows:
            rows.append([entry])
            continue
        prev_row = rows[-1]
        prev_cy = sum((e[0][1] + e[0][3]) * 0.5 for e in prev_row) / len(prev_row)
        prev_h = max(1.0, sum(max(1.0, e[0][3] - e[0][1]) for e in prev_row) / len(prev_row))
        same_line = (bottom > top and abs(cy - prev_cy) <= max(6.0, min(h, prev_h) * 0.55))
        if same_line:
            prev_row.append(entry)
        else:
            rows.append([entry])

    for row in rows:
        row.sort(key=lambda e: e[0][0])
    return rows


def assemble_rapidocr_lines(
    items: list[tuple[tuple[float, float, float, float], str, float]],
    *,
    image_width: int,
) -> list[str]:
    """Order RapidOCR boxes into reading-order lines and drop narrow left-margin TOC jump labels."""
    rows = _filter_and_order_rapidocr_rows(items, image_width=image_width)
    lines: list[str] = []
    for row in rows:
        joined = " ".join(e[1] for e in row if e[1]).strip()
        if joined:
            lines.append(joined)
    return lines


def assemble_rapidocr_boxes(
    items: list[tuple[tuple[float, float, float, float], str, float]],
    *,
    image_width: int,
) -> list[dict[str, Any]]:
    """Return reading-order RapidOCR text boxes (with TOC labels removed) for coordinate mapping."""
    rows = _filter_and_order_rapidocr_rows(items, image_width=image_width)
    boxes: list[dict[str, Any]] = []
    for row in rows:
        for bounds, text, score in row:
            cleaned = str(text or "").strip()
            if not cleaned:
                continue
            left, top, right, bottom = bounds
            boxes.append({
                "text": cleaned,
                "box": [round(float(left), 2), round(float(top), 2), round(float(right), 2), round(float(bottom), 2)],
                "score": round(float(score), 4),
            })
    return boxes


def _char_display_weight(ch: str) -> float:
    """Approximate relative horizontal advance width for proportional sub-box narrowing."""
    if not ch or ch.isspace():
        return 0.6
    code = ord(ch)
    if code <= 0x7F:
        return 1.0
    # CJK Unified Ideographs, CJK punctuation, Fullwidth Forms
    return 2.0


def _find_keyword_spans(source_text: str, keyword: str) -> list[tuple[int, int]]:
    """Find all case-insensitive spans of ``keyword`` inside ``source_text`` (tolerating OCR spaces)."""
    kw = str(keyword or "").strip()
    if not source_text or not kw:
        return []
    src_fold = source_text.casefold()
    kw_fold = kw.casefold()
    spans: list[tuple[int, int]] = []
    start = 0
    while True:
        idx = src_fold.find(kw_fold, start)
        if idx < 0:
            break
        spans.append((idx, idx + len(kw_fold)))
        start = idx + max(1, len(kw_fold))
    if spans:
        return spans

    # Fallback: collapse internal whitespace in both source and keyword to handle OCR spacing
    kw_compact = _COMPACT_WS_RE.sub("", kw_fold)
    if not kw_compact:
        return []
    compact_chars: list[str] = []
    index_map: list[int] = []
    for idx, ch in enumerate(src_fold):
        if ch.isspace():
            continue
        compact_chars.append(ch)
        index_map.append(idx)
    compact_src = "".join(compact_chars)
    c_start = 0
    while True:
        c_idx = compact_src.find(kw_compact, c_start)
        if c_idx < 0:
            break
        orig_start = index_map[c_idx]
        orig_end = index_map[c_idx + len(kw_compact) - 1] + 1
        spans.append((orig_start, orig_end))
        c_start = c_idx + max(1, len(kw_compact))
    return spans


def _extract_keyword_spec_list(
    score_detail: dict[str, Any] | None,
) -> list[tuple[str, str, int, str]]:
    """Resolve ``(keyword, kind, score_delta, label)`` entries from a rule scoring detail dict."""
    if not isinstance(score_detail, dict):
        return []

    specs: list[tuple[str, str, int, str]] = []
    raw_pos = score_detail.get("hits") if isinstance(score_detail.get("hits"), list) else []
    raw_neg = score_detail.get("negative_hits") if isinstance(score_detail.get("negative_hits"), list) else []

    # Resolve unique positive keywords preserving order
    pos_entries: list[tuple[str, int | None]] = []
    seen_pos: set[str] = set()
    for entry in raw_pos:
        if isinstance(entry, str):
            word = entry.strip()
            explicit_delta = None
        elif isinstance(entry, dict):
            word = str(entry.get("word") or entry.get("keyword") or entry.get("company") or "").strip()
            raw_d = entry.get("score_delta", entry.get("weight", entry.get("points")))
            explicit_delta = int(round(float(raw_d))) if isinstance(raw_d, (int, float)) else None
        else:
            continue
        if not word:
            continue
        key = word.casefold()
        if key in seen_pos:
            continue
        seen_pos.add(key)
        pos_entries.append((word, explicit_delta))

    score_before = score_detail.get("score_before_experience")
    base_pos_total = int(round(float(score_before))) if isinstance(score_before, (int, float)) else 0
    if base_pos_total <= 0 and isinstance(score_detail.get("score"), (int, float)):
        neg_pen = int(round(float(score_detail.get("negative_penalty") or 0)))
        base_pos_total = max(0, int(round(float(score_detail["score"]))) + neg_pen)

    pos_count = len(pos_entries)
    for idx, (word, explicit_delta) in enumerate(pos_entries):
        if explicit_delta is not None:
            delta = explicit_delta
        elif base_pos_total > 0 and pos_count > 0:
            if pos_count == 1:
                delta = base_pos_total
            elif base_pos_total >= 60:
                # Mirror hr_job.keyword_score: primary hit establishes qualifying base, extra unique hits +2
                primary = max(2, base_pos_total - 2 * (pos_count - 1))
                delta = primary if idx == 0 else 2
            else:
                delta = max(1, int(round(base_pos_total / pos_count)))
        else:
            delta = 10
        label = f"+{delta}" if delta > 0 else "命中"
        specs.append((word, "positive", delta, label))

    # Resolve unique negative / veto keywords preserving order
    is_vetoed = bool(score_detail.get("vetoed"))
    neg_entries: list[tuple[str, int | None, bool]] = []
    seen_neg: set[str] = set()
    for entry in raw_neg:
        if isinstance(entry, str):
            word = entry.strip()
            explicit_delta = None
            entry_veto = is_vetoed
        elif isinstance(entry, dict):
            word = str(entry.get("word") or entry.get("keyword") or entry.get("company") or "").strip()
            raw_d = entry.get("score_delta", entry.get("penalty", entry.get("weight")))
            explicit_delta = -abs(int(round(float(raw_d)))) if isinstance(raw_d, (int, float)) else None
            entry_veto = bool(entry.get("veto") or entry.get("kind") == "veto" or is_vetoed)
        else:
            continue
        if not word:
            continue
        key = word.casefold()
        if key in seen_neg:
            continue
        seen_neg.add(key)
        neg_entries.append((word, explicit_delta, entry_veto))

    neg_penalty_total = score_detail.get("negative_penalty")
    per_neg_default = (
        -max(1, int(round(float(neg_penalty_total) / len(neg_entries))))
        if isinstance(neg_penalty_total, (int, float)) and float(neg_penalty_total) > 0 and neg_entries
        else -10
    )
    for word, explicit_delta, entry_veto in neg_entries:
        if entry_veto:
            delta = explicit_delta if explicit_delta is not None else 0
            label = "否决"
        else:
            delta = explicit_delta if explicit_delta is not None else per_neg_default
            label = f"{delta}" if delta < 0 else "否决"
        specs.append((word, "negative", delta, label))

    return specs


def build_resume_highlights(
    *,
    ocr_boxes: list[dict[str, Any]] | None,
    image_width: int,
    image_height: int,
    score_detail: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Compute normalized ``resume_highlights`` coordinates from RapidOCR boxes and rule hits.

    Contract (version 1):
    ``{"version": 1, "image_width": W, "image_height": H, "items": [{keyword, kind, score_delta, label, source_text, x, y, w, h}]}``
    where ``x, y, w, h`` are normalized to ``[0.0, 1.0]`` and horizontally narrowed to the matched
    keyword's proportional character span inside its OCR text box.
    """
    if image_width <= 0 or image_height <= 0 or not ocr_boxes:
        return None

    img_w = float(image_width)
    img_h = float(image_height)
    specs = _extract_keyword_spec_list(score_detail)
    items: list[dict[str, Any]] = []
    seen_boxes: set[tuple[str, str, float, float]] = set()

    for box_entry in ocr_boxes:
        if not isinstance(box_entry, dict):
            continue
        source_text = str(box_entry.get("text") or "").strip()
        raw_box = box_entry.get("box")
        if not source_text or not isinstance(raw_box, (list, tuple)) or len(raw_box) < 4:
            continue
        left, top, right, bottom = _extract_box_bounds(raw_box)
        left = max(0.0, min(img_w, left))
        right = max(left, min(img_w, right))
        top = max(0.0, min(img_h, top))
        bottom = max(top, min(img_h, bottom))
        box_w = right - left
        box_h = bottom - top
        if box_w <= 0.0 or box_h <= 0.0:
            continue

        # Cumulative visual widths per character for proportional horizontal narrowing
        cum_widths: list[float] = [0.0]
        for ch in source_text:
            cum_widths.append(cum_widths[-1] + _char_display_weight(ch))
        total_w = cum_widths[-1] if cum_widths[-1] > 0 else float(len(source_text))

        for keyword, kind, score_delta, label in specs:
            spans = _find_keyword_spans(source_text, keyword)
            for s_idx, e_idx in spans:
                s_clamped = max(0, min(len(source_text), s_idx))
                e_clamped = max(s_clamped + 1, min(len(source_text), e_idx))
                frac_start = cum_widths[s_clamped] / total_w
                frac_end = cum_widths[e_clamped] / total_w
                sub_left = left + box_w * frac_start
                sub_right = left + box_w * frac_end
                # Slight horizontal padding clamped to original OCR box bounds
                pad = min(3.0, box_w * 0.008)
                sub_left = max(left, sub_left - pad)
                sub_right = min(right, sub_right + pad)

                nx = round(max(0.0, min(1.0, sub_left / img_w)), 4)
                ny = round(max(0.0, min(1.0, top / img_h)), 4)
                nw = round(max(0.0, min(1.0 - nx, (sub_right - sub_left) / img_w)), 4)
                nh = round(max(0.0, min(1.0 - ny, box_h / img_h)), 4)
                if nw <= 0.0 or nh <= 0.0:
                    continue
                dedup_key = (keyword.casefold(), kind, round(nx, 3), round(ny, 3))
                if dedup_key in seen_boxes:
                    continue
                seen_boxes.add(dedup_key)
                items.append({
                    "keyword": keyword,
                    "kind": kind,
                    "score_delta": int(score_delta),
                    "label": str(label),
                    "source_text": llm_client.redact_pii(source_text)[:200],
                    "x": nx,
                    "y": ny,
                    "w": nw,
                    "h": nh,
                })

    items.sort(key=lambda it: (it["y"], it["x"], it["keyword"]))
    return {
        "version": 1,
        "image_width": int(image_width),
        "image_height": int(image_height),
        "items": items,
    }


def run_rapidocr_on_bgra(
    bgra: bytes,
    width: int,
    height: int,
    *,
    engine: Any = None,
) -> dict[str, Any]:
    """Run resident in-memory RapidOCR directly on a top-down 32-bit BGRA buffer (0 temp files)."""
    if width <= 0 or height <= 0 or len(bgra) < width * height * 4:
        raise ValueError("invalid_bgra_buffer")

    active_engine = engine
    engine_name = "rapidocr_injected" if engine is not None else ""
    if active_engine is None:
        active_engine, engine_name, load_err = _load_rapidocr_engine()
        if active_engine is None:
            return {
                "ok": False,
                "engine": "rapidocr",
                "reason": f"rapidocr_unavailable:{load_err}",
                "text": "",
                "raw_text": "",
                "line_count": 0,
            }

    import numpy as np

    # Top-down 32-bit BGRA slices directly to 3-channel BGR expected by OpenCV/RapidOCR.
    frame = np.frombuffer(bgra, dtype=np.uint8, count=width * height * 4).reshape((height, width, 4))
    bgr = np.ascontiguousarray(frame[:, :, :3])
    with _INFERENCE_LOCK:
        raw_result = active_engine(bgr)
    items = _normalize_rapidocr_items(raw_result)
    lines = assemble_rapidocr_lines(items, image_width=width)
    boxes = assemble_rapidocr_boxes(items, image_width=width)
    raw_text = "\n".join(lines)
    text = raw_text.strip()
    if not text:
        return {
            "ok": False,
            "engine": "rapidocr",
            "backend": engine_name,
            "reason": "rapidocr_empty_text",
            "text": "",
            "raw_text": raw_text,
            "line_count": 0,
            "boxes": [],
            "image_width": int(width),
            "image_height": int(height),
        }
    scores = [score for _, _, score in items if score > 0]
    avg_score = round(sum(scores) / len(scores), 4) if scores else 1.0
    return {
        "ok": True,
        "engine": "rapidocr",
        "backend": engine_name,
        "text": text,
        "raw_text": raw_text,
        "line_count": len(lines),
        "avg_score": avg_score,
        "boxes": boxes,
        "image_width": int(width),
        "image_height": int(height),
    }


def run_windows_ocr_on_bgra(
    bgra: bytes,
    width: int,
    height: int,
    *,
    language: str = "zh-Hans-CN",
    timeout_seconds: float = 25.0,
) -> dict[str, Any]:
    """Run local Windows WinRT OCR via ``engine/windows_ocr.ps1`` with ephemeral cleanup (0 retained images)."""
    png_bytes = encode_bgra_to_png(bgra, width, height)
    script = Path(__file__).resolve().with_name("windows_ocr.ps1")
    if not script.is_file():
        raise FileNotFoundError(f"windows_ocr_script_missing:{script}")

    cache = state_paths.resume_capture_cache_dir()
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="boss-ocr-", dir=cache, ignore_cleanup_errors=True) as tmp_dir:
        tmp_img = Path(tmp_dir) / "resume-crop.png"
        tmp_img.write_bytes(png_bytes)
        cmd = powershell_host.winrt_command(script, "-ImagePath", str(tmp_img), "-Language", language)
        try:
            proc = subprocess.run(
                cmd,
                check=True,
                capture_output=True,
                timeout=timeout_seconds,
                env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
                **hidden_options(),
            )
        except subprocess.CalledProcessError as exc:
            err_tail = decode_output(exc.stderr).strip().splitlines()
            detail = llm_client.redact_pii(err_tail[-1])[:120] if err_tail else f"rc={exc.returncode}"
            raise RuntimeError(f"windows_ocr_failed:{detail}") from exc
        stdout = decode_output(proc.stdout).strip()
        if not stdout:
            raise ValueError("windows_ocr_empty_stdout")
        # Tolerate leading non-JSON lines if host printed banner
        start = stdout.find("{")
        payload = json.loads(stdout[start:] if start >= 0 else stdout)
        if not isinstance(payload, dict) or payload.get("state") != "ok":
            raise ValueError("windows_ocr_invalid_payload")
        raw_text = str(payload.get("text") or "")
        return {
            "ok": True,
            "engine": "winrt",
            "text": normalize_winrt_ocr_text(raw_text),
            "raw_text": raw_text,
            "line_count": int(payload.get("lineCount") or 0),
            "language": str(payload.get("language") or language),
        }


def run_dual_ocr_on_bgra(
    bgra: bytes,
    width: int,
    height: int,
    *,
    rapidocr_fn: Callable[[bytes, int, int], dict[str, Any]] | None = None,
    winrt_fn: Callable[[bytes, int, int], dict[str, Any]] | None = None,
    language: str = "zh-Hans-CN",
    timeout_seconds: float = 25.0,
) -> dict[str, Any]:
    """Run resident RapidOCR in memory first, automatically falling back to Windows WinRT OCR."""
    primary = rapidocr_fn or run_rapidocr_on_bgra
    fallback = winrt_fn or (
        lambda b, w, h: run_windows_ocr_on_bgra(
            b, w, h, language=language, timeout_seconds=timeout_seconds,
        )
    )
    primary_error = ""
    try:
        res = primary(bgra, width, height)
        if isinstance(res, dict) and res.get("ok") and str(res.get("text") or "").strip():
            out = dict(res)
            out.setdefault("engine", "rapidocr")
            out["fallback_available"] = True
            return out
        if isinstance(res, dict):
            primary_error = str(res.get("reason") or "rapidocr_empty_text")
        elif isinstance(res, str) and res.strip():
            return {
                "ok": True,
                "engine": "rapidocr",
                "text": normalize_winrt_ocr_text(res),
                "raw_text": res,
                "line_count": len(res.splitlines()),
                "fallback_available": True,
            }
        else:
            primary_error = "rapidocr_empty_text"
    except Exception as exc:
        primary_error = f"rapidocr_exception:{type(exc).__name__}"

    winrt_res = fallback(bgra, width, height)
    if isinstance(winrt_res, dict):
        out = dict(winrt_res)
        out.setdefault("engine", "winrt")
        out["fallback_used"] = True
        out["fallback_available"] = False
        if primary_error:
            out["primary_error"] = primary_error
        return out
    text = str(winrt_res or "")
    return {
        "ok": bool(text.strip()),
        "engine": "winrt",
        "text": normalize_winrt_ocr_text(text) if text.strip() else "",
        "raw_text": text,
        "line_count": len(text.splitlines()) if text.strip() else 0,
        "fallback_used": True,
        "fallback_available": False,
        "primary_error": primary_error,
    }
