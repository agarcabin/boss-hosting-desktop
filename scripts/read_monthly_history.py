"""Read explicitly named historical BOSS monthly scopes locally. No platform writes."""
import argparse
import csv
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from adapters import boss_electron as be


def main():
    parser = argparse.ArgumentParser(description="在 BOSS 数据页选好月份后，单独读取历史岗位明细，不上传。")
    parser.add_argument("--month", required=True, help="已结束的月份，如 2026-12")
    parser.add_argument("--output", type=Path, required=True, help="新 CSV 文件路径")
    parser.add_argument("titles", nargs="+", help="完整岗位标题，不含关闭标签")
    args = parser.parse_args()
    try:
        first = date.fromisoformat(args.month + "-01")
    except ValueError:
        parser.error("月份格式应为 YYYY-MM")
    end = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    if end > datetime.now(timezone(timedelta(hours=8))).date():
        parser.error("只支持已结束的月份")
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("请指定已有目录下未使用的输出文件名")
    days = [first.replace(day=i).isoformat() for i in range(1, (end-first).days + 1)]
    jobs = [{"title": title, "monthly_history_only": True} for title in args.titles]
    adapter = be.BossElectronAdapter()
    state = adapter.detect_state(ax_timeout_s=1)
    if state.get("state") != "workbench_ready" or state.get("active_module") != "data":
        parser.error("请先打开 BOSS 数据页并选好相应月报")
    result = adapter.collect_monthly_performance(
        jobs, today=end.isoformat(), job_account=None, missing_dates=[[]] + [days for _ in jobs],
        jobs_deadline=time.monotonic() + 100,
        progress=lambda i, total: print(f"正在查找第 {i}/{total} 个岗位", flush=True))
    scopes = result.get("scopes", [])
    cols = {**be.MONTHLY_METRIC_COLUMNS, **be._MONTHLY_OPTIONAL_COLUMNS}
    count = 0
    if scopes:
        with args.output.open("x", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            writer.writerow(["岗位", "日期", *cols])
            for scope in scopes:
                title = scope["boss_job_title"]
                if title.lstrip().startswith(("=", "+", "-", "@")):
                    title = "'" + title
                for row in scope["items"]:
                    writer.writerow([title, row["stat_date"], *(row.get(k, "") for k in cols.values())])
                    count += 1
    print(f"读取 {len(scopes)}/{len(jobs)} 个岗位，共 {count} 条明细，用时 {result.get('uia_stats', {}).get('elapsed_ms', 0)/1000:.1f} 秒")
    missing = set(range(1, len(jobs)+1)) - {s["scope_index"] for s in scopes if len(s["items"]) == len(days)}
    if missing:
        print("未读完整的岗位序号", sorted(missing), result.get("skip_reasons") or "请核对月份和明细数据页")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
