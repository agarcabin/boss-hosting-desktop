"""Parse BOSS electronic resumes locally into the telemetry v1 contract."""
from __future__ import annotations

from datetime import datetime
import json
import math
import re
import unicodedata
from typing import Any

REVIEW_CONFIDENCE = 0.55
_PROFILE_BYTES = 4096
_EDUCATION = r"博士研究生|硕士研究生|研究生|博士|硕士|本科|大专|专科|中专|中技|高中|职高|技校|初中|小学"
_ACTIVE = r"刚刚活跃|近期活跃|今日活跃|本周活跃|本月活跃|半年前活跃|近\d+[天周月]活跃|\d+\s*(?:分钟|小时|天|周|个月|月)前活跃|刚刚在线|当前在线|在线"
_MONTH = r"(?:19|20)\d\d(?:\s*[./年-]\s*(?:0?[1-9]|1[0-2])月?)?"
_PERIOD = re.compile(rf"(?<!\d){_MONTH}\s*(?:[-—–~～]+|至|到)\s*(?:{_MONTH}|至今|现在|目前)(?!\d)")
_DURATION = re.compile(r"(?:\d+\s*年(?:\s*\d+\s*个?月)?|\d+\s*个?月)")
_SALARY = re.compile(r"(?<![\d.])(?:\d+(?:\.\d+)?\s*[kK千万元]?\s*[-—~～至]\s*\d+(?:\.\d+)?\s*[kK千万元](?:\s*/\s*[月天时])?|\d+(?:\.\d+)?\s*[kK千万元](?:\s*/\s*[月天时])?|薪资面议|面议)")
_SECTIONS = {
    "intent": r"求职期望|期望职位|期望岗位|期望工作|求职意向|期望城市|期望薪资|意向职位",
    "advantage": r"个人优势|自我评价|个人简介",
    "work": r"工作经历|工作经验|实习经历|实习经验",
    "education": r"教育经历|教育背景|教育经验",
    "other": r"项目经历|资格证书|技能证书|职业技能|培训经历|作品展示|同事沟通进度|我的沟通进度",
}
_SECTION = re.compile(r"^(" + "|".join(_SECTIONS.values()) + r")(?:\s*[:：]\s*|\s+|$)(.*)$")
_NAME = re.compile(r"^(?:姓名\s*[:：]\s*)?([\u3400-\u9fff][\u3400-\u9fff*·]{0,9})(?=$|[\s|·,，/]|[男女](?=\s*\d))")
_LABELS = {
    "company": "公司|企业", "title": "职位|岗位|职务", "duration": "时长|任职时长",
    "summary": "工作内容|工作描述|职责|描述|内容|业绩", "school": "学校|院校",
    "major": "专业", "degree": "学历|学位", "period": "时间|时间段|在职时间|就读时间",
}
_FIELD = re.compile(r"(?<![\u3400-\u9fff])(" + "|".join(_LABELS.values()) + r")\s*[:：]\s*")
_SPACED_CJK = re.compile(r"(?<![\u3400-\u9fff])(?:[\u3400-\u9fff] ){2,}[\u3400-\u9fff](?![\u3400-\u9fff])")


def _text(value: Any) -> str:
    return value.strip().encode("utf-8", errors="replace").decode("utf-8") if isinstance(value, str) else ""


def _lines(values: Any) -> list[str]:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple)):
        return []
    return [_SPACED_CJK.sub(lambda match: match.group().replace(" ", ""), line)
            for value in values for raw in _text(value).splitlines()
            if (line := unicodedata.normalize("NFKC", raw).strip())]


def _match(pattern: str, value: str) -> str:
    found = re.search(pattern, value)
    return next((group.strip() for group in found.groups() if group), "") if found else ""


def _name(line: str) -> str:
    found = _NAME.match(line)
    if not found:
        return ""
    name = found.group(1)
    if re.fullmatch(r"电子简历|查看简历|在线简历|候选人|个人简历|牛人详情|打招呼|继续沟通|已打招呼|应届生|在线|性别|年龄|[男女]|" + _EDUCATION + "|" + _ACTIVE, name):
        return ""
    # Unlabeled OCR lines can also be job titles or organizations.
    return name if line.startswith(("姓名:", "姓名：")) or "*" in name or len(name) <= 4 else ""


_NAV_TOC_LABEL = re.compile(
    r"^(?:求职期望|期望职位|期望岗位|期望工作|求职意向|个人优势|自我评价|个人简介|"
    r"工作经历|工作经验|实习经历|教育经历|教育背景|项目经历|资格证书|技能证书|职业技能|牛人分析器)$"
)


def _strip_leading_toc_labels(lines: list[str]) -> list[str]:
    """Skip consecutive leading standalone canvas TOC jump labels before the candidate header."""
    prefix = 0
    while prefix < len(lines) and _NAV_TOC_LABEL.fullmatch(lines[prefix].strip()):
        prefix += 1
    if prefix >= 2 and prefix < len(lines):
        return lines[prefix:]
    return lines


def _split_sections(lines: list[str]) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {key: [] for key in ("top", *_SECTIONS)}
    current = "top"
    for line in _strip_leading_toc_labels(lines):
        found = _SECTION.match(line)
        if found:
            label, line = found.groups()
            if label == "工作经验" and _DURATION.fullmatch(line):
                sections["top"].append(f"{line}工作经验")
                continue
            current = next(key for key, labels in _SECTIONS.items() if label in labels.split("|"))
            if current == "intent" and line:
                line = f"{label}: {line}"
        if line:
            sections[current].append(line)
    return sections


def _intent(lines: list[str]) -> tuple[str, str, str]:
    position = city = salary = ""
    for line in (part for line in lines for part in re.split(r"\s+(?=(?:期望城市|工作地点|期望薪资)\s*:)", line)):
        salary_match = _SALARY.search(line)
        if salary_match and not salary:
            salary = re.sub(r"\s+", "", salary_match.group())
        if re.match(r"^(?:期望)?(?:城市|工作地点)\s*:", line):
            city = city or line.split(":", 1)[1].strip()
            continue
        if re.match(r"^(?:期望)?薪资\s*:", line):
            continue
        value = re.sub(r"^(?:求职期望|期望职位|期望岗位|期望工作|求职意向|意向职位|职位|岗位)\s*:\s*", "", line)
        value = _SALARY.sub("", value)
        parts = [part.strip() for part in re.split(r"[|·,;、]|\s+", value) if part.strip()]
        if len(parts) > 1:
            city = city or parts[1].removeprefix("城市:").removeprefix("期望城市:")
        if parts:
            if not position:
                position = parts[0]
            elif len(parts) == 1 and not city and parts[0] != position:
                city = parts[0]
    return position, city, salary


def _experience(lines: list[str], *, education: bool) -> list[dict[str, str]]:
    keys = ("school", "major", "degree", "period") if education else ("company", "title", "period", "duration", "summary")
    first, second = keys[:2]
    entries: list[dict[str, str]] = []
    row = dict.fromkeys(keys, "")
    date_first = False

    def finish() -> None:
        nonlocal row, date_first
        if row[first] or row["period"]:
            entries.append(row)
        row = dict.fromkeys(keys, "")
        date_first = False

    for line in lines:
        fields = list(_FIELD.finditer(line))
        if fields:
            for i, field in enumerate(fields):
                key = next(key for key, names in _LABELS.items() if field[1] in names.split("|"))
                if key not in row:
                    continue
                value = line[field.end():fields[i + 1].start() if i + 1 < len(fields) else len(line)].strip(" |;,")
                if key == first and row[first]:
                    finish()
                row[key] = value
            continue
        period = _PERIOD.search(line)
        org = re.match(r"^(.{2,64}?(?:有限公司|公司|工厂|集团|大学|学院|学校|职校|技校|中学))(?=$|[\s|·,:(\d])", line)
        if (period and row["period"]) or (org and row[first]):
            finish()
        if period:
            row["period"] = period.group()
            date_first = not row[first] and not line[:period.start()].strip()
            line = line[:period.start()] + " " + line[period.end():]
            if not education and (duration := _DURATION.fullmatch(line.strip(" ()|·,"))):
                row["duration"] = duration.group()
                continue
            if not education:
                found = re.search(r"\(\s*(" + _DURATION.pattern + r")\s*\)", line)
                if found:
                    row["duration"] = found[1]
                    line = line[:found.start()] + " " + line[found.end():]
        parts = [part for part in re.split(r"[|·,;\s]+", line.strip(" ()|·,")) if part]
        if education:
            for part in parts[:]:
                if re.fullmatch(_EDUCATION, part):
                    row["degree"] = part
                    parts.remove(part)
        if not row[first] and parts:
            row[first] = parts.pop(0)
        if not row[second] and parts and (len(parts[0]) <= 24 or date_first):
            row[second] = parts.pop(0)
        if not education and parts:
            row["summary"] = "\n".join(filter(None, (row["summary"], " ".join(parts))))
    finish()
    return entries[:12]


def _bounded(profile: dict[str, Any]) -> dict[str, Any]:
    """Fit a compact profile without dropping contract keys or splitting UTF-8."""
    def size() -> int:
        return len(json.dumps(profile, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    for key in ("work_experiences", "education_experiences", "hit_keywords", "deduct_keywords"):
        del profile[key][12:]
    del profile["coworker_progress"]["records"][12:]
    while (excess := size() - _PROFILE_BYTES) > 0:
        fields = [(profile, key) for key, value in profile.items() if isinstance(value, str)]
        fields.append((profile["coworker_progress"], "summary"))
        for row in (*profile["work_experiences"], *profile["education_experiences"], *profile["coworker_progress"]["records"]):
            fields.extend((row, key) for key in row if isinstance(row[key], str))
        container, key = max(fields, key=lambda field: len(field[0][field[1]].encode("utf-8")))
        raw = container[key].encode("utf-8")
        if len(raw) <= 64:
            lists = [profile[k] for k in ("work_experiences", "education_experiences", "hit_keywords", "deduct_keywords")]
            lists.append(profile["coworker_progress"]["records"])
            max(lists, key=len).pop()
        else:
            container[key] = raw[:max(64, len(raw) - excess)].decode("utf-8", errors="ignore")
    return profile


def parse_resume_profile(
    *, candidate_name: str = "", header_texts: Any = (), card_texts: Any = (), ocr_text: str = "",
    coworker_result: dict[str, Any] | None = None, hit_keywords: list[str] | None = None,
    deduct_keywords: list[str] | None = None, rule_score: float = 0, decision: str = "",
    decision_reason: str = "", captured_at: datetime,
) -> dict[str, Any]:
    raw_ocr = ocr_text.encode("utf-8", errors="replace").decode("utf-8") if isinstance(ocr_text, str) else ""
    coworker = coworker_result if isinstance(coworker_result, dict) else {}
    stamps = []
    records = coworker.get("records")
    if isinstance(records, list):
        for record in records[:12]:
            stamp = _text(record.get("greeting_at")) if isinstance(record, dict) else _text(record)
            if stamp:
                stamps.append({"greeting_at": stamp[:64]})
    if not stamps and (stamp := _text(coworker.get("first_greeting_at"))):
        stamps.append({"greeting_at": stamp[:64]})

    profile: dict[str, Any] = dict(
        schema_version=1, candidate_name="", gender="", age=None, work_years="", education="",
        active_status="", expected_position="", expected_city="", expected_salary="", personal_advantage="",
        work_experiences=[], education_experiences=[], coworker_progress={
            "summary": (_text(coworker.get("reason_zh")) or _text(coworker.get("reason")))[:256],
            "records": stamps,
        }, hit_keywords=[_text(word)[:64] for word in (hit_keywords or ())[:12] if _text(word)],
        deduct_keywords=[_text(word)[:64] for word in (deduct_keywords or ())[:12] if _text(word)],
        rule_score=rule_score if isinstance(rule_score, (int, float)) and math.isfinite(rule_score) else 0,
        decision=_text(decision)[:32], decision_reason=_text(decision_reason)[:512], ocr_text=raw_ocr[:4096],
        parse_confidence=0.0, captured_at=captured_at.isoformat(),
    )
    try:
        raw_lines = _strip_leading_toc_labels(_lines(raw_ocr))
        source = _split_sections(raw_lines)
        header = _split_sections(_lines(header_texts))
        card = _split_sections(_lines(card_texts))
        # Canvas resumes may interleave a left-sidebar section label (e.g. 工作经历) near the top;
        # keep the leading raw lines available for header demographics when source["top"] was truncated.
        source_top = source["top"][:10] if len(source["top"]) >= 3 else list(dict.fromkeys(source["top"] + raw_lines[:10]))[:10]
        top = " | ".join(header["top"] + source_top + card["top"][:10])
        age = _match(r"(?<!\d)(\d{2})\s*岁|年龄\s*:\s*(\d{2})", top)
        position, city, salary = _intent(source["intent"] + header["intent"] + card["intent"])
        profile.update(
            candidate_name=_text(candidate_name)[:64] or next((name for line in header["top"][:2] + source_top[:4] + card["top"][:2] if (name := _name(line))), ""),
            gender=_match(r"([男女])(?=\s*\d{2}\s*岁)|(?:性别\s*:\s*|(?<![\u3400-\u9fff]))([男女])(?=[^\u3400-\u9fff]|$)", top),
            age=int(age) if age else None,
            work_years=re.sub(r"\s+", "", _match(rf"(?<![\d.])(\d{{1,2}}\s*年(?:以上)?(?:\s*\d{{1,2}}\s*个?月)?)(?=\s*(?:工作|经验|[|·,;]|{_EDUCATION}|$))|(应届生|在校生)", top)),
            education=_match(f"({_EDUCATION})", top), active_status=_match(f"({_ACTIVE})", top),
            expected_position=position, expected_city=city, expected_salary=salary,
            personal_advantage="\n".join(source["advantage"] or header["advantage"] or card["advantage"]),
            work_experiences=_experience(source["work"], education=False),
            education_experiences=_experience(source["education"], education=True),
        )
        core = sum(bool(profile[key]) for key in ("candidate_name", "age", "work_years", "education"))
        supporting = sum(bool(profile[key]) for key in ("gender", "active_status", "expected_position", "personal_advantage", "work_experiences", "education_experiences"))
        characters = len(re.findall(r"[\u3400-\u9fffA-Za-z0-9]", raw_ocr))
        confidence = 0.15 * core + 0.04 * supporting + min(characters / 1250, 0.16)
        if characters < 24 or core < 3:
            confidence = min(confidence, REVIEW_CONFIDENCE - 0.01)
        profile["parse_confidence"] = round(min(confidence, 1.0), 2)
    except (AttributeError, TypeError, ValueError, UnicodeError):
        # An incomplete parse remains reportable and eligible for a review image.
        profile["parse_confidence"] = 0.0
    return _bounded(profile)
