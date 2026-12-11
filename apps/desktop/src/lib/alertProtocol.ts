/**
 * Unified health-alert clear-event matching protocol shared by App.tsx and HudBarApp.tsx.
 *
 * Supports both singular `cleared_code` and plural `cleared_codes` payloads while strictly
 * refusing to wipe out an active alert (such as a live `human_verification_required` CAPTCHA)
 * when the cleared code list is empty or does not match `prev.code`.
 */

export function extractClearedAlertCodes(rawObj: Record<string, unknown> | null | undefined): string[] {
  if (!rawObj || typeof rawObj !== 'object') {
    return [];
  }
  const seen = new Set<string>();
  const addCode = (val: unknown) => {
    if (typeof val === 'string') {
      const trimmed = val.trim();
      if (trimmed.length > 0) {
        seen.add(trimmed);
      }
    }
  };
  addCode(rawObj.cleared_code);
  if (Array.isArray(rawObj.cleared_codes)) {
    for (const item of rawObj.cleared_codes) {
      addCode(item);
    }
  }
  addCode(rawObj.code);
  return Array.from(seen);
}

export function resolveAlertAfterClearEvent<T extends { code?: string | null }>(
  prev: T | null,
  rawObj: Record<string, unknown> | null | undefined,
): { nextAlert: T | null; didClear: boolean } {
  if (!prev) {
    return { nextAlert: null, didClear: false };
  }
  const codes = extractClearedAlertCodes(rawObj);
  if (codes.length === 0) {
    return { nextAlert: prev, didClear: false };
  }
  const prevCode = typeof prev.code === 'string' ? prev.code.trim() : '';
  if (!prevCode || !codes.includes(prevCode)) {
    return { nextAlert: prev, didClear: false };
  }
  return { nextAlert: null, didClear: true };
}
