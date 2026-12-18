from __future__ import annotations

import re

_CLOSING_HINT_RE = re.compile(
    r"(?:微信|加微|换微|联系方式|方便|合适吗|考虑吗|接受吗|有兴趣|发您|发给您|看看|了解一下|[？?]$)"
)


def _clean_clause_text(text: str) -> str:
    """Normalize whitespace and trim outer commas/periods while keeping ？/！ tone."""
    s = re.sub(r"[ \t]+", " ", str(text or "")).strip()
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
) -> list[str]:
    """Balance >max_segments clauses into <=max_segments well-proportioned bubbles via DP.

    - Never collapses <=max_segments inputs.
    - Avoids tiny opening bubbles followed by a huge final bubble.
    - Uses Chinese punctuation (`，` / `？` / `！`) when merging within a bubble, never bare spaces.
    - Prefers keeping a natural closing question/WeChat nudge cleanly in the final bubble.
    """
    max_k = max(1, int(max_segments))
    clauses: list[str] = []
    for raw in segments or ():
        text = _clean_clause_text(str(raw or ""))
        if text:
            clauses.append(text)
    if len(clauses) <= max_k:
        return clauses
    if max_k == 1:
        return [join_reply_clauses(clauses)]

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
    return [merged_cache[b] for b in bounds if merged_cache[b]]
