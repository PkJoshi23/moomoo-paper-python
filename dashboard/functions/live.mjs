import { createCloudAgentsClient } from './cloud-agents.mjs';
import { storage } from './_qoder/storage.mjs';

const SNAPSHOT_PATH = 'live/snapshot.json';
const JOURNAL_PATH = 'live/execution-journal.json';
const MAX_BYTES = 512 * 1024;

const BLOCK_VERSION = 1;
const MAX_BLOCK_BYTES = 32 * 1024;
const RUNS_POLLED = 6;

const runner = {
  origin: 'https://api.qoder.com',
  agentId: 'agent_00x2l4gun44qojejuieg',
  deploymentId: 'dep_00x187lrtpblsx9uhq0o',
  sessionLimit: 20,
};

const client = createCloudAgentsClient({ origin: runner.origin });

const asObject = (value) => (value && typeof value === 'object' && !Array.isArray(value) ? value : null);
const asArray = (value) => (Array.isArray(value) ? value : []);
const asString = (value, fallback = '') => (typeof value === 'string' ? value : fallback);
const asNumber = (value, fallback = null) =>
  typeof value === 'number' && Number.isFinite(value) ? value : fallback;

function rowsOf(body) {
  const container = asObject(body);
  if (!container) return [];
  return asArray(Array.isArray(container.data) ? container.data : container.items);
}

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

async function loadStorageBase() {
  try {
    const [snapshot, journal] = await Promise.all([readJson(SNAPSHOT_PATH), readJson(JOURNAL_PATH)]);
    return { snapshot, journal };
  } catch {
    return null;
  }
}

const FENCE = /```(?:json)?[^\S\n]*\n?([\s\S]*?)```/gi;

function tryJson(text) {
  try {
    return JSON.parse(text.trim());
  } catch {
    return null;
  }
}

/**
 * A run publishes one fenced JSON object built by moomoo_pilot.live_emit. The last
 * fence is preferred because the emitter is instructed to put it at the end, and an
 * unparsable or version-mismatched block is dropped rather than partly trusted.
 */
function parseBlock(text) {
  const haystack = asString(text);
  const candidates = [...haystack.matchAll(FENCE)].map((match) => match[1]).reverse();
  candidates.push(haystack);
  for (const raw of candidates) {
    const block = asObject(tryJson(raw));
    if (!block || block.v !== BLOCK_VERSION || !asObject(block.snapshot) || !asObject(block.journal)) continue;
    if (new TextEncoder().encode(raw).length > MAX_BLOCK_BYTES) return null;
    return block;
  }
  return null;
}

function eventText(event) {
  const payload = asObject(asObject(event)?.payload);
  return asArray(payload?.content)
    .map((part) => asString(asObject(part)?.text))
    .filter(Boolean)
    .join('\n');
}

const isRunnerRun = (session) =>
  session.deployment_id === runner.deploymentId || session.metadata?.deployment_id === runner.deploymentId;

function runRow(session, run) {
  const row = asObject(run) ?? {};
  const stats = asObject(session.stats);
  const usage = asObject(session.usage);
  return {
    ...row,
    id: asString(row.id, session.id),
    session_id: session.id,
    status: asString(session.status, asString(row.status, 'unknown')),
    started_at: asString(row.started_at, asString(session.created_at)),
    finished_at: asString(row.finished_at, asString(session.updated_at)),
    credits: asNumber(usage?.total_credits, asNumber(row.credits, 0)),
    active_seconds: asNumber(stats?.active_seconds, asNumber(row.active_seconds, 0)),
    agent_version: asNumber(asObject(session.agent)?.version),
  };
}

async function loadRun(session) {
  const body = await client.request(
    `/api/v1/cloud/sessions/${session.id}/events?order=desc&limit=1&types=agent.message`,
  );
  const block = parseBlock(eventText(rowsOf(body)[0]));
  return block ? { run: runRow(session, block.run), block } : null;
}

async function loadCloudRuns() {
  let sessions;
  try {
    const body = await client.request(
      `/api/v1/cloud/sessions?agent_id=${runner.agentId}&order=desc&limit=${runner.sessionLimit}`,
    );
    sessions = rowsOf(body).filter((session) => typeof session?.id === 'string' && isRunnerRun(session));
  } catch (error) {
    console.error(JSON.stringify({ event: 'sites_live_sessions_unavailable', code: error?.code ?? 'unknown' }));
    return [];
  }
  const settled = await Promise.allSettled(sessions.slice(0, RUNS_POLLED).map(loadRun));
  const runs = settled.flatMap((result) => (result.status === 'fulfilled' && result.value ? [result.value] : []));
  for (const [index, result] of settled.entries()) {
    if (result.status === 'rejected') {
      console.error(JSON.stringify({ event: 'sites_live_run_unavailable', code: result.reason?.code ?? 'unknown', index }));
    }
  }
  return runs;
}

/** Keeps the first row for each id, so a newer block wins over an older one. */
function unionRows(base, fresh) {
  const seen = new Set();
  const merged = [];
  for (const row of [...asArray(fresh), ...asArray(base)]) {
    const item = asObject(row);
    if (!item) continue;
    const fallback = [item.symbol, item.event, item.run_id].map((value) => asString(value)).filter(Boolean).join('-');
    const key = asString(item.id) || fallback;
    if (!key) {
      merged.push(item);
      continue;
    }
    if (seen.has(key)) continue;
    seen.add(key);
    merged.push(item);
  }
  return merged;
}

function assembleCloud(runs) {
  const newest = runs[0];
  const snapshot = { ...newest.block.snapshot, latest_run: newest.run };
  const raw = [];
  for (const { block } of runs) raw.push(...asArray(asObject(block.journal)?.entries));
  const entries = unionRows([], raw);
  const orders = entries.filter((entry) => entry.event === 'order' || entry.event === 'fill');
  const journal = {
    ...asObject(newest.block.journal),
    runs: unionRows([], runs.map((run) => run.run)),
    entries,
    summary: {
      ...asObject(asObject(newest.block.journal)?.summary),
      orders: orders.length,
      fills: orders.filter((entry) => entry.status === 'FILLED').length,
      rejected_intents: entries.filter((entry) => entry.status === 'REJECTED').length,
    },
  };
  return { snapshot, journal };
}

export async function loadLiveData() {
  const [base, runs] = await Promise.all([loadStorageBase(), loadCloudRuns()]);
  const fetched_at = new Date().toISOString();
  if (!runs.length) {
    if (!base) throw new Error('live_data_unavailable');
    return { fetched_at, source: 'storage', blocks_found: 0, ...base };
  }
  const cloud = assembleCloud(runs);
  const journal = base
    ? {
        ...base.journal,
        ...cloud.journal,
        runs: unionRows(base.journal.runs, cloud.journal.runs),
        entries: unionRows(base.journal.entries, cloud.journal.entries),
      }
    : cloud.journal;
  return { fetched_at, source: base ? 'cloud+storage' : 'cloud', blocks_found: runs.length, snapshot: cloud.snapshot, journal };
}
