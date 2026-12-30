"""Server only. Read completed half hours and queue one private notice per nonempty slot."""
import argparse
from collections import Counter
from datetime import datetime, timezone, timedelta
import hashlib
import re
import secrets
import time

LABELS = {
    "message_recalled": "消息已撤回", "human_draft_present": "保留人工草稿",
    "conversation_mismatch": "会话发生变化", "conversation_identity_incomplete": "会话身份不完整",
    "conversation_open_failed": "打开会话失败", "missing_job_title": "会话缺少职位",
    "missing_job_identity": "对话未能确认职位", "job_not_mapped": "岗位未映射",
    "reply_receipt_unconfirmed": "回复回执未确认，已锁定防重",
    "reply_input_failed": "回复输入或提交失败",
    "reply_retry_exhausted": "回复重试达到上限",
    "reply_generation_failed": "生成回复失败",
    "reply_policy_blocked": "回复内容未通过核验",
    "resume_identity": "简历身份未确认", "coworker_incomplete": "同事沟通记录不完整",
    "resume_unreadable": "简历读取不完整", "decision_uncertain": "筛选复核结果不确定",
    "greet_button_missing": "招呼按钮不可用", "resume_open_failed": "打开简历失败",
}
for code in ("message_recalled", "human_draft_present"):
    LABELS.pop(code, None)

def reporter_label(row):
    # Use the authenticated report snapshot. Keep names inside a single Markdown cell.
    name = (row.reporter_display_name or "").strip() or (row.reporter_username or "").strip()
    name = re.sub(r"[^\w ·-]", " ", name)
    name = " ".join(name.split()).replace("_", "＿")
    if len(name) > 24:
        name = name[:23] + "…"
    if row.reporter_user_id is not None:
        return f"{name}（ID {row.reporter_user_id}）" if name else f"用户 ID {row.reporter_user_id}"
    return name or "用户未知"


def render(rows, end):
    groups = Counter()
    reporters = {}
    for row in rows:
        if row.code in LABELS:
            version = row.app_version or ""
            version = version if re.fullmatch(r"[0-9]{1,3}(?:[.][0-9]{1,3}){2}", version) else "未知"
            device = hashlib.sha256((row.client_host or "").encode()).hexdigest()[:8] if row.client_host else "未知"
            reporter = row.reporter_user_id
            if reporter is None:
                reporter = row.reporter_username or row.reporter_display_name or ""
            reporters[reporter] = reporter_label(row)
            groups[(reporter, LABELS[row.code], version, device)] += 1
    if not groups:
        return ""
    stamp = datetime.fromtimestamp(end, timezone(timedelta(hours=8)))
    start = stamp - timedelta(minutes=30)
    finish = stamp.strftime("%H:%M" if start.date() == stamp.date() else "%m-%d %H:%M")
    lines = ["**托管重复异常汇总**", "", f"统计时段：{start:%m-%d %H:%M} 至 {finish}", "",
             "| 用户 | 异常 | 版本 | 设备 | 上报次数 |", "| --- | --- | --- | --- | --- |"]
    for (reporter, label, version, device), count in groups.most_common(12):
        version = "v" + version if version != "未知" else version
        lines.append(f"| {reporters[reporter]} | {label} | {version} | {device} | {count} 次 |")
    lines.extend(["", "每次上报代表同一客户端在 30 分钟内至少出现 3 次同类异常。"])
    if len(groups) > 12:
        lines.extend(["", f"另有 {len(groups)-12} 组，详见平台异常记录。"])
    return "\n".join(lines)

def main():
    from backend.routers.xiaoba import Notice, User, MemberWeCom, Relay, Pref, get_vault_cipher, digest, current
    from backend.config import load_settings
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session
    parser = argparse.ArgumentParser()
    parser.add_argument("--org", type=int, required=True)
    parser.add_argument("--user", type=int, required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--destination")
    parser.add_argument("--deliver", action="store_true")
    args = parser.parse_args()
    cfg = load_settings()
    now = int(time.time())
    end = now // 1800 * 1800
    with Session(create_engine(cfg.database_url)) as db:
        user, entry = db.get(User, args.user), db.get(MemberWeCom, args.user)
        relay, pref = db.get(Relay, args.org), db.get(Pref, args.user)
        if not (user and user.is_active and user.role in ("super_admin", "admin")
                and (user.organization_id == args.org or (user.organization_id is None and user.role == "super_admin"))
                and entry and entry.organization_id == user.organization_id and entry.userid
                and entry.name == args.name and (not pref or pref.enabled)
                and current(relay) and entry.userid in relay.singles):
            raise SystemExit("unreachable or invalid recipient")
        dest = digest(entry.userid)
        if args.deliver and args.destination != dest:
            raise SystemExit("recipient binding mismatch")
        if not args.deliver:
            print("dry run, verified destination", dest)
        for slot in range(end, end-7200, -1800):
            key = digest(f"hosting-tech-digest:v1:{args.org}:{args.user}:{slot}")
            if db.get(Notice, key):
                continue
            rows = db.execute(text("""
              SELECT reporter_user_id, reporter_display_name, reporter_username,
                     app_version, client_host, context_json->>'code' AS code FROM error_reports
              WHERE organization_id=:org AND created_at>=to_timestamp(:start)
                AND created_at<to_timestamp(:stop) AND trigger_stage IN ('auto_reply','auto_greet')
                AND error_type='boss_ui_error' AND context_json->>'repeat_window'='3in30'
              ORDER BY created_at, id
            """), dict(org=args.org, start=slot-1800, stop=slot))
            message = render(rows, slot)
            if message:
                print("nonempty interval", slot)
                if args.deliver:
                    db.add(Notice(id=key, user_id=args.user, organization_id=args.org, destination=dest,
                                  content=get_vault_cipher(cfg).encrypt(message), created=now,
                                  log_key=secrets.token_hex(16), recipient=entry.name, summary="托管重复异常汇总"))
                    db.commit()
        print("checked")

if __name__ == "__main__":
    main()
