const REASONS = new Map([
  ['job_mapping_required', '岗位未绑定云端映射'],
  ['job_not_mapped', '岗位未绑定云端映射'],
  ['missing_job_title', '会话缺少岗位信息'],
  ['ambiguous_job_title', '多个岗位名称相同，需人工确认'],
  ['reply_disabled', '该岗位未开启自动回复'],
  ['conversation_closed', '会话已关闭'],
  ['conversation_identity_incomplete', '会话标识不完整，需人工核对'],
  ['conversation_id_mismatch', '当前会话与待处理会话不一致'],
  ['missing_candidate_identity', '缺少候选人标识，需人工核对'],
  ['missing_job_identity', '缺少岗位标识，需人工核对'],
  ['missing_conversation_id', '缺少会话标识，需人工核对'],
  ['human_draft_present', '输入框中已有人工草稿'],
  ['latest_message_not_candidate', '最新消息不是候选人发出的'],
  ['already_replied_turn', '此轮消息已回复'],
  ['pending_receipt_verification', '发送回执待人工核对'],
  ['cloud_generate_failed', '云端生成回复失败'],
  ['empty_reply_segments', '未生成可发送的回复内容'],
  ['manual_handoff', '需人工跟进'],
  ['reply_incomplete', '自动回复未完成，需人工跟进'],
  ['send_failed', '回复发送失败'],
  ['skipped_by_policy', '按回复规则无需发送'],
  ['cancelled', '自动回复已取消'],
  ['resume_identity_unconfirmed', '未能确认当前简历浮层与候选人卡片一致，转人工复核'],
  ['resume_identity_unconfirmed_before_greet', '打招呼前简历浮层身份核验未通过，保守转人工'],
  ['resume_card_reacquire_unverified', '无法唯一确认推荐列表中的原候选人卡片，已跳过，未做简历评分'],
  ['resume_open_target_unavailable', '未找到候选人卡片的安全打开区域，转人工复核'],
  ['resume_open_dispatch_failed', '触发打开电子简历失败，转人工复核'],
  ['resume_overlay_open_timeout', '打开电子简历浮层超时，转人工复核'],
  ['resume_overlay_identity_unverified', '简历浮层候选人身份核验未通过，转人工复核'],
  ['resume_coverage_or_fields_insufficient', '电子简历有效字段或内容识别不完整，转人工复核'],
  ['resume_fields_unreadable', '未能从电子简历解析出有效字段，转人工复核'],
  ['resume_ocr_card_mismatch', '简历内容与候选人卡片不匹配，转人工复核'],
  ['resume_ocr_anchor_unconfirmed', '简历内容缺少可核验的身份信息，转人工复核'],
  ['resume_ocr_failed', '电子简历识别失败，转人工复核'],
  ['foreground_input_deferred', '检测到当前有前台输入操作，暂缓点击并转人工'],
  ['greeting_receipt_pending', '已尝试打招呼，已标记跳过，不自动重发'],
  ['greeting_receipt_unconfirmed', '已尝试打招呼，暂未收到页面成功回执，已标记跳过，不自动重发'],
  ['greeting_receipt_identity_unconfirmed', '打招呼后页面候选人发生变化，已标记跳过，不自动重发'],
  ['greeting_dispatch_unavailable', '未找到可点击的打招呼按钮，未发出'],
  ['greeting_dispatch_revoked', '发送前因暂停或停止撤回打招呼'],
]);

export function formatRecordReason(reason: string | null | undefined, fallback: string): string {
  const text = reason?.trim() ?? '';
  const code = text.split(/[:：]/, 1)[0];
  const label = REASONS.get(code);
  if (label) return label;
  if (!/\p{Script=Han}/u.test(text)) return fallback;
  return text.replace(/（([a-z][a-z0-9_]*)(?::[^）]*)?）/g, (match, embeddedCode: string) => {
    const embeddedLabel = REASONS.get(embeddedCode);
    return embeddedLabel ? `（${embeddedLabel}）` : embeddedCode.includes('_') ? '' : match;
  });
}
