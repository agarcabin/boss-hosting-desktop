import type { SelectorCatalogResult } from '../types/ipc';

export function mergeKnowledgeStatus(catalog: SelectorCatalogResult, rows: [number, number, boolean][]): SelectorCatalogResult {
  const states = new Map(rows.map(row => [row[0], row]));
  let changed = false;
  const items = catalog.items.map(company => {
    let updated = false;
    const jobs = company.jobs.map(job => {
      const row = states.get(Number(job.job_id));
      if (!row) return job;
      const [, count, pending] = row;
      const old = job.rag_sync;
      const ready = count > 0;
      if (old?.active_slices === count && old.rag_ready === ready && Boolean(old.rag_pending) === pending) return job;
      updated = true;
      return { ...job, rag_ready: ready, rag_sync: { ...old, active_slices: count, rag_ready: ready, rag_pending: pending } };
    });
    if (!updated) return company;
    changed = true;
    return { ...company, jobs };
  });
  return changed ? { ...catalog, items } : catalog;
}
