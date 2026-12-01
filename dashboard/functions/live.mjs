import { storage } from './_qoder/storage.mjs';

const SNAPSHOT_PATH = 'live/snapshot.json';
const JOURNAL_PATH = 'live/execution-journal.json';
const MAX_BYTES = 512 * 1024;

async function readJson(objectPath) {
  const response = await storage.download(objectPath);
  if (!response.ok) throw new Error('storage_download_failed');
  const declared = Number(response.headers.get('content-length') || 0);
  if (declared > MAX_BYTES) {
    await response.body?.cancel().catch(() => {});
    throw new Error('storage_object_too_large');
  }
  const text = await response.text();
  if (new TextEncoder().encode(text).length > MAX_BYTES) throw new Error('storage_object_too_large');
  const value = JSON.parse(text);
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('storage_object_invalid');
  return value;
}

export async function loadLiveData() {
  const [snapshot, journal] = await Promise.all([
    readJson(SNAPSHOT_PATH),
    readJson(JOURNAL_PATH),
  ]);
  return { fetched_at: new Date().toISOString(), snapshot, journal };
}
