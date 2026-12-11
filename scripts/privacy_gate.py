#!/usr/bin/env python3
"""Repository-wide privacy & secret leak gate for Boss Hosting Desktop.

Scans all git-tracked files (or all files in a target directory for tests)
and asserts ZERO hits for:
- Forbidden files: cloud-client.json, *.dpapi, *.sqlite3*, *.db, profiles/*,
  .env*, private key files (*.pem, *.key, id_rsa, id_ed25519).
- API keys & tokens: rag_*, sk-*, ghp_*, gho_*, github_pat_*.
- Internal domains (e.g. remote console private hostnames).
- Private keys (PEM headers).
- Non-loopback / non-documentation server IPv4 addresses.
- Candidate PII (Chinese mobile numbers, 18-digit ID numbers, non-example emails).
- Real customer company names (configurable denylist + real-company heuristic).
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Iterable

# Construct sensitive literals via fragments so this scanner file never self-matches.
_FORBIDDEN_BASENAMES = frozenset({
    "cloud-" + "client.json",
    "issuer." + "dpapi",
    "secrets." + "dpapi",
    ".env",
    "id_rsa",
    "id_ed25519",
})

_FORBIDDEN_SUFFIXES = (
    "." + "dpapi",
    "." + "sqlite3",
    "." + "sqlite3-wal",
    "." + "sqlite3-shm",
    "." + "db",
    "." + "pem",
    "." + "key",
)

_FORBIDDEN_PREFIX_DIRS = (
    "profiles/",
)

_BINARY_SKIP_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".bmp",
    ".zip", ".7z", ".gz", ".tar", ".whl", ".exe", ".dll", ".pyd", ".so",
    ".onnx", ".woff", ".woff2", ".ttf", ".otf", ".pdf",
})

_INTERNAL_DOMAIN = "new." + "jiebo" + ".vip"
# Narrow, boss-approved allowlist for ONLY the public HTTPS /platform entry point.
# All other paths (/console, /rag, /dashboard), bare domain, HTTP, and IPs remain strictly blocked.
_APPROVED_PUBLIC_PLATFORM_URL_RE = re.compile(
    r"https://" + re.escape(_INTERNAL_DOMAIN) + r"/platform(?:/(?:api/v1/[A-Za-z0-9_/-]+)?)?(?=$|[\s'\"`)\]},;><])",
    re.I,
)

_CONTENT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("rag_api_key", re.compile(r"\b" + "rag" + r"_(?!(?:[a-z]+_)+[a-z]+\b)[A-Za-z0-9_-]{16,}\b")),
    ("openai_or_llm_key", re.compile(r"\b" + "sk" + r"-[A-Za-z0-9_-]{16,}\b")),
    ("github_pat_classic", re.compile(r"\b" + "ghp" + r"_[A-Za-z0-9]{20,}\b")),
    ("github_oauth_token", re.compile(r"\b" + "gho" + r"_[A-Za-z0-9]{20,}\b")),
    ("github_fine_grained_pat", re.compile(r"\b" + "github_" + r"pat_[A-Za-z0-9_]{20,}\b")),
    ("internal_domain", re.compile(re.escape(_INTERNAL_DOMAIN), re.I)),
    (
        "private_key_pem",
        re.compile(r"-----BEGIN " + r"(?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"),
    ),
    (
        "cn_mobile_pii",
        re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    ),
    (
        "cn_id_card_pii",
        re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"),
    ),
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_RETINA_ASSET_SUFFIX_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?x)\.(?:png|jpe?g|webp|gif|svg|ico|bmp|avif)$",
    re.I,
)
_ALLOWED_EMAIL_DOMAINS = frozenset({
    "example.com",
    "example.org",
    "example.net",
    "example.test",
    "test.local",
    "localhost",
    "users.noreply.github.com",
})

_IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})(?![\d.])")
_VERSION_CONTEXT_RE = re.compile(
    r"(?:version|v\d|chromium|electron|python|node|webview|edge|comtypes|boss-zhipin|fileversion|productversion)",
    re.I,
)
_SAFE_IPV4_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("192.0.2.0/24"),     # RFC 5737 TEST-NET-1
    ipaddress.ip_network("198.51.100.0/24"),  # RFC 5737 TEST-NET-2
    ipaddress.ip_network("203.0.113.0/24"),   # RFC 5737 TEST-NET-3
    ipaddress.ip_network("255.255.255.0/24"),
)

_COMPANY_RE = re.compile(r"([\u4e00-\u9fa5A-Za-z0-9]{2,20}(?:有限责任公司|股份有限公司|有限公司))")
_GENERIC_COMPANY_SUFFIXES = frozenset({"有限责任公司", "股份有限公司", "集团有限公司", "有限公司"})
_ALLOWED_COMPANY_PREFIXES = (
    "示例", "测试", "样例", "模板", "某", "目标", "客户", "甲", "乙", "丙", "演示", "虚拟", "标准", "公司",
)


@dataclass(frozen=True)
class Finding:
    path: str
    rule: str
    line: int
    snippet: str

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "rule": self.rule,
            "line": self.line,
            "snippet": self.snippet,
        }


def _is_valid_cn_id_checksum(code: str) -> bool:
    if len(code) != 18:
        return False
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    check_map = "10X98765432"
    try:
        total = sum(int(code[i]) * weights[i] for i in range(17))
    except ValueError:
        return False
    return check_map[total % 11] == code[17].upper()


def _is_approved_public_platform_match(line: str, start: int, end: int) -> bool:
    for allowed in _APPROVED_PUBLIC_PLATFORM_URL_RE.finditer(line):
        if allowed.start() <= start and end <= allowed.end():
            return True
    return False


def _is_suspicious_server_ip(candidate: str, line_text: str) -> bool:
    try:
        ip = ipaddress.ip_address(candidate)
    except ValueError:
        return False
    if any(ip in net for net in _SAFE_IPV4_NETWORKS):
        return False
    # Ignore obvious software version strings (e.g. 1.7.5.1078 fails ip_address anyway; 1.2.3.4 in version lines)
    if _VERSION_CONTEXT_RE.search(line_text):
        return False
    # Ignore low-octet semantic version quads like 1.0.0.1, 2.0.0.0
    if int(candidate.split(".")[0]) < 10:
        return False
    return True


def _is_real_customer_company(match_text: str, extra_denylist: Iterable[str]) -> bool:
    for denied in extra_denylist:
        if denied and denied in match_text:
            return True
    if match_text in _GENERIC_COMPANY_SUFFIXES:
        return False
    for prefix in _ALLOWED_COMPANY_PREFIXES:
        if match_text.startswith(prefix):
            return False
    # Allow generic phrases like "某科技有限公司", "XX有限公司"
    if match_text.startswith(("XX", "xx", "A", "B", "C")):
        return False
    return True


def list_tracked_files(repo_root: Path) -> list[Path]:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", "-z"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git_ls_files_failed:{result.stderr.decode('utf-8', errors='replace')}")
    paths: list[Path] = []
    for raw in result.stdout.split(b"\x00"):
        if not raw:
            continue
        rel = raw.decode("utf-8", errors="surrogateescape")
        full = repo_root / rel
        if full.is_file():
            paths.append(full)
    return paths


def list_all_files(root: Path) -> list[Path]:
    paths: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", ".pytest_cache", "node_modules")]
        for name in filenames:
            paths.append(Path(dirpath) / name)
    return paths


def _check_path(rel_posix: str) -> list[Finding]:
    findings: list[Finding] = []
    lower_rel = rel_posix.lower()
    base = Path(rel_posix).name.lower()
    if base in _FORBIDDEN_BASENAMES or base.startswith(".env."):
        findings.append(Finding(rel_posix, "forbidden_filename", 0, base))
    for suffix in _FORBIDDEN_SUFFIXES:
        if base.endswith(suffix):
            findings.append(Finding(rel_posix, "forbidden_file_extension", 0, base))
            break
    for prefix in _FORBIDDEN_PREFIX_DIRS:
        if lower_rel.startswith(prefix):
            findings.append(Finding(rel_posix, "forbidden_directory", 0, rel_posix))
            break
    return findings


def scan_file(
    file_path: Path,
    repo_root: Path,
    *,
    extra_denylist: tuple[str, ...] = (),
) -> list[Finding]:
    rel_posix = file_path.relative_to(repo_root).as_posix()
    findings = _check_path(rel_posix)

    if file_path.suffix.lower() in _BINARY_SKIP_SUFFIXES:
        return findings
    # Skip vendored third-party comtypes generated type libraries for content PII/IP heuristics
    is_vendored = rel_posix.startswith("engine/_vendor/")

    try:
        raw = file_path.read_bytes()
    except OSError:
        return findings
    if b"\x00" in raw[:4096]:
        return findings

    text = raw.decode("utf-8", errors="replace")
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule_name, regex in _CONTENT_RULES:
            for m in regex.finditer(line):
                val = m.group(0)
                if rule_name == "internal_domain" and _is_approved_public_platform_match(line, m.start(), m.end()):
                    continue
                if rule_name == "cn_id_card_pii" and not _is_valid_cn_id_checksum(val):
                    continue
                if rule_name == "cn_mobile_pii" and is_vendored:
                    continue
                redacted = val[:6] + "***" if len(val) > 8 else val
                findings.append(Finding(rel_posix, rule_name, lineno, redacted))

        if not is_vendored:
            for m in _EMAIL_RE.finditer(line):
                domain = m.group(1).lower()
                if _RETINA_ASSET_SUFFIX_RE.match(domain):
                    continue
                if domain not in _ALLOWED_EMAIL_DOMAINS:
                    findings.append(Finding(rel_posix, "personal_email_pii", lineno, f"*@{domain}"))

            for m in _IPV4_RE.finditer(line):
                ip_str = m.group(1)
                if _is_suspicious_server_ip(ip_str, line):
                    findings.append(Finding(rel_posix, "server_ipv4_address", lineno, ip_str))

            for m in _COMPANY_RE.finditer(line):
                comp = m.group(1)
                if _is_real_customer_company(comp, extra_denylist):
                    findings.append(Finding(rel_posix, "customer_company_name", lineno, comp))

            for denied in extra_denylist:
                if denied and denied in line:
                    findings.append(Finding(rel_posix, "denylist_term", lineno, denied[:4] + "***"))

    return findings


def scan_repository(
    repo_root: Path | str,
    *,
    tracked_only: bool = True,
    extra_denylist: Iterable[str] = (),
) -> dict[str, object]:
    root = Path(repo_root).resolve()
    deny = tuple(str(x).strip() for x in extra_denylist if str(x).strip())
    files = list_tracked_files(root) if tracked_only else list_all_files(root)
    all_findings: list[Finding] = []
    for path in files:
        all_findings.extend(scan_file(path, root, extra_denylist=deny))
    return {
        "ok": len(all_findings) == 0,
        "root": str(root),
        "scanned_files": len(files),
        "finding_count": len(all_findings),
        "findings": [f.to_dict() for f in all_findings],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Boss Hosting Desktop repository privacy & secret gate")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--scan-all", action="store_true", help="Scan all files instead of git ls-files")
    parser.add_argument("--denylist-file", type=Path, help="Optional newline-separated denylist file")
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    args = parser.parse_args(argv)

    extra: list[str] = []
    env_deny = os.environ.get("BOSS_PRIVACY_DENYLIST", "").strip()
    if env_deny:
        extra.extend(p.strip() for p in env_deny.split(",") if p.strip())
    if args.denylist_file and args.denylist_file.is_file():
        extra.extend(
            line.strip()
            for line in args.denylist_file.read_text(encoding="utf-8-sig").splitlines()
            if line.strip() and not line.strip().startswith("#")
        )

    report = scan_repository(args.root, tracked_only=not args.scan_all, extra_denylist=extra)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        print(f"[privacy_gate] {status}: scanned {report['scanned_files']} files, {report['finding_count']} findings")
        for item in report["findings"]:
            print(f"  - {item['path']}:{item['line']} [{item['rule']}] {item['snippet']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
