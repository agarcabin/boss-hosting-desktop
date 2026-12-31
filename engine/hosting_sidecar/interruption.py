"""User-facing causes for the current hosting session. Never show raw exception payloads."""
from datetime import datetime


MANUAL_PAUSES = {"manual", "user_pause", "manual_pause"}
GENERIC = {"", "anomaly_active", "active", "paused", "ledger_paused", "ledger_stopped", "stopped"}
REASONS = {
    "manual_pause": "你点击了暂停托管",
    "manual_stop": "你点击了终止托管",
    "human_verification_required": "BOSS 要求人机验证，请在 BOSS 中完成验证",
    "captcha_required": "BOSS 要求人机验证，请在 BOSS 中完成验证",
    "boss_app_error": "BOSS 弹出了错误提示，请先处理弹窗",
    "login_expired": "BOSS 登录已失效，请重新登录",
    "message_disconnected": "BOSS 消息连接已断开，无法收到新消息，请点击 BOSS 顶部的「刷新」",
    "session_expired": "登录会话已过期，请重新登录",
    "risk_logout": "账号已退出登录，请重新核实登录状态",
    "account_change": "托管账号发生变化，已结束上一账号的任务",
    "platform_session_expired": "托管平台登录已失效，请重新登录",
    "quota_account_changed": "当前 BOSS 账号与本轮招呼额度所属账号不一致",
    "quota_profile_unavailable": "无法读取目标岗位的招呼配置",
    "window_lost": "无法找到本轮绑定的 BOSS 窗口",
    "workbench_unconfirmed": "未能确认 BOSS 工作台是否就绪",
    "boss_not_ready:tray_hidden": "BOSS 窗口已隐藏到托盘，请打开主窗口",
    "boss_not_ready:login_page": "未能识别 BOSS 工作台，请检查登录页面",
    "boss_not_ready:not_running": "未检测到正在运行的 BOSS 客户端",
    "rate_limited": "BOSS 提示操作受限，请检查频率或额度提示",
    "recommendations_exhausted": "招呼目标尚未完成，当前没有可用的推荐候选人",
    "recommend_job_mapping_mismatch": "推荐页切岗失败，未能确认已选中目标岗位",
    "recommend_city_mismatch": "BOSS 城市与词库不符，请核对岗位映射和词库地区",
    "recommend_region_mismatch": "未能核实推荐地区，请检查区县、商圈和本市开关",
    "greeting_cap_dialog_stuck": "BOSS 招呼额度弹窗未关闭，请手动处理",
    "renderer_unavailable": "无法读取 BOSS 窗口内容，请露出窗口后再继续",
    "capture_black_frame": "BOSS 窗口截图为黑屏，无法继续识别",
    "selector_mismatch": "BOSS 页面结构变化，未找到预期控件",
    "overlay_stuck_same_candidate": "上一位候选人的简历未能关闭",
    "foreground_input_deferred": "当前有前台输入操作，暂时无法操作 BOSS",
    "user_input_avoidance": "检测到键盘或鼠标操作，已让出操作权",
    "focus_guard_timeout": "等待键盘或鼠标操作结束超时",
    "greeting_receipt_pending": "上一次招呼的发送结果未确认，请先核对，避免重复发送",
    "greeting_receipt_unconfirmed": "上一次招呼的发送结果未确认，请先核对，避免重复发送",
    "greeting_receipt_identity_unconfirmed": "无法确认招呼回执是否属于当前候选人",
    "focus_guard_yield_timeout": "等待键盘或鼠标操作结束超时",
    "llm_auth_circuit_open": "智能分析服务认证连续失败",
    "resume_rejection_prompt": "BOSS 要求填写不合适原因，请先处理弹窗",
    "resume_identity_unconfirmed_before_greet": "发送招呼前无法确认简历属于当前候选人",
    "greeting_dispatch_revoked": "本次招呼的发送许可已失效",
    "greeting_dispatch_unavailable": "当前无法执行招呼发送操作",
    "before_greeting_interrupted": "招呼前的跟进任务被中断",
    "interval_followup_interrupted": "循环跟进任务被中断",
    "chat_page_unavailable": "未能打开 BOSS 聊天页",
    "schedule_disabled": "定时招呼已关闭",
    "schedule_mode_switch": "定时计划已切换托管模式",
    "schedule_window_ended": "当前定时招呼时段已结束",
    "sidecar_shutdown": "托管程序正在退出",
    "followup_stop": "你点击了停止跟进",
    "reply_stop": "你点击了停止自动回复",
    "replaced_by_force_current_resume": "已改为从当前简历开始招呼",
    "target_reached": "本轮招呼已达到目标次数",
    "max_views_reached": "本轮查看简历次数已达上限",
    "job_quotas_finished": "各岗位的招呼目标已完成",
    "job_quota_reached": "当前岗位的招呼次数已达上限",
    "greeting_cap_reached": "BOSS 提示招呼额度已用完",
    "scroll_unavailable": "推荐列表无法继续滚动",
    "cards_exhausted": "推荐列表已浏览完毕",
    "no_recommend_cards": "推荐页没有可用的候选人卡片",
    "completed": "本轮任务已完成",
    "reply_worker_error": "自动回复任务异常退出",
    "loop_runtime_error": "自动招呼任务异常退出",
    "anomaly_active": "BOSS 仍有未处理的异常提示",
}


def cause(code, alert=None):
    code = str(code or "").strip().removeprefix("anomaly:")
    if isinstance(alert, dict) and alert.get("code") and (code in GENERIC or code in MANUAL_PAUSES):
        code = str(alert["code"])
    return "manual_pause" if code in MANUAL_PAUSES else code


def notice(kind, code):
    reason = REASONS.get(code)
    if not reason:
        if code.startswith("boss_not_ready:"):
            reason = REASONS["workbench_unconfirmed"]
        elif code.startswith(("loop_error:", "followup_exception:")):
            task = "自动招呼" if code.startswith("loop_error:") else "跟进"
            error = code.partition(":")[2]
            reason = f"{task}任务异常退出"
            if error.isascii() and error.isidentifier() and error.endswith(("Error", "Exception")):
                reason += f"（{error[:48]}）"
        else:
            reason = "未收到具体原因，请按提示时间查看运行日志"
    return {"kind": kind, "reason": reason, "manual": code in ("manual_pause", "manual_stop", "followup_stop", "reply_stop"),
            "at": datetime.now().astimezone().isoformat(timespec="seconds")}
