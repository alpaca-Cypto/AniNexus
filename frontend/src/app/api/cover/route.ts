import { NextResponse } from 'next/server';

export const runtime = 'nodejs';

const MAX_UPSTREAM_CONCURRENCY = 6;
const MAX_CACHE_ENTRIES = 128;
const MEMORY_CACHE_TTL_MS = 24 * 60 * 60 * 1000;
const UPSTREAM_TIMEOUT_MS = 8_000;
const UPSTREAM_ATTEMPTS = 3;
const MAX_REDIRECTS = 3;
const MAX_IMAGE_BYTES = 2 * 1024 * 1024;
class MissingCoverError extends Error {}

const ALLOWED_IMAGE_TYPES = new Set(['image/jpeg', 'image/png', 'image/webp', 'image/avif', 'image/gif']);

const ALLOWED_HOSTS = new Set([
  'myanimelist.net',
  'cdn.myanimelist.net',
  'lain.bgm.tv',
  'api.bgm.tv',
  'picsum.photos',
]);

interface CoverCacheEntry {
  body: Uint8Array;
  contentType: string;
  expiresAt: number;
}

const memoryCache = new Map<string, CoverCacheEntry>();
const inFlight = new Map<string, Promise<CoverCacheEntry>>();
const upstreamQueue: Array<() => void> = [];
let activeUpstreamRequests = 0;

function isAllowedHost(hostname: string): boolean {
  return ALLOWED_HOSTS.has(hostname) || hostname === 'doubanio.com' || hostname.endsWith('.doubanio.com');
}

function normalizeUpstreamUrl(rawUrl: string): URL {
  const url = new URL(rawUrl);
  if (url.protocol !== 'https:' || !isAllowedHost(url.hostname) || url.username || url.password || url.port) {
    throw new Error('Unsupported cover host');
  }

  if (url.hostname === 'api.bgm.tv'
    && (!/^\/v0\/subjects\/[1-9]\d*\/image$/.test(url.pathname)
      || url.search !== '?type=common')) {
    throw new Error('Unsupported Bangumi image URL');
  }

  if (url.hostname === 'myanimelist.net' && url.pathname.startsWith('/images/')) {
    url.hostname = 'cdn.myanimelist.net';
  }

  url.hash = '';
  return url;
}

async function acquireUpstreamSlot(): Promise<void> {
  if (activeUpstreamRequests < MAX_UPSTREAM_CONCURRENCY) {
    activeUpstreamRequests += 1;
    return;
  }

  await new Promise<void>((resolve) => upstreamQueue.push(resolve));
  activeUpstreamRequests += 1;
}

function releaseUpstreamSlot(): void {
  activeUpstreamRequests -= 1;
  upstreamQueue.shift()?.();
}

async function withUpstreamSlot<T>(task: () => Promise<T>): Promise<T> {
  await acquireUpstreamSlot();
  try {
    return await task();
  } finally {
    releaseUpstreamSlot();
  }
}

function requestHeaders(url: URL): HeadersInit {
  if (url.hostname === 'doubanio.com' || url.hostname.endsWith('.doubanio.com')) {
    return {
      Referer: 'https://movie.douban.com/',
      'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36',
    };
  }
  return { Accept: 'image/avif,image/webp,image/apng,image/*,*/*;q=0.8' };
}

async function fetchCover(url: URL): Promise<CoverCacheEntry> {
  let lastError: unknown;

  for (let attempt = 0; attempt < UPSTREAM_ATTEMPTS; attempt += 1) {
    try {
      let currentUrl = url;
      for (let redirectCount = 0; redirectCount <= MAX_REDIRECTS; redirectCount += 1) {
        const response = await fetch(currentUrl, {
          cache: 'no-store',
          headers: requestHeaders(currentUrl),
          redirect: 'manual',
          signal: AbortSignal.timeout(UPSTREAM_TIMEOUT_MS),
        });
        if (response.status >= 300 && response.status < 400) {
          const location = response.headers.get('location');
          await response.body?.cancel();
          if (!location || redirectCount === MAX_REDIRECTS) throw new Error('Too many cover redirects');
          currentUrl = normalizeUpstreamUrl(new URL(location, currentUrl).toString());
          if (url.hostname === 'api.bgm.tv' && currentUrl.pathname === '/img/no_icon_subject.png') {
            throw new MissingCoverError();
          }
          continue;
        }

        if (response.status === 404 || response.status === 410) {
          await response.body?.cancel();
          throw new MissingCoverError();
        }
        const contentType = (response.headers.get('content-type') || '').split(';')[0].trim().toLowerCase();
        if (!response.ok || !ALLOWED_IMAGE_TYPES.has(contentType)) {
          await response.body?.cancel();
          throw new Error(`Unexpected upstream response: ${response.status} ${contentType}`);
        }
        const declaredSize = Number(response.headers.get('content-length'));
        if (declaredSize > MAX_IMAGE_BYTES) {
          await response.body?.cancel();
          throw new Error('Cover exceeds size limit');
        }
        if (!response.body) throw new Error('Empty cover response');
        const reader = response.body.getReader();
        const chunks: Uint8Array[] = [];
        let size = 0;
        try {
          while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            size += value.byteLength;
            if (size > MAX_IMAGE_BYTES) throw new Error('Cover exceeds size limit');
            chunks.push(value);
          }
        } catch (error) {
          await reader.cancel();
          throw error;
        } finally {
          reader.releaseLock();
        }
        const body = new Uint8Array(size);
        let offset = 0;
        for (const chunk of chunks) {
          body.set(chunk, offset);
          offset += chunk.byteLength;
        }
        return { body, contentType, expiresAt: Date.now() + MEMORY_CACHE_TTL_MS };
      }
      throw new Error('Too many cover redirects');
    } catch (error) {
      if (error instanceof MissingCoverError) throw error;
      lastError = error;
      if (attempt < UPSTREAM_ATTEMPTS - 1) {
        await new Promise((resolve) => setTimeout(resolve, 250 * (attempt + 1)));
      }
    }
  }

  throw lastError instanceof Error ? lastError : new Error('Cover request failed');
}

function cacheEntry(url: string, entry: CoverCacheEntry): void {
  if (memoryCache.size >= MAX_CACHE_ENTRIES) {
    const oldestKey = memoryCache.keys().next().value;
    if (oldestKey) memoryCache.delete(oldestKey);
  }
  memoryCache.set(url, entry);
}

function imageResponse(entry: CoverCacheEntry, cacheStatus: 'HIT' | 'MISS'): NextResponse {
  return new NextResponse(entry.body.slice(), {
    headers: {
      'Cache-Control': 'public, max-age=86400, stale-while-revalidate=2592000',
      'Content-Type': entry.contentType,
      'X-Content-Type-Options': 'nosniff',
      'X-Cover-Cache': cacheStatus,
    },
  });
}

export async function GET(request: Request) {
  const rawUrl = new URL(request.url).searchParams.get('url');
  if (!rawUrl) return new NextResponse('Missing url parameter', { status: 400 });

  let upstreamUrl: URL;
  try {
    upstreamUrl = normalizeUpstreamUrl(rawUrl);
  } catch {
    return new NextResponse('Unsupported cover URL', { status: 400 });
  }

  const cacheKey = upstreamUrl.toString();
  const cached = memoryCache.get(cacheKey);
  if (cached && cached.expiresAt > Date.now()) return imageResponse(cached, 'HIT');
  if (cached) memoryCache.delete(cacheKey);

  let pending = inFlight.get(cacheKey);
  if (!pending) {
    pending = withUpstreamSlot(() => fetchCover(upstreamUrl));
    inFlight.set(cacheKey, pending);
  }

  try {
    const entry = await pending;
    cacheEntry(cacheKey, entry);
    return imageResponse(entry, 'MISS');
  } catch (error) {
    if (error instanceof MissingCoverError) {
      return new NextResponse('No subject cover', { status: 404, headers: { 'Cache-Control': 'public, max-age=300' } });
    }
    console.error('[cover] Upstream image failed', upstreamUrl.hostname, error);
    return new NextResponse('Cover image temporarily unavailable', {
      status: 502,
      headers: { 'Cache-Control': 'no-store', 'Retry-After': '2' },
    });
  } finally {
    if (inFlight.get(cacheKey) === pending) inFlight.delete(cacheKey);
  }
}


// The Bangumi lookup redirects to either the cover or its placeholder.
export async function HEAD(request: Request) {
  const rawUrl = new URL(request.url).searchParams.get('url');
  let url: URL;
  try {
    url = normalizeUpstreamUrl(rawUrl ?? '');
    if (url.hostname !== 'api.bgm.tv') return new NextResponse(null, { status: 400 });
  } catch {
    return new NextResponse(null, { status: 400 });
  }

  try {
    const status = await withUpstreamSlot(async () => {
      const response = await fetch(url, {
        cache: 'no-store',
        redirect: 'manual',
        signal: AbortSignal.any([request.signal, AbortSignal.timeout(UPSTREAM_TIMEOUT_MS)]),
      });
      await response.body?.cancel();
      if (response.status === 404 || response.status === 410) return 404;
      if (response.ok && response.headers.get('content-type')?.startsWith('image/')) return 204;
      const location = response.headers.get('location');
      if (response.status >= 300 && response.status < 400 && location) {
        const destination = normalizeUpstreamUrl(new URL(location, url).toString());
        return destination.pathname === '/img/no_icon_subject.png' ? 404 : 204;
      }
      return 502;
    });
    return new NextResponse(null, {
      status,
      headers: { 'Cache-Control': status === 502 ? 'no-store' : 'public, max-age=300' },
    });
  } catch {
    return new NextResponse(null, { status: 502, headers: { 'Cache-Control': 'no-store' } });
  }
}
