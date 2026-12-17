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
