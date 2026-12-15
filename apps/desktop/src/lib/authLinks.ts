export const STANDALONE_LOGIN_WINDOW_TITLE = '招呼托管平台桌面端';
export const DEFAULT_WEB_PLATFORM_BASE_URL = 'https://new.jiebo.vip/platform';

/**
 * Build the external web registration URL (`<platformBaseUrl>/?tab=register`)
 * opened in the user's system default browser.
 * Rejects non-http(s) schemes and normalizes trailing slashes cleanly.
 */
export function buildPlatformRegisterUrl(
  baseUrl?: string | null,
  fallbackBaseUrl: string = DEFAULT_WEB_PLATFORM_BASE_URL,
): string {
  const safeFallback =
    (fallbackBaseUrl || DEFAULT_WEB_PLATFORM_BASE_URL).trim().replace(/\/+$/, '') ||
    DEFAULT_WEB_PLATFORM_BASE_URL;
  const candidate = (baseUrl ?? '').trim().replace(/\/+$/, '') || safeFallback;
  try {
    const parsed = new URL(candidate);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return `${safeFallback}/?tab=register`;
    }
    const normalizedPath = parsed.pathname.endsWith('/')
      ? parsed.pathname
      : `${parsed.pathname}/`;
    parsed.pathname = normalizedPath;
    parsed.searchParams.set('tab', 'register');
    return parsed.toString();
  } catch {
    return `${safeFallback}/?tab=register`;
  }
}

/** Open the configured platform root without carrying query parameters or credentials. */
export function buildPlatformHomeUrl(
  baseUrl?: string | null,
  fallbackBaseUrl: string = DEFAULT_WEB_PLATFORM_BASE_URL,
): string {
  for (const candidate of [baseUrl, fallbackBaseUrl, DEFAULT_WEB_PLATFORM_BASE_URL]) {
    if (!candidate?.trim()) continue;
    try {
      const url = new URL(candidate.trim());
      if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) continue;
      url.pathname = url.pathname.replace(/\/+$/, '') + '/';
      url.search = '';
      url.hash = '';
      return url.href;
    } catch {
      // Try the next configured fallback.
    }
  }
  return DEFAULT_WEB_PLATFORM_BASE_URL + '/';
}
