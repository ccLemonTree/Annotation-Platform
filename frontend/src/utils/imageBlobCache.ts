import apiClient from '../api/client';

type Entry = { refs: number; promise: Promise<string>; source?: string; evicted?: boolean };
const images = new Map<string, Entry>();
const pending = new Map<string, Entry>();
const capacity = 80;
let token: string | null | undefined;

function releaseSource(entry: Entry) {
  if (entry.evicted && !entry.refs && entry.source) {
    URL.revokeObjectURL(entry.source);
    entry.source = undefined;
  }
}

export function clearImageBlobCache() {
  for (const entry of images.values()) {
    entry.evicted = true;
    releaseSource(entry);
  }
  images.clear();
  pending.clear();
}

export function acquireImageBlob(url: string) {
  const currentToken = globalThis.localStorage?.getItem('token');
  if (token !== currentToken) {
    clearImageBlobCache();
    token = currentToken;
  }

  let entry = images.get(url) ?? pending.get(url);
  images.delete(url);
  if (!entry) {
    const fresh: Entry = { refs: 0, promise: apiClient.get(url, { responseType: 'blob', skipErrorToast: true })
      .then(async response => {
        const source = URL.createObjectURL(response.data);
        fresh.source = source;
        if (typeof Image !== 'undefined') {
          const image = new Image();
          image.src = source;
          await image.decode?.();
        }
        releaseSource(fresh);
        return source;
      }).catch(error => {
        if (images.get(url) === fresh) images.delete(url);
        fresh.evicted = true;
        releaseSource(fresh);
        throw error;
      }).finally(()=>{if(pending.get(url)===fresh)pending.delete(url);}) };
    pending.set(url,fresh);
    entry = fresh;
  }

  entry.evicted=false;
  entry.refs++;
  images.set(url, entry);
  while (images.size > capacity) {
    const oldest = images.keys().next().value!;
    const stale = images.get(oldest)!;
    images.delete(oldest);
    stale.evicted = true;
    releaseSource(stale);
  }

  return { promise: entry.promise, release: () => {
    entry.refs--;
    releaseSource(entry);
  } };
}

export function preloadImageBlob(url: string) {
  const image = acquireImageBlob(url);
  void image.promise.catch(() => {}).finally(image.release);
}
