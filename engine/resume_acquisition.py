"""Local resume coverage and content-free attempt accounting."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import re
import unicodedata

import resume_parser


FIELDS = (
    "age", "work_years", "education", "expected_position", "expected_city",
    "expected_salary", "personal_advantage", "work_experiences", "education_experiences",
)
_FOOTER = re.compile(
    r"^(?:牛人分析器(?:\s*.*)?|为妥善保护.{0,48}隐私.*|为妥善保护牛人在.*|"
    r"为.{0,6}保护.{0,12}(?:简历|隐私).*|未经.{0,16}(?:书面|允许).*|隐私声明)$"
)
_EMPTY = re.compile(r"^(?:暂无.*|无|未填写|未提供|未知|--+)$")
_CJK_SPACE_RE = re.compile(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])")


def _compact_cjk(value: str) -> str:
    return _CJK_SPACE_RE.sub("", unicodedata.normalize("NFKC", value)).strip()


def body_lines(text: str) -> tuple[list[str], bool]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    total = len(lines)
    end = None
    for i, line in enumerate(lines):
        compact = _compact_cjk(line)
        if not _FOOTER.fullmatch(compact):
            continue
        # Real BOSS canvas may display a top/left TOC jump label "牛人分析器" in the first few lines
        # before the candidate's header and body; never mistake a leading TOC label for the footer.
        if compact == "牛人分析器" and i < 4 and (total - i) > 4:
            continue
        end = i
        break
    return lines[:end], end is not None


def merge_pages(previous: list[str], current: list[str]) -> list[str] | None:
    """Require visible text continuity before attaching another viewport."""
    for size in range(min(len(previous), len(current)), 1, -1):
        if previous[-size:] == current[:size] and size < len(current):
            return previous + current[size:]
    return None


@dataclass
class Evidence:
    status: str
    stage: str | None = None
    reason: str = ""
    fields: dict[str, str] = field(default_factory=dict)
    text: str = ""
    capture_frame: tuple[bytes, int, int] | None = field(default=None, repr=False, compare=False)
    ocr_boxes: list[dict] = field(default_factory=list, repr=False, compare=False)
    ocr_image_size: tuple[int, int] | None = field(default=None, repr=False, compare=False)


def inspect_text(
    text: str,
    source: str,
    *,
    covered: bool,
    candidate_name: str,
    canvas_only: bool = False,
) -> Evidence:
    """Coverage and meaningful section values are both required for scoring."""
    lines, _ = body_lines(text)
    text = "\n".join(lines)
    normalized = resume_parser._lines(lines)
    sections = resume_parser._split_sections(normalized)
    profile = resume_parser.parse_resume_profile(ocr_text=text, captured_at=datetime.now(timezone.utc))
    fields = {key: source for key in FIELDS if profile[key] and not (
        isinstance(profile[key], str) and _EMPTY.fullmatch(profile[key].strip())
    )}
    # Parser fallbacks can construct an experience from a lone line. Require actual entries.
    for key, organization in (("work_experiences", "company"), ("education_experiences", "school")):
        if not any(item.get(organization) and not _EMPTY.fullmatch(item[organization])
                   for item in profile[key]):
            fields.pop(key, None)
    body_fields = set(fields).intersection((
        "expected_position", "personal_advantage", "work_experiences", "education_experiences",
    ))
    compact_candidate = re.sub(r"\s+", "", candidate_name or "")
    header_window = sections["top"][:5]
    if canvas_only and len(header_window) < 5:
        header_window = list(dict.fromkeys([*header_window, *normalized[:10]]))
    has_header = bool(compact_candidate and any(
        line == candidate_name
        or resume_parser._name(line) == candidate_name
        or _compact_cjk(line).startswith(compact_candidate)
        or (canvas_only and compact_candidate in _compact_cjk(line))
        for line in header_window
    ))
    declared = {match[1] for line in normalized if (match := resume_parser._SECTION.match(line))}
    empty_declared = any(
        not sections[key] and declared.intersection(resume_parser._SECTIONS[key].split("|"))
        for key in ("advantage", "work", "education")
    )
    if covered and has_header and len(body_fields) >= 2 and not empty_declared:
        return Evidence("complete", fields=fields, text=text)
    if canvas_only and fields:
        # Real BOSS <canvas id="resume"> renders without UIA ScrollPattern and may interleave
        # left-sidebar section labels (e.g. 教育经历/资格证书) or clip the bottom privacy footer
        # on taller resumes. Accept once OCR verified the candidate identity and extracted
        # substantive structured resume text + fields.
        text_chars = len(re.findall(r"[\u4e00-\u9fa5A-Za-z0-9]", text))
        if text_chars >= 40 and (has_header or not compact_candidate) and (covered or body_fields or len(fields) >= 2):
            return Evidence("complete", fields=fields, text=text)
    if fields:
        return Evidence("partial", "parse", "resume_coverage_or_fields_insufficient", fields, text)
    return Evidence("failed", "parse", "resume_fields_unreadable")


def _ensure_attempt_table(db) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS resume_attempts (
        attempt_id TEXT PRIMARY KEY, retry_group_id TEXT NOT NULL, status TEXT NOT NULL,
        error_stage TEXT, reason TEXT NOT NULL, field_sources TEXT NOT NULL
    )""")


def record_attempt(db, *, attempt_id: str, retry_group_id: str, evidence: Evidence) -> None:
    """Store only opaque identifiers, status codes and field/source labels."""
    _ensure_attempt_table(db)
    db.execute("INSERT OR IGNORE INTO resume_attempts VALUES (?, ?, ?, ?, ?, ?)", (
        attempt_id, retry_group_id, evidence.status, evidence.stage, evidence.reason,
        json.dumps(evidence.fields, sort_keys=True),
    ))


def attempt_counts(db, *, by_retry_group: bool = False) -> dict[str, int]:
    _ensure_attempt_table(db)
    counts = dict.fromkeys(("complete", "partial", "failed", "unknown"), 0)
    statuses = db.execute("SELECT retry_group_id, status FROM resume_attempts ORDER BY rowid")
    if by_retry_group:
        statuses = dict(statuses).items()  # outcome of the latest distinct attempt
    for _, status in statuses:
        counts[status] += 1
    return counts
