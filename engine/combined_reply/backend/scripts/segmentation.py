from __future__ import annotations

import re

_CLOSING_HINT_RE = re.compile(
    r"(?:微信|加微|加个微|加下微|换微|企微|[vV]信|[vVwW][xX]|联系方式|方便|合适吗|考虑吗|接受吗|有兴趣|发您|发给您|看看|了解一下|[？?]$)"
)

# Comprehensive single-turn WeChat / off-platform contact guidance detector.
# Covers colloquial variants such as "加个微", "加下微", "加一下微", "换个微",
# "企微", "v信", "加v", "加V", "vx", "wx" while excluding unrelated words like
# "微笑", "微博", "微软", "稍微".
WECHAT_INTENT_RE = re.compile(
    r"微信|微信号|企微|企业微信|绿泡泡|[vV]信|威信|薇信|"
    r"(?:加|换|留|发|给|走)(?:一下|个|下|我|我的|咱|咱们|你|您)?微(?![博软信度波笑妙粒])|"
    r"(?:加|换|留)(?:一下|个|下|我|我的)?[vV][xX]?|"
    r"(?<![A-Za-z0-9])[vVwW][xX](?![A-Za-z0-9])|"
    r"[vV]上(?:聊|联系|沟通|发)"
)

# Trailing promise clauses typically attached right after a WeChat nudge
# (e.g. "我把车间现场图和岗位详情单发您细聊确认") so dropping a duplicate 2nd WeChat
# clause does not leave an orphan tail behind.
_WECHAT_ATTACHMENT_TAIL_RE = re.compile(
    r"(?:车间(?:现场)?(?:图|照片|视频|实拍)|岗位(?:详情单|明细|说明|资料)|工厂环境|现场(?:实拍|视频|照片)).{0,16}(?:发您|发给您|更直观|细聊|看看|参考)|"
    r"^(?:我(?:这边)?(?:把|发)|发您|把.{0,12}(?:发您|发给您)|您(?:看着|先看看).{0,8}(?:直观|细聊)|细节.{0,6}细聊(?:确认)?)"
)

CONCERN_INTENT_RE = re.compile(
    r"顾虑|担心|犹豫|不放心|拿不准|不清楚|疑问|考虑哪|哪方面|卡在|介意|不合适|纠结"
)

_CONCRETE_JOB_FACT_RE = re.compile(
    r"\d+\s*[元块kK万千百]|白班|夜班|两班倒|长白班|站班|坐班|包吃|包住|管吃|管住|宿舍|餐补|食堂|"
    r"五险|社保|经验|小时|月薪|底薪|综合|计件|车间|机床|操作|普工|装配|质检|仓管|手机|噪音"
)


def _clean_clause_text(text: str) -> str:
    """Normalize whitespace and trim outer commas/periods while keeping ？/！ tone."""
    s = re.sub(r"[ \t]+", " ", str(text or "")).strip()
    # Replace bare spaces between Chinese characters with Chinese comma so colloquial
    # space-separated clauses ("方便的话加个微 我发车间现场图") never leak spaces or evade clause dedup.
    s = re.sub(r"(?<=[\u4e00-\u9fff]) +(?=[\u4e00-\u9fff])", "，", s)
    s = re.sub(r"[；;]", "，", s)
    s = re.sub(r"[,，]+", "，", s)
    s = s.strip("，, ")
    if not s:
        return ""
    # Normalize trailing ASCII ?/! to Chinese fullwidth ？/！ and keep them;
    # strip trailing declarative periods/commas/semicolons.
    if s.endswith("?"):
        s = s[:-1].rstrip("，,。；; ") + "？"
    elif s.endswith("!"):
        s = s[:-1].rstrip("，,。；; ") + "！"
    elif s.endswith(("？", "！")):
        tail = s[-1]
        s = s[:-1].rstrip("，,。；; ") + tail
    else:
        s = s.rstrip("。；;，, ")
    return s.strip()


# A delivery clause shares the preceding invitation's WeChat allowance.
# Match only a promise to reply, never an additional contact request.
_WECHAT_FOLLOWUP_RE = re.compile(
    r"(?:我)?(?:问(?:清楚|清|好|到消息|到|明白)|确认(?:好|清楚)?|核实(?:好)?|有消息|有结果|弄清楚)?"
    r"(?:了|后|以后|之后)?(?:我)?(?:就|再|会)?(?:直接|及时|马上|第一时间)?"
    r"(?:在|用|通过)?微信(?:上|里)?(?:再|就|直接|及时)?"
    r"(?:(?:跟|和|给)(?:您|你)(?:说|发|回|讲)|(?:回|回复|告诉|通知|发给|发)(?:您|你))"
    r"(?:一声|一下|消息|结果)?(?:哈|啊|哦|吧)?[！]?"
)


def _split_atomic_subclauses(text: str) -> list[str]:
    """Split a bubble into comma/sentence atomic sub-clauses while keeping ？/！."""
    cleaned = _clean_clause_text(text)
    if not cleaned:
        return []
    tokens = re.split(r"([。？！?!]+|[，,])", cleaned)
    atoms: list[str] = []
    idx = 0
    while idx < len(tokens):
        chunk = tokens[idx].strip("，,。；; ")
        delim = tokens[idx + 1] if (idx + 1) < len(tokens) else ""
        idx += 2
        if not chunk:
            continue
        if any(ch in delim for ch in ("？", "?")):
            chunk = f"{chunk}？"
        elif any(ch in delim for ch in ("！", "!")):
            chunk = f"{chunk}！"
        # Replying on WeChat after checking is part of the invitation, not another request.
        if (atoms and WECHAT_INTENT_RE.search(atoms[-1])
                and _WECHAT_FOLLOWUP_RE.fullmatch(chunk)):
            atoms[-1] += "，" + chunk
        else:
            atoms.append(chunk)
    return atoms


def deduplicate_reply_segments(
    segments: list[str] | tuple[str, ...],
    *,
    max_wechat: int = 1,
    dedup_concern: bool = False,
) -> list[str]:
    """Idempotently deduplicate WeChat nudges (at most ``max_wechat`` per turn) and repeated concern questions.

    Handles both multi-bubble duplicates (two separate bubbles asking to add WeChat)
    and intra-bubble duplicates (two WeChat clauses already merged into one bubble).
    """
    wechat_cap = max(0, int(max_wechat))
    cleaned_inputs = [_clean_clause_text(str(raw or "")) for raw in (segments or ())]
    cleaned_inputs = [s for s in cleaned_inputs if s]
    if not cleaned_inputs:
        return []

    # Step 1: If multiple bubbles both ask about candidate concerns, drop pure-generic duplicate concern bubbles
    # while keeping the one that carries concrete job specifics (or the first one if all are generic).
    if dedup_concern or len(cleaned_inputs) >= 2:
        concern_indices = [i for i, seg in enumerate(cleaned_inputs) if CONCERN_INTENT_RE.search(seg)]
        if len(concern_indices) >= 2 and (
            dedup_concern
            or sum(1 for i in concern_indices if "？" in cleaned_inputs[i] or "?" in cleaned_inputs[i]) >= 2
        ):
            specific_indices = [i for i in concern_indices if _CONCRETE_JOB_FACT_RE.search(cleaned_inputs[i])]
            keep_concern_idx = specific_indices[0] if specific_indices else concern_indices[0]
            filtered_concern: list[str] = []
            for idx, seg in enumerate(cleaned_inputs):
                if idx in concern_indices and idx != keep_concern_idx:
                    if not _CONCRETE_JOB_FACT_RE.search(seg):
                        # Pure duplicate concern inquiry bubble -> drop whole bubble
                        continue
                    # Mixed bubble: strip pure concern sub-clauses, keep concrete job facts
                    kept_atoms = [a for a in _split_atomic_subclauses(seg) if not CONCERN_INTENT_RE.search(a) or _CONCRETE_JOB_FACT_RE.search(a)]
                    rebuilt = join_reply_clauses(kept_atoms)
                    if rebuilt:
                        filtered_concern.append(rebuilt)
                    continue
                filtered_concern.append(seg)
            if filtered_concern:
                cleaned_inputs = filtered_concern

    # Step 2: Enforce at most `wechat_cap` WeChat-guidance nudge across the entire single-turn reply.
    wechat_seen = 0
    deduped: list[str] = []
    seen_norm: set[str] = set()
    for seg in cleaned_inputs:
        atoms = _split_atomic_subclauses(seg)
        wechat_atom_count = sum(1 for a in atoms if WECHAT_INTENT_RE.search(a))
        need_atom_filter = (wechat_atom_count >= 2) or (wechat_atom_count >= 1 and wechat_seen >= wechat_cap)

        if not need_atom_filter:
            if wechat_atom_count == 1:
                wechat_seen += 1
            out_seg = seg
        else:
            kept_atoms: list[str] = []
            dropping_wechat_tail = False
            for atom in atoms:
                if WECHAT_INTENT_RE.search(atom):
                    if wechat_seen < wechat_cap:
                        wechat_seen += 1
                        dropping_wechat_tail = False
                        kept_atoms.append(atom)
                    else:
                        dropping_wechat_tail = True
                    continue
                if dropping_wechat_tail and _WECHAT_ATTACHMENT_TAIL_RE.search(atom):
                    continue
                dropping_wechat_tail = False
                kept_atoms.append(atom)
            out_seg = join_reply_clauses(kept_atoms)

        out_seg = _clean_clause_text(out_seg)
        if not out_seg:
            continue
        norm_key = re.sub(r"[^\w\u4e00-\u9fff]", "", out_seg.lower())
        if norm_key and norm_key in seen_norm:
            continue
        if norm_key:
            seen_norm.add(norm_key)
        deduped.append(out_seg)

    return deduped


def _split_at_second_comma(sentence: str, ending_punct: str = "") -> list[str]:
    parts: list[str] = []
    start = 0
    comma_count = 0
    for match in re.finditer(r"[，,]", sentence):
        comma_count += 1
        if comma_count != 2:
            continue
        part = sentence[start : match.start()].strip().strip("，, ")
        if part:
            parts.append(part)
        start = match.end()
        comma_count = 0
    tail = sentence[start:].strip().strip("，, ")
    if tail:
        parts.append(tail)
    if parts and ending_punct in ("？", "！"):
        last = parts[-1].rstrip("。？！?!；;，, ")
        if last:
            parts[-1] = last + ending_punct
    return parts


def split_reply_text(text: str) -> list[str]:
    """Split reply text into natural chat clauses while preserving ？/！ tone.

    Periods, question/exclamation marks and line breaks separate clauses.
    Semicolons become commas, and the second comma inside a sentence starts
    a new clause. Question/exclamation marks are preserved so tone is kept
    when clauses are later merged into bubbles.
    """
    normalized = re.sub(r"[；;]", "，", str(text or ""))
    normalized = re.sub(r"[，,]", "，", normalized)
    parts: list[str] = []
    # Capture sentence-ending punctuation or line breaks so ？/！ is preserved
    tokens = re.split(r"([。？！?!]+|[\r\n]+)", normalized)
    idx = 0
    while idx < len(tokens):
        chunk = tokens[idx].strip()
        delim = tokens[idx + 1] if (idx + 1) < len(tokens) else ""
        idx += 2
        if not chunk:
            continue
        ending = ""
        if any(ch in delim for ch in ("？", "?")):
            ending = "？"
        elif any(ch in delim for ch in ("！", "!")):
            ending = "！"
        parts.extend(_split_at_second_comma(chunk, ending_punct=ending))

    cleaned: list[str] = []
    for part in parts:
        c = _clean_clause_text(part)
        if c:
            cleaned.append(c)
    return cleaned


def join_reply_clauses(clauses: list[str] | tuple[str, ...]) -> str:
    """Merge multiple clauses into one bubble using Chinese punctuation (never bare spaces)."""
    cleaned = [_clean_clause_text(c) for c in clauses if _clean_clause_text(c)]
    if not cleaned:
        return ""
    merged = cleaned[0]
    for nxt in cleaned[1:]:
        nxt_clean = nxt.lstrip("，,。；; ")
        if not nxt_clean:
            continue
        if merged.endswith(("？", "！")):
            merged = f"{merged}{nxt_clean}"
        elif merged.endswith(("?", "!")):
            tail = "？" if merged.endswith("?") else "！"
            merged = f"{merged[:-1]}{tail}{nxt_clean}"
        elif merged.endswith("，"):
            merged = f"{merged}{nxt_clean}"
        else:
            merged = f"{merged.rstrip('。；;，, ')}，{nxt_clean}"
    return merged


def balance_reply_segments(
    segments: list[str] | tuple[str, ...],
    *,
    max_segments: int = 3,
    max_wechat: int = 1,
    dedup_concern: bool = False,
) -> list[str]:
    """Balance >max_segments clauses into <=max_segments well-proportioned bubbles via DP.

    - Idempotently deduplicates duplicate WeChat nudges (at most ``max_wechat`` per turn)
      and repeated concern-inquiry bubbles both before and after merging.
    - Never collapses <=max_segments inputs.
    - Avoids tiny opening bubbles followed by a huge final bubble.
    - Uses Chinese punctuation (`，` / `？` / `！`) when merging within a bubble, never bare spaces.
    - Prefers keeping a natural closing question/WeChat nudge cleanly in the final bubble.
    """
    max_k = max(1, int(max_segments))
    clauses = deduplicate_reply_segments(
        segments or (),
        max_wechat=max_wechat,
        dedup_concern=dedup_concern,
    )
    if len(clauses) <= max_k:
        return clauses
    if max_k == 1:
        return deduplicate_reply_segments(
            [join_reply_clauses(clauses)],
            max_wechat=max_wechat,
            dedup_concern=dedup_concern,
        )

    n = len(clauses)
    merged_cache: dict[tuple[int, int], str] = {}
    for i in range(n):
        for j in range(i + 1, n + 1):
            merged_cache[(i, j)] = join_reply_clauses(clauses[i:j])

    total_len = len(merged_cache[(0, n)])
    # Choose target bubble count: aim for max_k (3) unless total text is ultra-short (<= 20 chars -> 2).
    target_k = 2 if (max_k >= 3 and total_len <= 20) else min(max_k, n)
    avg = total_len / float(target_k)

    def _segment_cost(i: int, j: int, group_idx: int) -> float:
        text = merged_cache[(i, j)]
        length = len(text)
        cost = (length - avg) ** 2
        # Penalize very lopsided tiny bubbles when total text is substantial
        if total_len >= 36 and length < max(6.0, avg * 0.35):
            cost += (avg * 0.6) ** 2
        # Penalize overly bloated bubbles (> 1.75x average)
        if length > avg * 1.75:
            cost += ((length - avg * 1.5) * 1.4) ** 2
        # Reward breaking right after a complete question/exclamation mark
        if j < n and clauses[j - 1].endswith(("？", "！")):
            cost -= (avg * 0.18) ** 2
        # Reward putting a closing question or WeChat-guidance clause cleanly in the final bubble
        if group_idx == target_k - 1 and _CLOSING_HINT_RE.search(text) and length >= 8:
            cost -= (avg * 0.16) ** 2
        return cost

    # DP[k][j] = (min_cost, prev_i) for partitioning clauses[0:j] into k segments
    inf = float("inf")
    dp: list[list[tuple[float, int]]] = [[(inf, -1)] * (n + 1) for _ in range(target_k + 1)]
    dp[0][0] = (0.0, 0)
    for k in range(1, target_k + 1):
        for j in range(k, n - (target_k - k) + 1):
            best_cost = inf
            best_i = -1
            for i in range(k - 1, j):
                prev_cost = dp[k - 1][i][0]
                if prev_cost == inf:
                    continue
                cand_cost = prev_cost + _segment_cost(i, j, k - 1)
                if cand_cost < best_cost:
                    best_cost = cand_cost
                    best_i = i
            dp[k][j] = (best_cost, best_i)

    bounds: list[tuple[int, int]] = []
    cur = n
    for k in range(target_k, 0, -1):
        prev_i = dp[k][cur][1]
        if prev_i < 0:
            # Defensive fallback (should never happen)
            return [merged_cache[(0, n)]]
        bounds.append((prev_i, cur))
        cur = prev_i
    bounds.reverse()
    merged_segments = [merged_cache[b] for b in bounds if merged_cache[b]]
    return deduplicate_reply_segments(
        merged_segments,
        max_wechat=max_wechat,
        dedup_concern=dedup_concern,
    )
