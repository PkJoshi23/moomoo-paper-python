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

/** The REST event object carries content on the row itself; a payload wrapper is accepted too. */
function eventText(event) {
  const item = asObject(event);
  const parts = asArray(item?.content).length ? asArray(item.content) : asArray(asObject(item?.payload)?.content);
  return parts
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

const MESSAGE_LOOKBACK = 6;

async function loadRun(session) {
  const body = await client.request(
    `/api/v1/cloud/sessions/${session.id}/events?order=desc&limit=${MESSAGE_LOOKBACK}&types=agent.message`,
  );
  for (const event of rowsOf(body)) {
    const block = parseBlock(eventText(event));
    if (block) return { run: runRow(session, block.run), block };
  }
  return null;
}

/**
 * Counts are returned in the payload and logged because a block-free panel has
 * three very different causes: no sessions listed, no session attributed to the
 * deployment, or sessions listed whose last message carries no parsable block.
 */
async function loadCloudRuns() {
  const stats = { sessions_seen: 0, runner_sessions: 0, runs_checked: 0, blocks_found: 0, newest_session: '' };
  let sessions = [];
  try {
    const body = await client.request(
      `/api/v1/cloud/sessions?agent_id=${runner.agentId}&order=desc&limit=${runner.sessionLimit}`,
    );
    const rows = rowsOf(body);
    stats.sessions_seen = rows.length;
    sessions = rows
      .filter((session) => typeof session?.id === 'string' && isRunnerRun(session))
      .sort((a, b) => asString(b.created_at).localeCompare(asString(a.created_at)));
  } catch (error) {
    console.error(JSON.stringify({ event: 'sites_live_sessions_unavailable', code: error?.code ?? 'unknown' }));
    return { runs: [], stats };
  }
  stats.runner_sessions = sessions.length;
  stats.newest_session = asString(sessions[0]?.id);
  const polled = sessions.slice(0, RUNS_POLLED);
  stats.runs_checked = polled.length;
  const settled = await Promise.allSettled(polled.map(loadRun));
  const runs = settled.flatMap((result) => (result.status === 'fulfilled' && result.value ? [result.value] : []));
  for (const [index, result] of settled.entries()) {
    if (result.status === 'rejected') {
      console.error(JSON.stringify({ event: 'sites_live_run_unavailable', code: result.reason?.code ?? 'unknown', index }));
    }
  }
  stats.blocks_found = runs.length;
  console.error(JSON.stringify({ event: 'sites_live_scan', ...stats }));
  return { runs, stats };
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

/**
 * Each block carries the cycle's shadow bar readings. Rows are keyed by symbol plus
 * the cycle that measured them, so unioning keeps one row per name per cycle and the
 * series grows backwards as more sessions fall inside the polled window.
 */
function measureRows(block) {
  const bars = asObject(block.bars);
  const cycle = asString(bars?.cycle);
  if (!cycle) return [];
  const asOf = asString(bars.as_of);
  return asArray(bars.rows)
    .map((row) => asObject(row))
    .filter(Boolean)
    .map((row) => ({ ...row, run_id: cycle, bars_as_of: asOf }));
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
    measurements: unionRows([], runs.flatMap((run) => measureRows(run.block))),
    summary: {
      ...asObject(asObject(newest.block.journal)?.summary),
      orders: orders.length,
      fills: orders.filter((entry) => entry.status === 'FILLED').length,
      rejected_intents: entries.filter((entry) => entry.status === 'REJECTED').length,
    },
  };
  return { snapshot, journal };
}

/**
 * The paper account keeps closed symbols as quantity-0 rows and the gate drops them
 * before it counts the book, so the panel must not display them either. Applied to
 * whichever feed wins so both are held to the same rule.
 */
function openPositions(snapshot) {
  const rows = asArray(snapshot.positions).filter((row) => {
    const qty = Number(asObject(row)?.quantity);
    return Number.isFinite(qty) && qty > 0;
  });
  const performance = asObject(snapshot.performance);
  return {
    ...snapshot,
    positions: rows,
    performance: performance ? { ...performance, open_positions: rows.length } : snapshot.performance,
  };
}

/** Newest payload wins the account view; a missing or unparsable as_of ranks last. */
function rankAsOf(value) {
  const parsed = Date.parse(asString(asObject(value)?.as_of));
  return Number.isFinite(parsed) ? parsed : 0;
}

export async function loadLiveData() {
  const [base, scan] = await Promise.all([loadStorageBase(), loadCloudRuns()]);
  const { runs, stats } = scan;
  const fetched_at = new Date().toISOString();
  if (!runs.length) {
    if (!base) throw new Error('live_data_unavailable');
    return { fetched_at, source: 'storage', cloud: { ...stats, snapshot_from: 'storage' }, ...base, snapshot: openPositions(base.snapshot) };
  }
  const cloud = assembleCloud(runs);
  const storageWins = Boolean(base) && rankAsOf(base.snapshot) > rankAsOf(cloud.snapshot);
  const snapshot = {
    ...openPositions(storageWins ? base.snapshot : cloud.snapshot),
    latest_run: cloud.snapshot.latest_run,
  };
  const journal = base
    ? {
        ...base.journal,
        ...cloud.journal,
        runs: unionRows(base.journal.runs, cloud.journal.runs),
        entries: unionRows(base.journal.entries, cloud.journal.entries),
        measurements: unionRows(base.journal.measurements, cloud.journal.measurements),
      }
    : cloud.journal;
  return {
    fetched_at,
    source: base ? 'cloud+storage' : 'cloud',
    cloud: {
      ...stats,
      block_as_of: asString(cloud.snapshot.as_of),
      snapshot_as_of: asString(snapshot.as_of),
      snapshot_from: storageWins ? 'storage' : 'cloud',
    },
    snapshot,
    journal,
  };
}
