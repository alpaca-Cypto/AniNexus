export interface CoverSource {
  source?: string | null;
  source_id?: string | number | null;
  image?: string | null;
  images?: {
    large?: string | null;
    common?: string | null;
    medium?: string | null;
    small?: string | null;
  } | null;
}

export function getSubjectCover(subject?: CoverSource | null): string | null {
  return subject?.images?.large
    || subject?.images?.common
    || subject?.images?.medium
    || subject?.image
    || subject?.images?.small
    || (subject?.source === 'bangumi' && /^\d+$/.test(String(subject.source_id ?? ''))
      ? `https://api.bgm.tv/v0/subjects/${subject.source_id}/image?type=common`
      : null);
}

export function getCoverImageUrl(source: string, retryAttempt = 0): string {
  if (!/^https?:\/\//i.test(source)) return source;

  const params = new URLSearchParams({ url: source });
  if (retryAttempt > 0) params.set('retry', String(retryAttempt));
  return `/api/cover?${params.toString()}`;
}


export function isBangumiCoverLookup(source: string | null): source is string {
  return Boolean(source && /^https:\/\/api\.bgm\.tv\/v0\/subjects\/[1-9]\d*\/image\?type=common$/.test(source));
}
