import React from 'react';

export const RECORDS_PAGE_SIZE = 40;
export const RECORD_SCOPES = { recent: '本次', today: '今日', all: '累计' } as const;
export type RecordScope = keyof typeof RECORD_SCOPES;

export function RecordScopeTabs({ value, onChange }: {
  value: RecordScope;
  onChange: (scope: RecordScope) => void;
}): React.JSX.Element {
  return (
    <div className="scope-toggle-row" role="group" aria-label="记录时间范围">
      <div className="scope-segmented">
        {(Object.keys(RECORD_SCOPES) as RecordScope[]).map((scope) => (
          <button key={scope} type="button" aria-pressed={value === scope}
            className={`scope-btn ${value === scope ? 'is-active' : ''}`}
            onClick={() => onChange(scope)}>{RECORD_SCOPES[scope]}</button>
        ))}
      </div>
    </div>
  );
}

export function RecordPagination({ page, total, loading, onChange }: {
  page: number;
  total: number;
  loading: boolean;
  onChange: (page: number) => void;
}): React.JSX.Element | null {
  const pages = Math.ceil(total / RECORDS_PAGE_SIZE);
  if (pages <= 1 && page === 0) return null;
  return (
    <div className="scope-toggle-row" role="group" aria-label="记录分页">
      <button type="button" className="btn" disabled={loading || page === 0} onClick={() => onChange(page - 1)}>上一页</button>
      <span>第 {page + 1} / {Math.max(pages, 1)} 页</span>
      <button type="button" className="btn" disabled={loading || page + 1 >= pages} onClick={() => onChange(page + 1)}>下一页</button>
    </div>
  );
}
