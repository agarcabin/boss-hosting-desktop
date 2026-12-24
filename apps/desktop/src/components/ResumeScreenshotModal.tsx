import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Eye,
  EyeOff,
  FileText,
  ImageOff,
  SkipForward,
  X,
  ZoomIn,
  ZoomOut,
  RotateCcw,
} from 'lucide-react';
import type {
  GreetingRecordItem,
  ResumeHighlightItem,
  ResumeHighlights,
} from '../types/ipc';
import { ipc } from '../lib/ipc';
import { formatRecordReason } from '../lib/recordReasons';
import { resolveExactCandidateName } from '../lib/recordMeta';

export interface ResolvedResumeImage {
  src: string | null;
  source: 'local' | 'cloud' | 'none';
}

export interface PositionedResumeHighlight {
  item: ResumeHighlightItem;
  index: number;
  leftPct: number;
  topPct: number;
  widthPct: number;
  heightPct: number;
  badgeText: string;
}

export function isSafePreviewUrl(raw?: string | null): boolean {
  const trimmed = String(raw || '').trim();
  if (!trimmed) return false;
  return (
    /^https?:\/\//i.test(trimmed) ||
    /^data:image\/(?:webp|png|jpeg|jpg|svg\+xml);/i.test(trimmed)
  );
}

/**
 * Resolve display image priority:
 * 1) Local cached WebP (loaded via safe IPC data URL)
 * 2) Cloud COS preview URL (`resume_image_url`)
 * 3) None (fallback to structured electronic resume & decision summary)
 */
export function resolveResumeImageSource(
  record: Pick<GreetingRecordItem, 'resume_image_url'>,
  localDataUrl: string | null,
  imageLoadFailed = false,
): ResolvedResumeImage {
  if (!imageLoadFailed && isSafePreviewUrl(localDataUrl)) {
    return { src: localDataUrl, source: 'local' };
  }
  if (!imageLoadFailed && isSafePreviewUrl(record.resume_image_url)) {
    return { src: String(record.resume_image_url).trim(), source: 'cloud' };
  }
  return { src: null, source: 'none' };
}

export function formatHighlightBadge(item: ResumeHighlightItem): string {
  const explicit = String(item.label || '').trim();
  if (explicit) return explicit;
  if (item.kind === 'negative' && item.score_delta === 0) return '否决';
  if (item.score_delta > 0) return `+${item.score_delta}`;
  if (item.score_delta < 0) return `${item.score_delta}`;
  return item.kind === 'negative' ? '减分' : '命中';
}

export function isNormalizedHighlightPayload(highlights: ResumeHighlights): boolean {
  if (!Array.isArray(highlights.items) || highlights.items.length === 0) {
    return true;
  }
  return !highlights.items.some((item) => {
    const x = Number(item.x);
    const y = Number(item.y);
    const w = Number(item.w);
    const h = Number(item.h);
    return (
      (Number.isFinite(x) && x > 1.001) ||
      (Number.isFinite(y) && y > 1.001) ||
      (Number.isFinite(w) && w > 1.001) ||
      (Number.isFinite(h) && h > 1.001)
    );
  });
}

export function getPositionedHighlights(
  highlights?: ResumeHighlights | null,
): PositionedResumeHighlight[] {
  if (!highlights || !Array.isArray(highlights.items) || highlights.items.length === 0) {
    return [];
  }
  const normalized = isNormalizedHighlightPayload(highlights);
  const imgW = Number(highlights.image_width || 0);
  const imgH = Number(highlights.image_height || 0);
  if (!normalized && (imgW <= 0 || imgH <= 0)) {
    return [];
  }

  const clampPct = (val: number) => Math.max(0, Math.min(100, val));
  const out: PositionedResumeHighlight[] = [];
  highlights.items.forEach((item, index) => {
    const x = Number(item.x);
    const y = Number(item.y);
    const w = Number(item.w);
    const h = Number(item.h);
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(w) || !Number.isFinite(h)) {
      return;
    }
    if (w <= 0 || h <= 0) return;
    const rawLeftPct = normalized ? x * 100 : (x / imgW) * 100;
    const rawTopPct = normalized ? y * 100 : (y / imgH) * 100;
    const rawWidthPct = normalized ? w * 100 : (w / imgW) * 100;
    const rawHeightPct = normalized ? h * 100 : (h / imgH) * 100;
    const roundPct = (val: number) => Math.round(val * 10000) / 10000;
    const leftPct = roundPct(clampPct(rawLeftPct));
    const topPct = roundPct(clampPct(rawTopPct));
    const widthPct = roundPct(Math.min(100 - leftPct, Math.max(1.5, rawWidthPct)));
    const heightPct = roundPct(Math.min(100 - topPct, Math.max(1.2, rawHeightPct)));
    if (widthPct <= 0 || heightPct <= 0) return;
    out.push({
      item,
      index,
      leftPct,
      topPct,
      widthPct,
      heightPct,
      badgeText: formatHighlightBadge(item),
    });
  });
  return out;
}

export interface ResumeScreenshotModalProps {
  record: GreetingRecordItem | null;
  candidateNameOverride?: string;
  initialLocalDataUrl?: string | null;
  onClose: () => void;
}

function decisionMeta(decision: string): { label: string; cls: string } {
  switch (decision) {
    case 'chat_resume':
      return { label: '会话简历', cls: 'decision-pill--sent' };
    case 'sent':
      return { label: '已招呼', cls: 'decision-pill--sent' };
    case 'review':
      return { label: '转人工', cls: 'decision-pill--review' };
    case 'unknown':
      return { label: '待确认', cls: 'decision-pill--review' };
    default:
      return { label: '已跳过', cls: 'decision-pill--skipped' };
  }
}

export function ResumeScreenshotModal({
  record,
  candidateNameOverride,
  initialLocalDataUrl = null,
  onClose,
}: ResumeScreenshotModalProps): React.JSX.Element | null {
  const [localDataUrl, setLocalDataUrl] = useState<string | null>(initialLocalDataUrl);
  const [loadingLocal, setLoadingLocal] = useState<boolean>(false);
  const [localLoadNote, setLocalLoadNote] = useState<string>('');
  const [imageError, setImageError] = useState<boolean>(false);
  const [showHighlights, setShowHighlights] = useState<boolean>(true);
  const [zoomPct, setZoomPct] = useState<number>(100);
  const [selectedHighlightIdx, setSelectedHighlightIdx] = useState<number | null>(null);
  const [hoveredHighlightIdx, setHoveredHighlightIdx] = useState<number | null>(null);

  useEffect(() => {
    setLocalDataUrl(initialLocalDataUrl);
    setLocalLoadNote('');
    setImageError(false);
    setShowHighlights(true);
    setZoomPct(100);
    setSelectedHighlightIdx(null);
    setHoveredHighlightIdx(null);

    if (!record || !record.resume_image_path || initialLocalDataUrl) {
      setLoadingLocal(false);
      return;
    }

    let active = true;
    setLoadingLocal(true);
    void ipc
      .runResumeImage(record.resume_image_path)
      .then((res) => {
        if (!active) return;
        if (res.ok && res.data_url) {
          setLocalDataUrl(res.data_url);
        } else {
          setLocalLoadNote(res.message || '本地简历截图暂不可用');
        }
      })
      .catch(() => {
        if (active) setLocalLoadNote('读取本地简历截图失败');
      })
      .finally(() => {
        if (active) setLoadingLocal(false);
      });

    return () => {
      active = false;
    };
  }, [record, initialLocalDataUrl]);

  useEffect(() => {
    if (!record) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') {
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [record, onClose]);

  const positioned = useMemo(
    () => getPositionedHighlights(record?.resume_highlights),
    [record?.resume_highlights],
  );

  if (!record) return null;

  const displayName =
    resolveExactCandidateName(
      candidateNameOverride,
      record.candidate_display_name,
      record.candidate_name,
      record.candidate_alias,
    ) || '候选人';
  const badge = decisionMeta(record.decision);
  const resolvedImage = resolveResumeImageSource(record, localDataUrl, imageError);
  const hasBoxHighlights = positioned.length > 0;
  const hasKeywordSummary =
    (record.hits?.length ?? 0) > 0 ||
    (record.negative_hits?.length ?? 0) > 0 ||
    (record.resume_highlights?.items?.length ?? 0) > 0;

  const activeHighlight =
    hoveredHighlightIdx !== null
      ? positioned.find((p) => p.index === hoveredHighlightIdx) ?? null
      : selectedHighlightIdx !== null
        ? positioned.find((p) => p.index === selectedHighlightIdx) ?? null
        : null;

  const positiveSummaryItems =
    record.hits && record.hits.length > 0
      ? record.hits
      : (record.resume_highlights?.items ?? [])
          .filter((it) => it.kind === 'positive')
          .map((it) => it.keyword);
  const negativeSummaryItems =
    record.negative_hits && record.negative_hits.length > 0
      ? record.negative_hits
      : (record.resume_highlights?.items ?? [])
          .filter((it) => it.kind === 'negative')
          .map((it) => it.keyword);

  const locationFailed = record.reason_code?.split(/[:：|]/)[0] === 'resume_card_reacquire_unverified'
    || record.reason_zh?.includes('卡片滚动重定位未确认');
  const reason = locationFailed
    ? '推荐列表滚动或刷新后，无法唯一确认原候选人卡片。为避免点错人，本次已跳过。'
    : formatRecordReason(record.reason_zh, badge.label);
  const duration = record.duration_seconds;
  const timeText = typeof duration === 'number' && Number.isFinite(duration) && duration > 0
    ? duration.toFixed(2) + ' 秒' : '';
  const sourceLabel =
    resolvedImage.source === 'local'
      ? '本地简历截图'
      : resolvedImage.source === 'cloud'
        ? '云端简历截图'
        : locationFailed ? '卡片定位失败' : record.resume_summary ? '结构化摘要模式' : '处理记录';

  return (
    <div
      className="modal-backdrop resume-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={`${displayName} 简历截图与关键词高亮`}
      data-testid="resume-screenshot-modal"
      onClick={(ev) => {
        if (ev.target === ev.currentTarget) onClose();
      }}
    >
      <div className="modal-card resume-modal-card">
        <div className="modal-head resume-modal-head">
          <div className="resume-modal-title-wrap">
            <div className="resume-modal-title-row">
              <span className={`decision-pill ${badge.cls}`}>
                {record.decision === 'sent' && <CheckCircle2 size={10} />}
                {record.decision === 'skipped' && <SkipForward size={10} />}
                {record.decision === 'review' && <AlertTriangle size={10} />}
                {badge.label}
              </span>
              <span className="resume-modal-name" title={displayName}>
                {displayName}
              </span>
              {record.score != null && (
                <span className="record-card__score">{record.score}分</span>
              )}
            </div>
            {record.job_title && (
              <div className="resume-modal-subtitle">岗位：{record.job_title}</div>
            )}
          </div>
          <button
            type="button"
            className="icon-btn"
            aria-label="关闭简历预览"
            onClick={onClose}
          >
            <X size={15} />
          </button>
        </div>

        {/* Toolbar: Highlight toggle + Zoom controls + Source pill */}
        <div className="resume-modal-toolbar">
          <div className="resume-modal-toolbar__left">
            <button
              type="button"
              className={`btn btn-xs ${showHighlights ? 'btn-primary' : 'btn-secondary'}`}
              aria-pressed={showHighlights}
              data-testid="resume-highlight-toggle"
              disabled={!resolvedImage.src}
              onClick={() => setShowHighlights((prev) => !prev)}
            >
              {showHighlights ? <Eye size={11} /> : <EyeOff size={11} />}
              关键词标注
            </button>
            <span className="resume-source-pill" data-source={resolvedImage.source}>
              {sourceLabel}
            </span>
          </div>

          {resolvedImage.src && (
            <div className="resume-modal-zoom" role="group" aria-label="简历图片缩放">
              <button
                type="button"
                className="btn btn-secondary btn-xs"
                aria-label="缩小"
                disabled={zoomPct <= 50}
                onClick={() => setZoomPct((z) => Math.max(50, z - 25))}
              >
                <ZoomOut size={11} />
              </button>
              <span className="resume-modal-zoom__val">{zoomPct}%</span>
              <button
                type="button"
                className="btn btn-secondary btn-xs"
                aria-label="放大"
                disabled={zoomPct >= 250}
                onClick={() => setZoomPct((z) => Math.min(250, z + 25))}
              >
                <ZoomIn size={11} />
              </button>
              {zoomPct !== 100 && (
                <button
                  type="button"
                  className="btn btn-secondary btn-xs"
                  aria-label="重置缩放"
                  onClick={() => setZoomPct(100)}
                >
                  <RotateCcw size={11} />
                </button>
              )}
            </div>
          )}
        </div>

        {/* Legacy / No-box Keyword Summary Bar */}
        {showHighlights && !hasBoxHighlights && hasKeywordSummary && (
          <div className="resume-legacy-summary" data-testid="resume-legacy-summary">
            <span className="resume-legacy-summary__label">命中/减分词摘要（旧图无坐标）：</span>
            <div className="record-card__chips">
              {positiveSummaryItems.map((kw) => (
                <span key={`sum-pos-${kw}`} className="kw-chip kw-chip--pos">
                  +{kw}
                </span>
              ))}
              {negativeSummaryItems.map((kw) => (
                <span key={`sum-neg-${kw}`} className="kw-chip kw-chip--neg">
                  -{kw}
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Active Highlight Inspection Strip */}
        {showHighlights && activeHighlight && (
          <div
            className={`resume-hl-inspector resume-hl-inspector--${activeHighlight.item.kind}`}
            role="status"
            data-testid="resume-highlight-inspector"
          >
            <div className="resume-hl-inspector__top">
              <strong>
                {activeHighlight.item.kind === 'positive' ? '正向加分命中' : '负向减分/否决'}：
                {activeHighlight.item.keyword}
              </strong>
              <span
                className={`resume-hl-badge resume-hl-badge--${activeHighlight.item.kind}`}
              >
                {activeHighlight.badgeText}
              </span>
            </div>
            {activeHighlight.item.source_text && (
              <div className="resume-hl-inspector__src">
                原文片段：{activeHighlight.item.source_text}
              </div>
            )}
          </div>
        )}

        {/* Main Viewport */}
        <div className="resume-modal-viewport">
          {loadingLocal ? (
            <div className="resume-fallback-box" role="status">
              <span>正在加载本地简历截图...</span>
            </div>
          ) : resolvedImage.src ? (
            <div className="resume-stage-scroll">
              <div
                className="resume-stage-frame"
                style={{ width: `${zoomPct}%` }}
                data-testid="resume-image-stage"
              >
                <img
                  src={resolvedImage.src}
                  alt={`${displayName} 电子简历截图`}
                  className="resume-stage-img"
                  onError={() => {
                    if (resolvedImage.source === 'local' && isSafePreviewUrl(record.resume_image_url)) {
                      setLocalDataUrl(null);
                      return;
                    }
                    setImageError(true);
                  }}
                />
                {showHighlights && hasBoxHighlights && (
                  <div
                    className="resume-hl-layer"
                    aria-label="关键词红绿高亮叠加层"
                    data-testid="resume-highlight-layer"
                  >
                    {positioned.map((hl) => {
                      const isSelected =
                        selectedHighlightIdx === hl.index || hoveredHighlightIdx === hl.index;
                      const kindCls =
                        hl.item.kind === 'positive'
                          ? 'resume-hl-box--positive'
                          : 'resume-hl-box--negative';
                      return (
                        <button
                          key={`${hl.item.keyword}-${hl.index}`}
                          type="button"
                          className={`resume-hl-box ${kindCls} ${isSelected ? 'is-active' : ''}`}
                          style={{
                            left: `${hl.leftPct}%`,
                            top: `${hl.topPct}%`,
                            width: `${hl.widthPct}%`,
                            height: `${hl.heightPct}%`,
                          }}
                          title={`${hl.item.keyword}（${hl.badgeText}）${
                            hl.item.source_text ? `：${hl.item.source_text}` : ''
                          }`}
                          data-highlight-kind={hl.item.kind}
                          onMouseEnter={() => setHoveredHighlightIdx(hl.index)}
                          onMouseLeave={() => setHoveredHighlightIdx(null)}
                          onClick={() =>
                            setSelectedHighlightIdx((cur) => (cur === hl.index ? null : hl.index))
                          }
                        >
                          <span
                            className={`resume-hl-corner resume-hl-corner--${hl.item.kind} ${
                              hl.topPct < 3 ? 'resume-hl-corner--inside' : ''
                            }`.trim()}
                          >
                            {hl.badgeText}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
          ) : (
            <div className="resume-fallback-box" data-testid="resume-fallback-panel">
              <div className="resume-fallback-notice">
                <ImageOff size={16} />
                <span>
                  {locationFailed
                    ? '未进入简历评分，未获取截图。此次跳过与岗位匹配度无关。'
                    : localLoadNote || (imageError ? '截图加载失败，请稍后重试。'
                      : record.resume_summary ? '未保存截图，以下为简历摘要与判定详情。' : '本条记录没有截图或摘要。')}
                </span>
              </div>

              <div className="resume-fallback-card">
                <div className="resume-fallback-card__head">
                  <FileText size={13} className="text-brand" />
                  <span>判定与电子简历摘要</span>
                </div>
                <div className="kv-list">
                  <div className="kv-row">
                    <span className="kv-label">候选人</span>
                    <span className="kv-val">{displayName}</span>
                  </div>
                  <div className="kv-row">
                    <span className="kv-label">判定结论</span>
                    <span className="kv-val">
                      {badge.label}
                      {record.score !== null ? `（${record.score}分）` : ''}
                    </span>
                  </div>
                  <div className="kv-row">
                    <span className="kv-label">判定原因</span>
                    <span className="kv-val">
                      {reason}
                    </span>
                  </div>
                  {timeText && (
                    <div className="kv-row">
                      <span className="kv-label">处理耗时</span>
                      <span className="kv-val">{timeText}</span>
                    </div>
                  )}
                  {record.ai_decision && (
                    <div className="kv-row">
                      <span className="kv-label">AI 复盘</span>
                      <span className="kv-val">{record.ai_decision}</span>
                    </div>
                  )}
                </div>

                {record.resume_summary && (
                  <div className="resume-fallback-summary">{record.resume_summary}</div>
                )}

                {(positiveSummaryItems.length > 0 || negativeSummaryItems.length > 0) && (
                  <div className="record-card__chips">
                    {positiveSummaryItems.map((kw) => (
                      <span key={`fb-pos-${kw}`} className="kw-chip kw-chip--pos">
                        +{kw}
                      </span>
                    ))}
                    {negativeSummaryItems.map((kw) => (
                      <span key={`fb-neg-${kw}`} className="kw-chip kw-chip--neg">
                        -{kw}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>

        {resolvedImage.src && <div className="resume-modal-foot">
          <span className="resume-modal-foot__reason">
            {timeText && `处理耗时 ${timeText} · `}判定原因：{reason}
          </span>
        </div>}
      </div>
    </div>
  );
}
