import apiClient from '../api/client';

type Entry = {
  refs: number; bytes: number; promise: Promise<string>; controller: AbortController;
  source?: string; evicted?: boolean;
};
const images = new Map<string, Entry>();
const pending = new Map<string, Entry>();
const capacity = 80;
const byteLimit = 64 * 1024 * 1024;
let cachedBytes = 0;
let token: string | null | undefined;

function releaseSource(entry: Entry) {
  if (entry.evicted && !entry.refs && entry.source) {
    URL.revokeObjectURL(entry.source);
    entry.source = undefined;
  }
}

function evict(url: string) {
  const entry = images.get(url)!;
  images.delete(url);
  cachedBytes -= entry.bytes;
  entry.evicted = true;
  releaseSource(entry);
}

export function clearImageBlobCache() {
  for (const url of images.keys()) evict(url);
  for (const entry of pending.values()) entry.controller.abort();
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
    const controller = new AbortController();
    const fresh: Entry = { refs: 0, bytes: 0, controller,
      promise: apiClient.get<Blob>(url, { responseType: 'blob', skipErrorToast: true, signal: controller.signal })
      .then(async response => {
        const source = URL.createObjectURL(response.data);
        fresh.source = source;
        if (typeof Image !== 'undefined') {
          const image = new Image();
          image.src = source;
          await image.decode?.();
        }
        controller.signal.throwIfAborted();
        pending.delete(url);
        if (images.get(url) === fresh) {
          fresh.bytes = response.data.size;
          cachedBytes += fresh.bytes;
          if (fresh.bytes > byteLimit) evict(url);
          while (cachedBytes > byteLimit) evict(images.keys().next().value!);
        }
        releaseSource(fresh);
        return source;
      }).catch(error => {
        if (pending.get(url) === fresh) pending.delete(url);
        if (images.get(url) === fresh) evict(url);
        else releaseSource(fresh);
        throw error;
      }) };
    pending.set(url,fresh);
    entry = fresh;
  }

  entry.evicted=false;
  entry.refs++;
  images.set(url, entry);
  if (images.size > capacity) evict(images.keys().next().value!);

  return { promise: entry.promise, release: () => {
    entry.refs--;
    if (!entry.refs && pending.get(url) === entry) {
      pending.delete(url);
      if (images.get(url) === entry) evict(url);
      entry.controller.abort();
    }
    releaseSource(entry);
  } };
}

export function preloadImageBlob(url: string) {
  const image = acquireImageBlob(url);
  void image.promise.catch(() => {}).finally(image.release);
}
